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
