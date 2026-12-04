"""Synthetic forward Paper admission using the first-close custody projection."""

from contextlib import closing
from hashlib import file_digest
from pathlib import Path
import re
import sqlite3

from aql.observation.contracts import canonical, digest
from aql.observation.directional_regime import Definition
from aql.observation.paper_lifecycle import Observation, apply_synthetic, synthetic_lab_readback
from aql.observation.position_journal import DurablePositionJournal
from aql.research_timeframes import project_finalized_1m
from aql.warehouse.research_inventory import owner_path
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from research_wp_r0.strategy_dna_v2 import StrategyDNAV2
from research_wp_r0.strategy_profile import profile_pin
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_paper_runner import _registered
from tools.realtime_market_feed.atlas_integration import FEED_SCHEMA_COLUMNS, project_feed_window
from tools.realtime_market_feed.close_io import exclusive, read, write_immutable
from tools.realtime_market_feed.native_consumers import _safe_generated_path
from tools.scanner_strategy_f.research_e2e_diagnostic import _eval_strategy

ROOT = r'E:\ATLAS\ForwardPaper\Synthetic'
OBSERVE = 'PROSPECTIVE_QUALIFICATION_OBSERVATION'
ACTIVATE = 'QUALIFIED_PAPER_ACTIVATION'
MINUTE = 60_000
STEP = 15 * MINUTE
WS = 'BINANCE_SPOT_PUBLIC_WEBSOCKET'


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _is_pin(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def require_partition(snapshot, left, end):
    """Check every table in the detached artifact before the whole-file commitment."""
    keyed = ('final_bar', 'final_bar_lineage', 'final_bar_commit_witness')
    empty = ('latest_quote', 'latest_trade', 'open_gap', 'service_event')
    expected = [('table', name) for name in (*keyed, *empty, 'service_run')]
    with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        _require(db.execute('PRAGMA freelist_count').fetchone()[0] == 0
                 and db.execute('PRAGMA page_count').fetchone()[0]
                 * db.execute('PRAGMA page_size').fetchone()[0] == snapshot.stat().st_size,
                 'FORWARD_PARTITION_LAYOUT')
        catalog = db.execute("SELECT type,name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall()
        _require(sorted(catalog) == sorted(expected), 'FORWARD_PARTITION_SCHEMA')
        columns = {name: FEED_SCHEMA_COLUMNS[name] for name in ('final_bar', 'final_bar_lineage')}
        columns['final_bar_commit_witness'] = set('symbol interval open_ms lineage_sha256 run_id commit_return_observed_at_ms'.split())
        columns['service_run'] = set(('run_id producer_code_sha256 symbols_json requested_observe_seconds '
                                      'started_ms stopped_ms config_sha256 source_id started_monotonic_ms '
                                      'stopped_monotonic_ms').split())
        for name, fields in columns.items():
            table = db.execute(f'PRAGMA table_xinfo({name})').fetchall()
            _require({item[1] for item in table} == fields
                     and all(item[4] is None and item[6] == 0 for item in table),
                     'FORWARD_PARTITION_SCHEMA')
        for name in keyed:
            keys = db.execute(f'SELECT symbol,interval,open_ms FROM {name} ORDER BY open_ms').fetchall()
            _require(keys == [('BTCUSDT', '1m', stamp) for stamp in range(left, end, MINUTE)],
                     'FORWARD_PARTITION_ROWS')
        for name in empty:
            _require(db.execute(f'SELECT 1 FROM {name} LIMIT 1').fetchone() is None, 'FORWARD_PARTITION_ROWS')
        _require(db.execute('SELECT run_id FROM service_run ORDER BY run_id').fetchall() ==
                 db.execute('SELECT DISTINCT run_id FROM final_bar_commit_witness ORDER BY run_id').fetchall(),
                 'FORWARD_PARTITION_RUNS')


def verify_opportunity(receipt, pin, *, observation_pin, strategy_pin, decision, bar):
    from src.aql.g1_integrity import fingerprint
    from tools.scanner_strategy_f.g1_g2_explicit_opportunity import verify_opportunity as verify_scanner
    _require(type(receipt) is dict and _is_pin(pin) and digest(receipt) == pin
             and set(receipt) == {'schema', 'observation_sha256', 'strategy_sha256', 'decision_ms', 'outcome', 'native_receipt'}
             and receipt['schema'] == 'aql.forward-synthetic-scanner-receipt.v1'
             and receipt['observation_sha256'] == observation_pin
             and receipt['strategy_sha256'] == strategy_pin and receipt['decision_ms'] == decision
             and receipt['outcome'] in {'OFFERED', 'FILTERED', 'TECHNICAL_NON_RECEIPT'},
             'FORWARD_SCANNER_RECEIPT')
    if receipt['outcome'] != 'OFFERED':
        _require(receipt['native_receipt'] is None, 'FORWARD_SCANNER_RECEIPT')
        return False
    native = verify_scanner(receipt['native_receipt'])
    expected = dict(version=1, symbol='BTCUSDT', interval='1m', bar_open=bar['open_ms'],
                    bar_close=bar['close_exclusive_ms']-1, is_final=True,
                    **dict(zip(('open', 'high', 'low', 'close', 'volume'),
                               (float(bar[key]) for key in 'ohlcv'))))
    offered = native['decision_state'] in {'ENTRY_SIGNAL', 'EXIT_SIGNAL'}
    _require(native['strategy_definition_sha256'] == strategy_pin and native['decision_ms'] == decision
             and native['g1_content_digest'] == fingerprint(expected)
             and (receipt['outcome'] == 'OFFERED') == offered, 'FORWARD_SCANNER_NATIVE_BINDING')
    return offered


def run_synthetic(grant, grant_pin, close, close_pin, *, job=None):
    """Owner-path entry for synthetic custody. The trusted pins are external inputs."""
    return _run(owner_path(ROOT), grant, grant_pin, close, close_pin, job=job)


def _run(root, grant, grant_pin, close, close_pin, *, job=None):
    _require(_is_pin(grant_pin) and digest(grant) == grant_pin
             and _is_pin(close_pin) and digest(close) == close_pin, 'FORWARD_EXTERNAL_PIN')
    dataset = grant['dataset_id']
    mode = grant['mode']
    _require(grant['evidence_class'] == 'SYNTHETIC_TEST'
             and isinstance(dataset, str) and re.fullmatch(r'ATLAS-FORWARD-SYNTHETIC-[A-Z0-9-]{1,48}', dataset)
             and mode in {OBSERVE, ACTIVATE} and close['dataset_id'] == dataset
             and close['grant_sha256'] == grant_pin, 'FORWARD_DATASET_OR_EVIDENCE_SCOPE')
    start, issued, expires = (grant[key] for key in ('start_ms', 'issued_ms', 'expires_ms'))
    left, end, decision = (close[key] for key in ('start_ms', 'end_ms', 'decision_ms'))
    _require(all(type(value) is int for value in (start, issued, expires, left, end, decision))
             and 0 <= issued <= start <= left < end <= decision < min(expires, HOLDOUT_START_MS)
             and left % STEP == end % STEP == start % STEP == 0
             and 8 <= (end - left) // STEP <= 96, 'FORWARD_PROSPECTIVE_WINDOW')
    interruption = close.get('interruption')
    if interruption is not None:
        _require(mode == ACTIVATE and interruption in {'FEED_INTERRUPTED', 'CLOCK_INVALID'}
                 and not {'feed_database', 'feed_sha256', 'scanner_receipt', 'scanner_receipt_sha256'} & close.keys(),
                 'FORWARD_INTERRUPTION_SCOPE')
    clock = close['clock']
    _require(interruption == 'CLOCK_INVALID' or (set(clock) == {'schema', 'method', 'observed_at_ms', 'uncertainty_ms'}
             and clock['schema'] == 'atlas.realtime-market-feed.validated-clock.v1'
             and clock['method'] == 'WALL_MONOTONIC_BRACKET_V1'
             and type(clock['observed_at_ms']) is int and type(clock['uncertainty_ms']) is int
             and 0 <= clock['uncertainty_ms'] <= 2000
             and end <= clock['observed_at_ms'] <= decision <= clock['observed_at_ms'] + clock['uncertainty_ms']),
             'FORWARD_CLOCK_EVIDENCE')
    _require(close['source_class'] == WS and (interruption or _is_pin(close['feed_sha256']))
             and _is_pin(grant['producer_sha256']), 'FORWARD_SOURCE_SCOPE')
    namespace = root / dataset
    fixed = namespace / 'custody' / f'{end}.sqlite'
    _require(interruption or Path(close['feed_database']) == fixed, 'FORWARD_STORAGE_NAMESPACE')
    if mode == ACTIVATE:
        _require(job is not None and _is_pin(grant['registration_sha256'])
                 and job.get('registration_sha256') == grant['registration_sha256']
                 and type(grant['holding_ms']) is int and grant['holding_ms'] > 0
                 and type(grant['max_age_ms']) is int and grant['max_age_ms'] > 0,
                 'FORWARD_ACTIVATION_GRANT')
        receipt, _, _ = _registered(job)
        reference = job['definition']
        definition = StrategyDefinition(reference['definition'], registry=IndicatorRegistryV2())
        _require(grant['strategy_sha256'] == definition.digest == reference['digest'] == receipt['strategy_sha256'],
                 'FORWARD_STRATEGY_SCOPE')
        dna = StrategyDNAV2(grant['dna'], v1_definition=definition)
        profile = grant['profile']
        _require(profile_pin(definition, dna, profile) == grant['profile_sha256'],
                 'FORWARD_PROFILE_PIN')
        _require(profile['holding_ms'] == grant['holding_ms']
                 and profile['exit_recovery'] == grant['exit_recovery'], 'FORWARD_PROFILE_POLICY')
        approval = read(job['authorization'], job['authorization_sha256'])
        evaluation_pin = receipt['factory_evidence_sha256']
        _require(evaluation_pin == grant['evaluation_sha256'] == approval['factory_result_sha256'],
                 'FORWARD_EVALUATION_PIN')
        evaluation = read(approval['factory_result'], evaluation_pin)
        _require(evaluation['strategy_sha256'] == definition.digest
                 and evaluation['factory_package_sha256'] == receipt['factory_package_sha256'],
                 'FORWARD_EVALUATION_SCOPE')
        activation = {key: grant[key] for key in ('profile_sha256', 'classifier_sha256', 'exit_policy',
                                                  'execution', 'evaluation_sha256', 'fee_bps', 'exit_recovery')}
        _require(all(_is_pin(activation[key]) for key in ('profile_sha256', 'classifier_sha256', 'evaluation_sha256'))
                 and activation['exit_policy'] == 'STRATEGY_OR_HOLDING'
                 and activation['execution'] == 'SYNTHETIC_CLOSE_SLIPPAGE_UNATTESTED'
                 and type(activation['fee_bps']) is int and 0 <= activation['fee_bps'] < 10000,
                 'FORWARD_ACTIVATION_POLICY')
    else:
        _require(job is None, 'FORWARD_OBSERVATION_CANNOT_ACTIVATE')
    if interruption:
        observation = Observation(str(end), 'BTCUSDT', end-1, decision, None, False,
                                  interruption != 'CLOCK_INVALID', custody_sha256=close_pin)
        return _apply(namespace, grant, grant_pin, observation, None, activation,
                      dict(evidence_class='SYNTHETIC_TEST', interruption=interruption,
                           orders=0, trading_authority='NONE'))

    snapshot = _safe_generated_path(fixed, generated=False)
    info = snapshot.stat()
    _require(snapshot.is_file() and info.st_nlink == 1 and 0 < info.st_size <= 64 * 1024 * 1024,
             'FORWARD_SNAPSHOT_SCOPE')
    require_partition(snapshot, left, end)
    with snapshot.open('rb') as stream:
        _require(file_digest(stream, 'sha256').hexdigest() == close['feed_sha256'], 'FORWARD_SNAPSHOT_PIN')
    source = project_feed_window(snapshot, symbol='BTCUSDT', start_ms=left, end_ms=end,
                                 now_ms=decision, max_bars=(end-left)//MINUTE,
                                 expected_producer_code_sha256=grant['producer_sha256'],
                                 include_lineage_evidence=True, require_commit_witness=True)
    with _safe_generated_path(fixed, generated=False).open('rb') as stream:
        _require(file_digest(stream, 'sha256').hexdigest() == close['feed_sha256'], 'FORWARD_SNAPSHOT_CHANGED')
    _require(all(item['source_class'] == WS and item['open_ms'] + MINUTE - 1 < item['available_at_ms']
                 <= item['commit_return_observed_at_ms'] <= decision for item in source['lineage']),
             'FORWARD_EFFECTIVE_AVAILABILITY')
    latest = source['lineage'][-1]
    evidence = dict(dataset_id=dataset, evidence_class='SYNTHETIC_TEST', mode=mode,
                    source_snapshot_sha256=close['feed_sha256'], event_ms=end-1,
                    received_ms=latest['available_at_ms'],
                    effective_available_ms=max(row['commit_return_observed_at_ms'] for row in source['lineage']),
                    orders=0, trading_authority='NONE')
    if mode == OBSERVE:
        return evidence

    bars = []
    for offset in range(0, len(source['bars']), 15):
        minutes = source['bars'][offset:offset+15]
        row = project_finalized_1m([
            dict(symbol='BTCUSDT', interval='1m', final=True, open_ms=item['open_ms'],
                 source_sha256=proof['receipt_sha256'], available_at_ms=item['available_at_ms'],
                 **{key: item[key] for key in 'ohlcv'})
            for item, proof in zip(minutes, source['lineage'][offset:offset+15])
        ], '15m', source_class='FORWARD_UNQUALIFIED')
        bars.append(dict(bar_open_ms=row['open_ms'], bar_close_ms=row['close_exclusive_ms']-1,
                         **dict(zip(('open', 'high', 'low', 'close', 'volume'),
                                    (float(row[key]) for key in 'ohlcv')))))
    observation_pin = digest(evidence)
    offered = verify_opportunity(close['scanner_receipt'], close['scanner_receipt_sha256'],
                                 observation_pin=observation_pin, strategy_pin=definition.digest,
                                 decision=decision, bar=source['bars'][-1])
    definition_config = grant['classifier_parameters']
    _require(Definition(**definition_config).pin == grant['classifier_sha256'], 'FORWARD_CLASSIFIER_PIN')
    regime_evidence = dict(classifier=definition_config, classified_close_ms=end-1,
                           decision_ms=decision, observation_sha256=observation_pin,
                           custody_sha256=close_pin,
                           prices_by_symbol={'BTCUSDT': [
                               [bar['close_exclusive_ms']-1, bar['available_at_ms'], bar['c']]
                               for bar in source['bars']
                           ]})
    observation = Observation(str(end), 'BTCUSDT', end-1, decision, source['bars'][-1]['c'],
                              offered, True, custody_sha256=close_pin,
                              regime_evidence_sha256=digest(regime_evidence))
    signal = _eval_strategy(definition, bars)[-1][1]
    return _apply(namespace, grant, grant_pin, observation, signal, activation, evidence, regime_evidence=regime_evidence)


def _apply(namespace, grant, grant_pin, observation, signal, activation, evidence, *, regime_evidence=None):
    output = _safe_generated_path(namespace / 'journal', generated=False)
    _require(output.is_dir(), 'FORWARD_JOURNAL_NAMESPACE')
    with exclusive(output):
        journal = DurablePositionJournal(output / f'{grant_pin}.jsonl')
        if regime_evidence is not None:
            write_immutable(output / f'{observation.regime_evidence_sha256}.regime.json',
                            canonical(regime_evidence).encode())
        status = apply_synthetic(journal, observation, strategy_sha256=grant['strategy_sha256'],
                                 symbol='BTCUSDT', holding_ms=grant['holding_ms'], max_age_ms=grant['max_age_ms'],
                                 decide=lambda _: signal == 'ENTRY_SIGNAL',
                                 exit_decision=lambda _: signal == 'EXIT_SIGNAL',
                                 route=lambda admitted: admitted.scanner_offered, activation=activation)
    return dict(evidence, status=status, lab=synthetic_lab_readback(journal))
