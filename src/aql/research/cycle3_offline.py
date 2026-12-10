"""Offline Cycle 3 handoff for detached data lacking decision-time witnesses."""

from datetime import datetime
from pathlib import Path
import platform
import stat
import json

from aql.research.cycle3_admission import _read_admission
from aql.research.cycle3_census import SAFETY, STEP, _sealed, produce, reconcile
from aql.warehouse.storage import canonical, need, seal
from tools.scanner_strategy_f import research_strategy_plugin as scanner


def _digest(document):
    return seal(canonical(document))


def _census_inputs(query):
    source = dict(schema='aql.cycle3.market-evidence.v1', symbol='BTCUSDT', interval='15m',
                  source_identity=query['dataset_id'], source_version=str(query['version']),
                  evidence_class='RETROSPECTIVE_NON_PIT', candles=[])
    for bar in query['bars']:
        need(bar['historical_known_at_ms'] is None, 'CYCLE3_UNSUPPORTED_HISTORICAL_WITNESS')
        source['candles'].append(dict(open_ms=bar['bar_open_ms'], event_time=bar['bar_close_ms'],
                                      observation_sha256=bar['bar_checksum'], available_at=None,
                                      source_confirmed_close=True, completeness='COMPLETE'))
    return source


def _opportunity_definition(path, expected_pin, query):
    path = Path(path).absolute()
    file_info = path.lstat()
    for component in (path, *path.parents):
        info = component.lstat()
        need(not stat.S_ISLNK(info.st_mode)
             and not getattr(info, 'st_file_attributes', 0) & 0x400, 'CYCLE3_DEFINITION_PATH')
    need(stat.S_ISREG(file_info.st_mode) and file_info.st_nlink == 1, 'CYCLE3_DEFINITION_PATH')
    with path.open('rb') as handle:
        raw = handle.read(32769)
    need(len(raw) <= 32768 and seal(raw) == expected_pin, 'CYCLE3_DEFINITION_PIN')
    definition = json.loads(raw)
    _sealed(definition, expected_pin)
    need(definition.get('start_ms') == query['start_ms']
         and definition.get('end_ms') == query['end_exclusive_ms']
         and type(definition.get('decision_delay_ms')) is int
         and query['end_exclusive_ms'] + definition['decision_delay_ms'] <= query['decision_cutoff_ms'],
         'CYCLE3_DEFINITION_WINDOW')
    return definition


def commit_detached_census(export, pin_file, *, authority_sha256, opportunity_file, opportunity_pin):
    """Produce the census before strategy evaluation using market evidence only."""
    query, _ = _read_admission(export, pin_file, authority_sha256)
    definition = _opportunity_definition(opportunity_file, opportunity_pin, query)
    source = _census_inputs(query)
    return produce(source, _digest(source), definition, opportunity_pin)


def reconcile_detached_census(export, pin_file, *, authority_sha256, opportunity_file,
                             opportunity_pin, census, census_pin):
    query, _ = _read_admission(export, pin_file, authority_sha256)
    definition = _opportunity_definition(opportunity_file, opportunity_pin, query)
    source = _census_inputs(query)
    result = reconcile(census, census_pin, source=source, source_pin=_digest(source),
                       definition=definition, definition_pin=opportunity_pin, decisions=[])
    return dict(result, population_sha256=census['population_sha256'], population_count=census['count'],
                exclusions=census['exclusions'], definition_sha256=opportunity_pin)


def _retrospective_context(bars):
    """Summarize the detached window after the fact; never admit an input."""
    unavailable = {'status': 'UNAVAILABLE', 'reason': 'NO_APPROVED_REGIME_CLASSIFIER'}
    first, last = bars[0]['close'], bars[-1]['close']
    liquidity = {'status': 'UNAVAILABLE', 'reason': 'NO_ORDER_BOOK_OR_EXECUTION_EVIDENCE'}
    return dict(classification='RETROSPECTIVE_NON_PIT', regime=unavailable,
                trend={'measure': 'WINDOW_CLOSE_CHANGE', 'value': last - first},
                volatility={'measure': 'WINDOW_HIGH_LOW_RANGE', 'value': max(
                    row['high'] for row in bars) - min(row['low'] for row in bars)},
                liquidity_context=liquidity)


def _rederive(export, pin_file, authority_sha256, definition, census, census_pin, opportunity_file, opportunity_pin):
    query, authority = _read_admission(export, pin_file, authority_sha256)
    opportunity_definition = _opportunity_definition(opportunity_file, opportunity_pin, query)
    source = _census_inputs(query)
    coverage = reconcile(census, census_pin, source=source, source_pin=_digest(source),
                         definition=opportunity_definition, definition_pin=opportunity_pin, decisions=[])
    need(coverage['status'] == 'PARTIAL' and not coverage['dispositions'],
         'CYCLE3_UNAVAILABLE_CENSUS_SCOPE')
    plugin = scanner.register_strategy_plugin(
        definition, config_digest=scanner.manual_config_digest(definition))
    config = plugin['payload']
    policy = scanner.research_signal_policy(source_class='OWNER_LOCAL_RECOVERY_DIAGNOSTIC')
    strategy = dict(strategy_id=config['strategy_id'], strategy_version=config['strategy_version'],
                    definition_sha256=config['definition_digest'],
                    plugin_sha256=plugin['sha256'], config_sha256=config['config_digest'],
                    plugin_code_sha256=config['evaluator_code_sha256'],
                    signal_policy_sha256=policy['sha256'])
    if 'strategy_dna' in authority:
        from research_wp_r0.strategy_dna_v2 import StrategyDNAV2

        dna = authority['strategy_dna']
        validated = StrategyDNAV2.from_json(canonical(dna).decode('utf-8'),
                                            v1_definition=scanner._definition(definition),
                                            expected_digest=dna['digest'])
        need(all(validated.spec[key] == config[key] for key in ('strategy_id', 'strategy_version')),
             'CYCLE3_DNA_IDENTITY')
        strategy['dna_sha256'] = validated.digest
        strategy['dna_unavailability_reason'] = None
    else:
        strategy['dna_sha256'] = None
        strategy['dna_unavailability_reason'] = 'NO_INDEPENDENTLY_PINNED_DNA'
    expected = dict(strategy_definition_sha256=strategy['definition_sha256'],
                    strategy_plugin_sha256=strategy['plugin_sha256'],
                    config_sha256=strategy['config_sha256'],
                    scanner_evaluator_code_sha256=strategy['plugin_code_sha256'],
                    scanner_policy_sha256=strategy['signal_policy_sha256'])
    from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory

    expected['factory_code_sha256'] = seal(Path(factory.__file__).read_bytes())
    need(authority['factory_pins'] == expected, 'CYCLE3_FACTORY_PIN_MISMATCH')
    plan = dict(authority_sha256=authority_sha256, query_sha256=query['query_sha256'],
                start_ms=query['start_ms'], end_ms=query['end_exclusive_ms'],
                cutoff_ms=query['decision_cutoff_ms'], strategy=strategy,
                adapter_sha256=seal(Path(__file__).read_bytes()))
    plan.update(census_sha256=census_pin, reconciliation_sha256=_digest(coverage),
                opportunity_definition_sha256=opportunity_pin,
                warmup=[opportunity_definition['warmup_start_ms'], query['start_ms']])
    # The detached export contract sets historical_known_at_ms to None.
    # No candidate with this shape is submitted for evaluation or scoring.
    rows = []
    for row in query['bars']:
        need(row['historical_known_at_ms'] is None, 'CYCLE3_UNSUPPORTED_HISTORICAL_WITNESS')
        rows.append(dict(open_ms=row['bar_open_ms'], event_time=row['bar_close_ms'],
                         decision_cutoff=row['bar_open_ms'] + STEP + opportunity_definition['decision_delay_ms'], available_at=None,
                         observation_sha256=row['bar_checksum'], disposition='UNAVAILABLE',
                         reason='HISTORICAL_KNOWN_AT_MS_UNSET'))
    return dict(schema='aql.cycle3.adapter-receipt.v1', **SAFETY, plan=plan,
                run_identity_sha256=_digest(plan), status='UNAVAILABLE',
                source_evidence_class='RETROSPECTIVE_NON_PIT',
                decision_points=rows, plugin_batch_sha256=None,
                retrospective_market_context=_retrospective_context(query['bars']))


def run_adapter(export, pin_file, *, authority_sha256, definition, census, census_pin, opportunity_file, opportunity_pin):
    """Produce a deterministic withheld-evaluation receipt for detached evidence."""
    return _rederive(export, pin_file, authority_sha256, definition, census, census_pin, opportunity_file, opportunity_pin)


def verify_unavailable_handoff(receipt, export, pin_file, *, authority_sha256, definition, census, census_pin, opportunity_file, opportunity_pin):
    """Factory independently reopens pinned evidence before recording refusal."""
    expected = _rederive(export, pin_file, authority_sha256, definition, census, census_pin, opportunity_file, opportunity_pin)
    need(receipt == expected, 'CYCLE3_ADAPTER_RECEIPT_MISMATCH')
    return dict(schema='aql.cycle3.factory-refusal.v1', **SAFETY, census_sha256=census_pin,
                opportunity_definition_sha256=opportunity_pin,
                adapter_receipt_sha256=_digest(expected), authority_sha256=authority_sha256,
                status='UNAVAILABLE', disposition='REFUSE_EVALUATION',
                reason='NO_VERIFIED_DECISION_TIME_AVAILABILITY')


def research_run_manifest(receipt, refusal, *, run_id, started_utc, ended_utc):
    """Record coverage limits with separate run metadata and evidence digests."""
    times = [datetime.fromisoformat(value) for value in (started_utc, ended_utc)]
    need(all(time.utcoffset() is not None and not time.utcoffset().total_seconds()
             for time in times) and times[0] <= times[1]
         and type(run_id) is str and bool(run_id.strip()), 'CYCLE3_MANIFEST_IDENTITY')
    need(receipt.get('schema') == 'aql.cycle3.adapter-receipt.v1'
         and refusal.get('schema') == 'aql.cycle3.factory-refusal.v1'
         and refusal.get('disposition') == 'REFUSE_EVALUATION'
         and refusal.get('authority_sha256') == receipt['plan']['authority_sha256']
         and refusal.get('adapter_receipt_sha256') == _digest(receipt)
         and refusal.get('status') == receipt.get('status') == 'UNAVAILABLE'
         and refusal.get('census_sha256') == receipt['plan'].get('census_sha256')
         and refusal.get('opportunity_definition_sha256') == receipt['plan'].get('opportunity_definition_sha256')
         and receipt.get('plugin_batch_sha256') is None, 'CYCLE3_MANIFEST_EVIDENCE')
    points = receipt['decision_points']
    need(all(row['disposition'] == 'UNAVAILABLE' and row['available_at'] is None
             and row['reason'] == 'HISTORICAL_KNOWN_AT_MS_UNSET' for row in points),
         'CYCLE3_MANIFEST_DECISION_EVIDENCE')
    count = len(points)
    results = dict(opportunities=None, accepted=None, rejected=None, deferred=None, unresolved=None)
    evidence = dict(adapter_sha256=_digest(receipt), factory_sha256=_digest(refusal))
    if 'census_sha256' in receipt['plan']:
        evidence['census_sha256'] = receipt['plan']['census_sha256']
    return dict(schema='aql.research-run-manifest.v1', **SAFETY, run_id=run_id,
                started_utc=started_utc, ended_utc=ended_utc, status=receipt['status'],
                test_conditions=receipt['plan']['strategy'] | {'interval': '15m'},
                market_conditions=receipt['retrospective_market_context'],
                data_conditions=dict(window=[receipt['plan']['start_ms'], receipt['plan']['end_ms']],
                                     source=receipt['source_evidence_class'], availability='UNAVAILABLE',
                                     warmup_window=receipt['plan']['warmup'],
                                     gaps={'status': 'UNAVAILABLE', 'reason': 'GAP_LEDGER_OUTSIDE_ADAPTER_SCOPE'}),
                execution_conditions=dict(adapter_sha256=receipt['plan']['adapter_sha256'],
                                          config_sha256=receipt['plan']['strategy']['config_sha256'],
                                          python=platform.python_version()),
                results=results,
                performance={'status': 'UNAVAILABLE', 'reason': 'FACTORY_REFUSED_EVALUATION'}, evidence=evidence,
                limitations=dict(historical_known_at_ms_unset_count=count,
                                 decision_point_count=len(points),
                                 historical_known_at_ms_unset_share=1.0 if count else None,
                                 reason_counts={'HISTORICAL_KNOWN_AT_MS_UNSET': count}))


def aggregate_manifests(manifests):
    """Group independently pinned run manifests without treating unknown counts as zero."""
    groups, seen = {}, set()
    for manifest, pin in manifests:
        _sealed(manifest, pin)
        need(manifest['schema'] == 'aql.research-run-manifest.v1'
             and all(type(manifest.get(key)) is type(value) and manifest[key] == value
                     for key, value in SAFETY.items())
             and manifest['run_id'] not in seen, 'CYCLE3_AGGREGATION_MANIFEST')
        seen.add(manifest['run_id'])
        strategy = manifest['test_conditions']
        start, end = manifest['data_conditions']['window']
        key = (strategy['strategy_id'], strategy['strategy_version'], strategy['config_sha256'],
               _digest(manifest['market_conditions']), start, end)
        groups.setdefault(key, []).append(dict(run_id=manifest['run_id'], sha256=pin,
                                               status=manifest['status'], results=manifest['results'],
                                               limitations=manifest['limitations']))
    return [dict(strategy_id=key[0], strategy_version=key[1], config_sha256=key[2],
                 market_context_sha256=key[3], window=list(key[4:]),
                 runs=sorted(rows, key=lambda row: row['run_id']))
            for key, rows in sorted(groups.items())]
