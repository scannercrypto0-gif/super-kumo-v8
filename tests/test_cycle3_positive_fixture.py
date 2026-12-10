import json
from pathlib import Path

import pytest

from aql.research.cycle3_census import STEP, produce
from aql.research.cycle3_positive_fixture import (
    admit_fixture, evaluate_fixture, factory_fixture, fixture_material, reconcile_fixture,
)
from aql.warehouse.storage import canonical, seal


def test_synthetic_native15m_offline_admission_plugin_and_factory(tmp_path):
    begin, end = 0, 40 * STEP
    raw, witness = fixture_material(begin, end, end)
    export = tmp_path / 'fixture.json'
    export.write_bytes(raw)
    pins = dict(export=export, export_pin=seal(raw), witness=witness, witness_pin=seal(witness),
                start=begin, end=end, cutoff=end)
    with pytest.raises(ValueError, match='CYCLE3_FIXTURE_PROVENANCE'):
        admit_fixture(**(pins | {'witness': b'other'}))
    query, source = admit_fixture(**pins)
    opportunity = dict(schema='aql.cycle3.opportunity-definition.v1', warmup_start_ms=begin,
                       start_ms=begin, end_ms=end, decision_delay_ms=0, directions=['LONG'])
    path = tmp_path / 'opportunity.json'
    path.write_bytes(canonical(opportunity))
    opportunity_pin = seal(path.read_bytes())
    census = produce(source, seal(canonical(source)), opportunity, opportunity_pin)
    strategy = json.loads(Path('tools/strategy_service_offline/fixtures/strategies.json')
                          .read_bytes())[0]['payload']['definition']
    evidence = dict(query=query, source=source, opportunity_file=path, opportunity_pin=opportunity_pin,
                    census=census, census_pin=seal(canonical(census)))
    args = dict(evidence, export=export, export_pin=seal(raw), definition=strategy)
    adapter = evaluate_fixture(**args)
    packet = adapter['factory_packet']
    assert adapter['offline_service']['payload']['unique_feature_computations'] > 0
    counts = packet['scanner_signal_batch']['payload']['signal_counts']
    assert sum(counts.values()) == 40 and counts['UNKNOWN'] < 40
    with pytest.raises(ValueError, match='FACTORY_SUBSTITUTION'):
        factory_fixture(adapter | {'factory_packet': packet | {'sha256': '0' * 64}}, tmp_path / 'refused.sqlite', evaluate_args=args)
    database = tmp_path / 'factory.sqlite'
    accepted = factory_fixture(adapter, database, evaluate_args=args)
    reconciliation = reconcile_fixture(**evidence, packet=packet, accepted=accepted, database=database)
    with pytest.raises(ValueError, match='CYCLE3_FACTORY_PACKET_PIN'):
        reconcile_fixture(**evidence, packet=packet | {'config_sha256': '0' * 64},
                          accepted=accepted, database=database)
    retained = reconciliation['retained_engine_evidence']
    assert reconcile_fixture(**evidence, packet=packet, accepted=accepted, database=database,
                             retained_evidence=retained) == reconciliation
    altered = json.loads(canonical(retained))
    delivery = next(value for value in altered['objects'].values() if 'engine' in value)
    delivery['engine']['factory_event_sha256'] = '0' * 64
    with pytest.raises(ValueError, match='CYCLE3_RETAINED_ENGINE_EVIDENCE'):
        reconcile_fixture(**evidence, packet=packet, accepted=accepted, database=database,
                          retained_evidence=altered)
    assert accepted['result']['factory_report_sha256']
    assert accepted['offline_service_sha256'] == adapter['offline_service']['sha256']
    assert reconciliation['status'] == 'PASS'
    assert len(reconciliation['dispositions']) == 40
    assert all(row['historical_known_at_ms'] is None for row in query['bars'])
