"""Offline Cycle 3 handoff for detached data lacking decision-time witnesses."""

from datetime import datetime
from pathlib import Path

from aql.research.cycle3_admission import _read_admission
from aql.research.cycle3_census import SAFETY, STEP, _fields, _sealed, produce, reconcile
from aql.warehouse.storage import canonical, need, seal
from tools.scanner_strategy_f import research_strategy_plugin as scanner


def _digest(document):
    return seal(canonical(document))


def _rederive(export, pin_file, authority_sha256, definition, census=None):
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
    if 'decision_evidence' in authority:
        return _evaluate_admitted(query, authority['decision_evidence'], plan, definition, census)
    need(census is None, 'CYCLE3_CENSUS_WITHOUT_AUTHORITY')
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


def run_adapter(export, pin_file, *, authority_sha256, definition, census=None):
    """Produce a deterministic withheld-evaluation receipt for detached evidence."""
    return _rederive(export, pin_file, authority_sha256, definition, census)


def _evaluate_admitted(query, evidence, plan, definition, census):
    _fields(evidence, 'source opportunity_definition census_sha256', 'CYCLE3_WITNESS_SHAPE')
    source = evidence['source']
    opportunity_definition = evidence['opportunity_definition']
    source_pin, definition_pin = _digest(source), _digest(opportunity_definition)
    census_pin = evidence['census_sha256']
    _sealed(census, census_pin)
    need(census == produce(source, source_pin, opportunity_definition, definition_pin),
         'CYCLE3_CENSUS_DRIFT')
    bars = query['bars']
    need(source['source_identity'] == query['dataset_id']
         and source['source_version'] == str(query['version'])
         and opportunity_definition['warmup_start_ms'] == query['start_ms']
         and opportunity_definition['end_ms'] == query['end_exclusive_ms']
         and opportunity_definition['end_ms'] + opportunity_definition['decision_delay_ms']
         <= query['decision_cutoff_ms'], 'CYCLE3_WITNESS_SCOPE')
    witnessed = {row['open_ms']: row for row in source['candles']}
    by_open = {row['bar_open_ms']: row for row in bars}
    need(all(opened in by_open and row['observation_sha256'] == by_open[opened]['bar_checksum']
             and row['event_time'] == by_open[opened]['bar_close_ms']
             and (row['available_at'] is None or row['available_at'] >= opened + STEP)
             for opened, row in witnessed.items()), 'CYCLE3_WITNESS_BINDING')

    excluded = {row['open_ms']: row['reason'] for row in census['exclusions']}
    runs, contiguous = [], []
    points = []
    for bar in bars:
        opened = bar['bar_open_ms']
        witness = witnessed.get(opened)
        available = witness['available_at'] if witness else None
        reason = excluded.get(opened)
        cutoff = opened + STEP + opportunity_definition['decision_delay_ms']
        if reason is None or reason == 'WARMUP_EXCLUDED':
            contiguous.append(bar)
        else:
            if contiguous:
                runs.append(contiguous)
                contiguous = []
        if opened >= opportunity_definition['start_ms']:
            points.append(dict(open_ms=opened, event_time=bar['bar_close_ms'],
                               decision_cutoff=cutoff, available_at=available,
                               observation_sha256=bar['bar_checksum'],
                               disposition='UNAVAILABLE' if reason else 'EVALUATED',
                               reason=('HISTORICAL_KNOWN_AT_MS_UNSET' if available is None else reason)))
    if contiguous:
        runs.append(contiguous)
    plugin_definition = scanner._definition(definition)
    states = {closed: signal for run in runs for closed, signal in scanner._eval_strategy(plugin_definition, run)}
    signals = [dict(opportunity_id=row['opportunity_id'], state=states[row['event_time']])
               for row in census['opportunities']]
    batch_pin = _digest(signals)
    decisions = [dict(opportunity_id=row['opportunity_id'],
                      disposition='DEFERRED' if row['state'] == 'UNKNOWN' else 'ACCEPTED',
                      reason='STRATEGY_CONTEXT_UNAVAILABLE' if row['state'] == 'UNKNOWN' else 'SIGNAL_EVALUATED',
                      evidence_sha256=batch_pin) for row in signals]
    coverage = reconcile(census, census_pin, source=source, source_pin=source_pin,
                         definition=opportunity_definition, definition_pin=definition_pin, decisions=decisions)
    plan = dict(plan, census_sha256=census_pin, evaluation_start_ms=opportunity_definition['start_ms'])
    status = 'UNAVAILABLE' if not signals else 'PARTIAL' if (
        coverage['status'] != 'PASS' or any(row['state'] == 'UNKNOWN' for row in signals)) else 'PASS'
    return dict(schema='aql.cycle3.adapter-receipt.v1', **SAFETY, plan=plan,
                run_identity_sha256=_digest(plan), status=status,
                source_evidence_class=source['evidence_class'], decision_points=points,
                plugin_batch_sha256=batch_pin, signal_batch=signals, reconciliation=coverage)


def verify_admitted_handoff(receipt, export, pin_file, *, authority_sha256, definition, census):
    """Read independent evidence again and validate the causal signal handoff."""
    expected = _rederive(export, pin_file, authority_sha256, definition, census)
    need(receipt == expected, 'CYCLE3_ADAPTER_RECEIPT_MISMATCH')
    return dict(schema='aql.cycle3.factory-admission.v1', **SAFETY,
                adapter_receipt_sha256=_digest(expected), authority_sha256=authority_sha256,
                status=expected['status'], census_sha256=expected['plan']['census_sha256'],
                plugin_batch_sha256=expected['plugin_batch_sha256'],
                disposition='VERIFIED_RESEARCH_SIGNALS' if expected['signal_batch'] else 'REFUSE_EVALUATION')


def verify_unavailable_handoff(receipt, export, pin_file, *, authority_sha256, definition):
    """Factory independently reopens pinned evidence before recording refusal."""
    expected = _rederive(export, pin_file, authority_sha256, definition)
    need(receipt == expected, 'CYCLE3_ADAPTER_RECEIPT_MISMATCH')
    return dict(schema='aql.cycle3.factory-refusal.v1', **SAFETY,
                adapter_receipt_sha256=_digest(expected), authority_sha256=authority_sha256,
                status='UNAVAILABLE', disposition='REFUSE_EVALUATION',
                reason='NO_VERIFIED_DECISION_TIME_AVAILABILITY')


def research_run_manifest(receipt, refusal, *, run_id, started_utc, ended_utc):
    """Record coverage limits with separate run metadata and evidence digests."""
    times = [datetime.fromisoformat(value) for value in (started_utc, ended_utc)]
    need(all(time.utcoffset() is not None and not time.utcoffset().total_seconds()
             for time in times) and times[0] <= times[1]
         and type(run_id) is str and bool(run_id.strip()), 'CYCLE3_MANIFEST_IDENTITY')
    need(refusal.get('adapter_receipt_sha256') == _digest(receipt)
         and refusal.get('status') == receipt.get('status')
         and receipt['status'] in ('UNAVAILABLE', 'PARTIAL', 'PASS'),
         'CYCLE3_MANIFEST_EVIDENCE')
    points = receipt['decision_points']
    count = sum(row['reason'] == 'HISTORICAL_KNOWN_AT_MS_UNSET' for row in points)
    reconciliation = receipt.get('reconciliation')
    dispositions = reconciliation['dispositions'] if reconciliation else None
    results = dict(opportunities=len(dispositions) if dispositions is not None else None)
    for label in ('accepted', 'rejected', 'deferred', 'unresolved'):
        results[label] = sum(row['disposition'] == label.upper() for row in dispositions) if dispositions is not None else None
    return dict(schema='aql.research-run-manifest.v1', **SAFETY, run_id=run_id,
                started_utc=started_utc, ended_utc=ended_utc, status=receipt['status'],
                test_conditions=receipt['plan']['strategy'] | {'interval': '15m'},
                market_conditions='UNAVAILABLE',
                data_conditions=dict(window=[receipt['plan']['start_ms'], receipt['plan']['end_ms']],
                                     source=receipt['source_evidence_class']),
                execution_conditions=dict(adapter_sha256=receipt['plan']['adapter_sha256']),
                results=results,
                performance=None, evidence=dict(adapter_sha256=_digest(receipt),
                                                factory_sha256=_digest(refusal)),
                limitations=dict(historical_known_at_ms_unset_count=count,
                                 decision_point_count=len(points),
                                 historical_known_at_ms_unset_share=count / len(points) if points else None))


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
