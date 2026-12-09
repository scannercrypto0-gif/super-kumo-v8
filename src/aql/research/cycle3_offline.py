"""Offline Cycle 3 handoff for detached data lacking decision-time witnesses."""

from datetime import datetime
from pathlib import Path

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
    start, end = query['start_ms'], query['end_exclusive_ms']
    definition = dict(schema='aql.cycle3.opportunity-definition.v1', warmup_start_ms=start,
                      start_ms=start, end_ms=end, decision_delay_ms=0, directions=['LONG'])
    return source, definition


def commit_detached_census(export, pin_file, *, authority_sha256):
    """Produce the census before strategy evaluation using market evidence only."""
    query, _ = _read_admission(export, pin_file, authority_sha256)
    source, definition = _census_inputs(query)
    return produce(source, _digest(source), definition, _digest(definition))


def _rederive(export, pin_file, authority_sha256, definition, census, census_pin):
    query, authority = _read_admission(export, pin_file, authority_sha256)
    plugin = scanner.register_strategy_plugin(
        definition, config_digest=scanner.manual_config_digest(definition))
    config = plugin['payload']
    policy = scanner.research_signal_policy(source_class='OWNER_LOCAL_RECOVERY_DIAGNOSTIC')
    strategy = dict(strategy_id=config['strategy_id'], strategy_version=config['strategy_version'],
                    definition_sha256=config['definition_digest'],
                    plugin_sha256=plugin['sha256'], config_sha256=config['config_digest'],
                    plugin_code_sha256=config['evaluator_code_sha256'],
                    signal_policy_sha256=policy['sha256'])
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
    if census is not None or census_pin is not None:
        source, opportunity_definition = _census_inputs(query)
        coverage = reconcile(census, census_pin, source=source, source_pin=_digest(source),
                             definition=opportunity_definition, definition_pin=_digest(opportunity_definition),
                             decisions=[])
        need(coverage['status'] == 'PARTIAL' and not coverage['dispositions'],
             'CYCLE3_UNAVAILABLE_CENSUS_SCOPE')
        plan['census_sha256'] = census_pin
        plan['reconciliation_sha256'] = _digest(coverage)
    # The detached export contract sets historical_known_at_ms to None.
    # No candidate with this shape is submitted for evaluation or scoring.
    rows = []
    for row in query['bars']:
        need(row['historical_known_at_ms'] is None, 'CYCLE3_UNSUPPORTED_HISTORICAL_WITNESS')
        rows.append(dict(open_ms=row['bar_open_ms'], event_time=row['bar_close_ms'],
                         decision_cutoff=row['bar_open_ms'] + STEP, available_at=None,
                         observation_sha256=row['bar_checksum'], disposition='UNAVAILABLE',
                         reason='HISTORICAL_KNOWN_AT_MS_UNSET'))
    return dict(schema='aql.cycle3.adapter-receipt.v1', **SAFETY, plan=plan,
                run_identity_sha256=_digest(plan), status='UNAVAILABLE',
                source_evidence_class='RETROSPECTIVE_NON_PIT',
                decision_points=rows, plugin_batch_sha256=None)


def run_adapter(export, pin_file, *, authority_sha256, definition, census=None, census_pin=None):
    """Produce a deterministic withheld-evaluation receipt for detached evidence."""
    return _rederive(export, pin_file, authority_sha256, definition, census, census_pin)


def verify_unavailable_handoff(receipt, export, pin_file, *, authority_sha256, definition, census=None, census_pin=None):
    """Factory independently reopens pinned evidence before recording refusal."""
    expected = _rederive(export, pin_file, authority_sha256, definition, census, census_pin)
    need(receipt == expected, 'CYCLE3_ADAPTER_RECEIPT_MISMATCH')
    binding = {'census_sha256': census_pin} if census_pin is not None else {}
    return dict(schema='aql.cycle3.factory-refusal.v1', **binding, **SAFETY,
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
                market_conditions='UNAVAILABLE',
                data_conditions=dict(window=[receipt['plan']['start_ms'], receipt['plan']['end_ms']],
                                     source=receipt['source_evidence_class']),
                execution_conditions=dict(adapter_sha256=receipt['plan']['adapter_sha256']),
                results=results,
                performance=None, evidence=evidence,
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
