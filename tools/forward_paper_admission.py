"""Synthetic forward Paper admission using the first-close custody projection."""

from hashlib import file_digest
from pathlib import Path
import re

from aql.observation.contracts import digest
from aql.observation.paper_lifecycle import Observation, apply_synthetic, synthetic_lab_readback
from aql.observation.position_journal import DurablePositionJournal
from aql.research_timeframes import project_finalized_1m
from aql.warehouse.research_inventory import owner_path
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_paper_runner import _registered
from tools.realtime_market_feed.atlas_integration import project_feed_window
from tools.realtime_market_feed.close_io import exclusive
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
    clock = close['clock']
    _require(set(clock) == {'schema', 'method', 'observed_at_ms', 'uncertainty_ms'}
             and clock['schema'] == 'atlas.realtime-market-feed.validated-clock.v1'
             and clock['method'] == 'WALL_MONOTONIC_BRACKET_V1'
             and type(clock['observed_at_ms']) is int and type(clock['uncertainty_ms']) is int
             and 0 <= clock['uncertainty_ms'] <= 2000
             and end <= clock['observed_at_ms'] <= decision <= clock['observed_at_ms'] + clock['uncertainty_ms'],
             'FORWARD_CLOCK_EVIDENCE')
    _require(close['source_class'] == WS and _is_pin(close['feed_sha256'])
             and _is_pin(grant['producer_sha256']), 'FORWARD_SOURCE_SCOPE')
    namespace = root / dataset
    fixed = namespace / 'custody' / f'{end}.sqlite'
    _require(Path(close['feed_database']) == fixed, 'FORWARD_STORAGE_NAMESPACE')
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
    else:
        _require(job is None, 'FORWARD_OBSERVATION_CANNOT_ACTIVATE')

    snapshot = _safe_generated_path(fixed, generated=False)
    info = snapshot.stat()
    _require(snapshot.is_file() and info.st_nlink == 1 and 0 < info.st_size <= 64 * 1024 * 1024,
             'FORWARD_SNAPSHOT_SCOPE')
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
    _require(type(close['scanner_offered']) is bool, 'FORWARD_SCANNER_SCOPE')
    observation = Observation(str(end), 'BTCUSDT', end-1, decision, source['bars'][-1]['c'],
                              close['scanner_offered'], True, custody_sha256=close_pin)
    signal = _eval_strategy(definition, bars)[-1][1]
    output = _safe_generated_path(namespace / 'journal', generated=False)
    _require(output.is_dir(), 'FORWARD_JOURNAL_NAMESPACE')
    with exclusive(output):
        journal = DurablePositionJournal(output / f'{grant_pin}.jsonl')
        status = apply_synthetic(journal, observation, strategy_sha256=definition.digest,
                                 symbol='BTCUSDT', holding_ms=grant['holding_ms'], max_age_ms=grant['max_age_ms'],
                                 decide=lambda _: signal == 'ENTRY_SIGNAL',
                                 exit_decision=lambda _: signal == 'EXIT_SIGNAL',
                                 route=lambda admitted: admitted.scanner_offered)
    return dict(evidence, status=status, lab=synthetic_lab_readback(journal))
