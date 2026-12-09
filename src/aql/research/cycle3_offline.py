"""Offline Cycle 3 handoff for detached data lacking decision-time witnesses."""

from datetime import datetime
from pathlib import Path

from aql.research.cycle3_admission import _read_admission
from aql.research.cycle3_census import SAFETY, STEP
from aql.warehouse.storage import canonical, need, seal
from tools.scanner_strategy_f import research_strategy_plugin as scanner


def _digest(document):
    return seal(canonical(document))


def _rederive(export, pin_file, authority_sha256, definition):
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


def run_adapter(export, pin_file, *, authority_sha256, definition):
    """Produce a deterministic withheld-evaluation receipt for detached evidence."""
    return _rederive(export, pin_file, authority_sha256, definition)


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
         and refusal.get('status') == receipt.get('status') == 'UNAVAILABLE',
         'CYCLE3_MANIFEST_EVIDENCE')
    points = receipt['decision_points']
    count = sum(row['reason'] == 'HISTORICAL_KNOWN_AT_MS_UNSET' for row in points)
    return dict(schema='aql.research-run-manifest.v1', **SAFETY, run_id=run_id,
                started_utc=started_utc, ended_utc=ended_utc, status='UNAVAILABLE',
                test_conditions=receipt['plan']['strategy'] | {'interval': '15m'},
                market_conditions='UNAVAILABLE',
                data_conditions=dict(window=[receipt['plan']['start_ms'], receipt['plan']['end_ms']],
                                     source=receipt['source_evidence_class']),
                execution_conditions=dict(adapter_sha256=receipt['plan']['adapter_sha256']),
                results=dict(opportunities=None, accepted=None, rejected=None, deferred=None),
                performance=None, evidence=dict(adapter_sha256=_digest(receipt),
                                                factory_sha256=_digest(refusal)),
                limitations=dict(historical_known_at_ms_unset_count=count,
                                 decision_point_count=len(points),
                                 historical_known_at_ms_unset_share=count / len(points) if points else None))
