import json

import pytest

from aql.holdout import HOLDOUT_START_MS
from aql.research.cycle3_admission import verify_detached_source, verify_factory_handoff
from aql.warehouse.storage import canonical, seal
from research_wp_r0.aql_warehouse_research_export_v1 import query_export
from tests.test_warehouse import DAY, KEY, START, fixture, warehouse


@pytest.fixture
def evidence(tmp_path):
    store = warehouse(tmp_path / 'fixture-store')
    raw, check = fixture(count=15)
    with store.writer():
        store.import_archive(raw, check, KEY, observed_ms=START + DAY)
    export = tmp_path / 'export.json'
    export.write_bytes(canonical(store.query('15m', START, START + 900_000,
                                             cutoff_ms=START + DAY, include_registry=True)))
    export_pin = seal(export.read_bytes())
    query = query_export(export, expected_sha256=export_pin, max_end_ms=HOLDOUT_START_MS)
    pins = dict(schema='aql.cycle3.source-authority.v1', source_bytes_sha256=export_pin,
                registry_sha256=query['manifest_integrity_sha256'], dataset_id=query['dataset_id'],
                source_version=1, query_sha256=query['query_sha256'], symbol='BTCUSDT',
                interval='15m', start_ms=START, end_ms=START + 900_000,
                cutoff_ms=START + DAY, factory_pins={})
    path = tmp_path / 'authority.json'
    path.write_bytes(canonical(pins))
    return export, path, seal(path.read_bytes()), query


def test_independent_detached_source_pin(evidence):
    export, path, pin, query = evidence
    assert verify_detached_source(export, path, authority_sha256=pin) == query
    assert query['bars'][0]['historical_known_at_ms'] is None
    export.write_bytes(export.read_bytes() + b' ')
    with pytest.raises(ValueError, match='EXPORT_BYTE_PIN'):
        verify_detached_source(export, path, authority_sha256=pin)


def test_resealed_authority_does_not_override_custody(evidence):
    export, path, pin, _ = evidence
    altered = json.loads(path.read_bytes())
    altered['cutoff_ms'] += 1
    path.write_bytes(canonical(altered))
    with pytest.raises(ValueError, match='CYCLE3_AUTHORITY_PIN_MISMATCH'):
        verify_detached_source(export, path, authority_sha256=pin)
    with pytest.raises(ValueError, match='CYCLE3_SOURCE_PIN_MISMATCH'):
        verify_detached_source(export, path, authority_sha256=seal(path.read_bytes()))


def test_factory_refuses_substituted_strategy(evidence):
    export, path, _, query = evidence
    authority = json.loads(path.read_bytes())
    authority['factory_pins'] = dict.fromkeys((
        'strategy_definition_sha256', 'strategy_plugin_sha256', 'config_sha256',
        'scanner_policy_sha256', 'scanner_evaluator_code_sha256', 'factory_code_sha256'), 'a' * 64)
    path.write_bytes(canonical(authority))
    packet = dict(core_query=query, **authority['factory_pins'])
    packet['strategy_plugin_sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='CYCLE3_FACTORY_PIN_MISMATCH'):
        verify_factory_handoff(packet, export, path, authority_sha256=seal(path.read_bytes()))


def test_detached_window_adapter_factory_and_manifest(evidence):
    from pathlib import Path

    from aql.research.cycle3_offline import (
        research_run_manifest, run_adapter, verify_unavailable_handoff,
    )
    from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory
    from tools.scanner_strategy_f import research_strategy_plugin as scanner

    export, path, _, query = evidence
    definition = json.loads(Path('tools/strategy_service_offline/fixtures/strategies.json')
                            .read_bytes())[0]['payload']['definition']
    plugin = scanner.register_strategy_plugin(
        definition, config_digest=scanner.manual_config_digest(definition))
    policy = scanner.research_signal_policy(source_class='OWNER_LOCAL_RECOVERY_DIAGNOSTIC')
    authority = json.loads(path.read_bytes())
    authority['factory_pins'] = dict(
        strategy_definition_sha256=plugin['payload']['definition_digest'],
        strategy_plugin_sha256=plugin['sha256'], config_sha256=plugin['payload']['config_digest'],
        scanner_evaluator_code_sha256=scanner._code_sha(), scanner_policy_sha256=policy['sha256'],
        factory_code_sha256=seal(Path(factory.__file__).read_bytes()))
    path.write_bytes(canonical(authority))
    args = dict(authority_sha256=seal(path.read_bytes()), definition=definition)
    receipt = run_adapter(export, path, **args)
    assert receipt == run_adapter(export, path, **args)
    assert receipt['decision_points'][0]['available_at'] is None
    assert query['bars'][0]['observation_lower_bound_ms'] is not None
    assert receipt['plugin_batch_sha256'] is None
    refusal = verify_unavailable_handoff(receipt, export, path, **args)
    assert refusal['disposition'] == 'REFUSE_EVALUATION'
    manifest = research_run_manifest(receipt, refusal, run_id='example',
                                     started_utc='2026-12-09T00:00:00Z',
                                     ended_utc='2026-12-09T00:00:01Z')
    assert manifest['limitations'] == dict(historical_known_at_ms_unset_count=1,
                                          decision_point_count=1,
                                          historical_known_at_ms_unset_share=1.0)
    assert manifest['results']['opportunities'] is None
    receipt['decision_points'][0]['available_at'] = query['bars'][0]['bar_close_ms']
    with pytest.raises(ValueError, match='CYCLE3_ADAPTER_RECEIPT_MISMATCH'):
        verify_unavailable_handoff(receipt, export, path, **args)
    from aql.research.cycle3_census import produce
    from aql.research.cycle3_offline import verify_admitted_handoff

    bar = query['bars'][0]
    source = dict(schema='aql.cycle3.market-evidence.v1', symbol='BTCUSDT', interval='15m',
                  source_identity=query['dataset_id'], source_version=str(query['version']),
                  evidence_class='SYNTHETIC_TEST',
                  candles=[dict(open_ms=bar['bar_open_ms'], event_time=bar['bar_close_ms'],
                                available_at=bar['bar_close_ms'] + 1,
                                observation_sha256=bar['bar_checksum'],
                                source_confirmed_close=True, completeness='COMPLETE')])
    scope = dict(schema='aql.cycle3.opportunity-definition.v1', warmup_start_ms=START,
                 start_ms=START, end_ms=START + 900_000, decision_delay_ms=0, directions=['LONG'])
    census = produce(source, seal(canonical(source)), scope, seal(canonical(scope)))
    authority['decision_evidence'] = dict(source=source, opportunity_definition=scope,
                                          census_sha256=seal(canonical(census)))
    path.write_bytes(canonical(authority))
    args.update(authority_sha256=seal(path.read_bytes()), census=census)
    receipt = run_adapter(export, path, **args)
    assert receipt['decision_points'][0]['disposition'] == 'EVALUATED'
    assert receipt['signal_batch'][0]['opportunity_id'] == census['opportunities'][0]['opportunity_id']
    verified = verify_admitted_handoff(receipt, export, path, **args)
    assert verified['disposition'] == 'VERIFIED_RESEARCH_SIGNALS'
    with pytest.raises(ValueError, match='CYCLE3_PIN_MISMATCH'):
        run_adapter(export, path, **(args | {'census': {**census, 'count': 0}}))
    from aql.research.cycle3_offline import aggregate_manifests

    groups = aggregate_manifests([(manifest, seal(canonical(manifest)))])
    assert groups[0]['runs'][0]['results']['opportunities'] is None
    assert groups[0]['runs'][0]['limitations']['historical_known_at_ms_unset_count'] == 1
    with pytest.raises(ValueError, match='CYCLE3_AGGREGATION_MANIFEST'):
        aggregate_manifests([(manifest, seal(canonical(manifest)))] * 2)
