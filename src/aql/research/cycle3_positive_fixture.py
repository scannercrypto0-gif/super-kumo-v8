"""Explicit synthetic Cycle 3 exercise over a deterministic BTC-shaped generator.

This route requires exact generator bytes and has no input for a real witness
or Warehouse root. The Factory query still carries no historical PIT claim.
"""

from contextlib import closing
import json
import sqlite3
import stat
from pathlib import Path

from aql.research.cycle3_census import SAFETY, STEP, _sealed, produce, reconcile
from aql.research.cycle3_offline import _opportunity_definition
from aql.warehouse.storage import canonical, need, seal
from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory
from research_wp_r0.aql_factory_e_research_results_store_v1 import migrate_store_v2
from research_wp_r0.aql_factory_h_research_package_v1 import TABLE
from research_wp_r0.aql_warehouse_research_export_v1 import query_export
from research_wp_r0.strategy_dna_v2 import StrategyDNAV2
from tools.scanner_strategy_b.native15m import _source_windows, native_15m_policy, scan_native15m
from tools.strategy_service_offline.screening import StrategyScreeningSpec
from tools.scanner_strategy_f import research_strategy_plugin as plugin
from tools.atlas_017_research import seal as factory_seal

SOURCE_ID = 'cycle3-synthetic-only-v1'


def fixture_material(start, end, cutoff):
    """Generate both immutable export and independently committed test availability."""
    need(all(type(value) is int for value in (start, end, cutoff))
         and 0 <= start < end <= cutoff < SAFETY['holdout_start_ms']
         and not start % STEP and not end % STEP and (end - start) // STEP <= 4096,
         'CYCLE3_FIXTURE_WINDOW')
    rows, bars = [], []
    for index, opened in enumerate(range(start, end, STEP)):
        price = 100 + index % 30
        closed = opened + STEP - 1
        synthetic = dict(symbol='BTCUSDT', timeframe='15m', source_id=SOURCE_ID, finalized=True,
                         open_ms=opened, close_ms=closed, available_ms=closed + 1,
                         open=price, high=price + 2, low=price - 2, close=price + 1, volume=10)
        rows.append(synthetic)
        witness_id = seal(canonical(synthetic))
        bars.append(factory_seal(dict(schema='aql.research.finalized-timeframe.v1',
                                      source_class='RETROSPECTIVE_NON_PIT', symbol='BTCUSDT', interval='15m',
                                      open_ms=opened, close_exclusive_ms=closed + 1, available_at_ms=closed + 1,
                                      constituent_count=15, constituent_sha256=[witness_id] * 15,
                                      trading_authority='NONE', pit_oos='NOT_ATTESTED',
                                      o=str(price), h=str(price + 2), l=str(price - 2), c=str(price + 1), v='10'))
                    )
    registry = dict(schema='aql.warehouse.registry-snapshot.v1', source_class='RETROSPECTIVE_NON_PIT',
                    trading_authority='NONE', covered_intervals=[[start, end]])
    registry['snapshot_sha256'] = factory_seal(registry)['sha256']
    return (canonical(dict(bars=bars, registry=registry, requested_window=[start, end], cutoff_ms=cutoff)),
            canonical(dict(schema='aql.strategy-service.synthetic-bars.v1', source_id=SOURCE_ID,
                           generation_id=SOURCE_ID, rows=rows)))


def _screen_inputs(witness_pin, start, end, cutoff):
    manifest = dict(schema='aql.strategy-service.source.v1', timeframe='15m', cutoff_ms=cutoff,
                    evidence_class='TEST_ONLY', market='fixture', raw_sha256=witness_pin, source_id=SOURCE_ID,
                    generation_id=SOURCE_ID, start_ms=start, end_exclusive_ms=end)
    universe = dict(schema='aql.strategy-service.universe.v1', cutoff_ms=cutoff,
                    source_raw_sha256=witness_pin, count_unit='SYMBOL', evidence_class='TEST_ONLY',
                    members=[{'symbol': 'BTCUSDT', 'eligible': True, 'membership_available_ms': start}])
    return manifest, universe


def admit_fixture(export, export_pin, witness, witness_pin, *, start, end, cutoff):
    expected_export, expected_witness = fixture_material(start, end, cutoff)
    need(type(witness) is bytes and seal(witness) == witness_pin
         and witness == expected_witness and export_pin == seal(expected_export),
         'CYCLE3_FIXTURE_PROVENANCE')
    query = query_export(export, expected_sha256=export_pin, max_end_ms=end)
    manifest, universe = _screen_inputs(witness_pin, start, end, cutoff)
    admitted, errors, status = _source_windows(witness, manifest, universe, cutoff)
    need(not errors and status == 'SYNTHETIC_TEST_ONLY_NATIVE_15M', 'CYCLE3_FIXTURE_ADMISSION')
    observations = []
    for source, bar in zip(admitted['BTCUSDT'], query['bars'], strict=True):
        need(source['open_ms'] == bar['bar_open_ms'] and bar['historical_known_at_ms'] is None,
             'CYCLE3_FIXTURE_OBSERVATION')
        observations.append(dict(open_ms=source['open_ms'], event_time=source['close_ms'],
                                 available_at=source['available_ms'], observation_sha256=bar['bar_checksum'],
                                 source_confirmed_close=True, completeness='COMPLETE'))
    return query, dict(schema='aql.cycle3.market-evidence.v1', evidence_class='SYNTHETIC_TEST',
                       symbol='BTCUSDT', interval='15m', source_identity=SOURCE_ID,
                       source_version='1', candles=observations)


def _run_offline_service(definition, witness, start, end, cutoff):
    root = Path(__file__).resolve().parents[3]
    retained = json.loads((root / 'tools/strategy_service_offline/fixtures/strategies.json').read_bytes())
    matches = [row['payload'] for row in retained if row['payload']['definition'] == definition]
    need(len(matches) == 1, 'CYCLE3_FIXTURE_STRATEGY_SCOPE')
    template = matches[0]
    dna = template['dna']['dna']
    dna['scanner_profile'].update(allowed_symbols=['BTCUSDT'], allowed_venues=['fixture'])
    dna['provenance'].update(allowed_sources=[SOURCE_ID], source_generation_id=SOURCE_ID)
    parsed = StrategyDNAV2(dna, v1_definition=plugin._definition(definition))
    spec = StrategyScreeningSpec.from_existing(
        definition, json.loads(parsed.to_json()), timeframe=template['timeframe'],
        market='fixture', max_source_age_ms=template['max_source_age_ms']).receipt()
    policy = native_15m_policy(spec).receipt()
    manifest, universe = _screen_inputs(seal(witness), start, end, cutoff)
    screened = scan_native15m([policy], [spec], witness, manifest, universe, cutoff_ms=cutoff, symbol_budget=1)
    nomination = screened.data['nominations'][0]['payload']
    need(screened.data['source_status'] == 'SYNTHETIC_TEST_ONLY_NATIVE_15M'
         and nomination['status'] in ('SELECTED', 'REJECTED')
         and screened.data['unique_feature_computations'] > 0, 'CYCLE3_OFFLINE_SERVICE_REFUSED')
    return screened.receipt()


def evaluate_fixture(export, export_pin, *, query, source, opportunity_file, opportunity_pin,
                     census, census_pin, definition):
    start, end, cutoff = (query[key] for key in ('start_ms', 'end_exclusive_ms', 'decision_cutoff_ms'))
    _, witness = fixture_material(start, end, cutoff)
    verified_query, verified_source = admit_fixture(
        export, export_pin, witness, seal(witness), start=start, end=end, cutoff=cutoff)
    need(query == verified_query and source == verified_source, 'CYCLE3_FIXTURE_SOURCE_REPLAY')
    opportunity = _opportunity_definition(opportunity_file, opportunity_pin, query)
    _sealed(census, census_pin)
    need(census == produce(source, seal(canonical(source)), opportunity, opportunity_pin)
         and source['evidence_class'] == 'SYNTHETIC_TEST' and bool(census['opportunities']),
         'CYCLE3_FIXTURE_CENSUS')
    registered = plugin.register_strategy_plugin(definition, config_digest=plugin.manual_config_digest(definition))
    policy = plugin.research_signal_policy(source_class='TEST_ONLY')
    evaluated = plugin.evaluate_strategy_plugin(registered, query, warehouse_root=None, policy=policy,
                                                warehouse_export=(export, export_pin))
    cost = {field: '1' for field in factory.COST_KEYS}
    cost['funding_bps_per_bar'] = '0'
    fees = factory_seal(dict(schema=factory.COST_SCHEMA, costs=cost, market='SPOT', direction='LONG',
                             scenario_class='SYNTHETIC_TEST_EXPLICIT', owner_operator_authorized=False,
                             fill_semantics='NEXT_ELIGIBLE_OPEN_UNKNOWN_ON_INTRABAR_TOUCH',
                             holdout='SEALED_UNOPENED', trading_authority='NONE'))
    offline_service = _run_offline_service(definition, witness, start, end, cutoff)
    experiment_id = 'RESEARCH-H-GENERIC-FIXTURE-' + seal(canonical([census_pin, offline_service['sha256']]))[:24]
    packet = factory_seal(dict(
        schema=factory.SCHEMA, experiment_id=experiment_id,
        strategy_plugin=registered, scanner_signal_policy=policy, scanner_signal_batch=evaluated,
        core_query=query, operator_cost_policy=fees, factory_code_sha256=seal(Path(factory.__file__).read_bytes()),
        source_query_sha256=query['query_sha256'], source_bytes_sha256=export_pin,
        manifest_integrity_sha256=query['manifest_integrity_sha256'],
        strategy_definition_sha256=registered['payload']['definition_digest'],
        strategy_plugin_sha256=registered['sha256'], config_sha256=registered['payload']['config_digest'],
        scanner_policy_sha256=policy['sha256'], scanner_evaluator_code_sha256=plugin._code_sha(),
        decision_cutoff_ms=query['decision_cutoff_ms'], holdout='SEALED_UNOPENED',
        historical_pit='NOT_ATTESTED', trading_authority='NONE', source_ack_sha256=None,
        strategy_approval_sha256=None, factory_consumer_ack_sha256=None))
    return dict(factory_packet=packet, offline_service=offline_service)


def factory_fixture(adapter, database, *, evaluate_args):
    expected = evaluate_fixture(**evaluate_args)
    need(adapter == expected and adapter['factory_packet']['scanner_signal_policy']['payload']['source_class'] == 'TEST_ONLY',
         'CYCLE3_FIXTURE_FACTORY_SUBSTITUTION')
    need(not database.exists() and not database.is_symlink(), 'CYCLE3_FIXTURE_FACTORY_DATABASE')
    packet = adapter['factory_packet']
    migrate_store_v2(database)
    result = factory.run_factory_h_generic_research(packet, database)
    return dict(schema='aql.cycle3.fixture-factory.v1', **SAFETY, status='PASS',
                packet_sha256=packet['sha256'], offline_service_sha256=adapter['offline_service']['sha256'], result=result, db_sha256=seal(database.read_bytes()))


def _factory_readback(database, packet, accepted):
    need(factory_seal({key: value for key, value in packet.items() if key != 'sha256'}) == packet,
         'CYCLE3_FACTORY_PACKET_PIN')
    database = Path(database).absolute()
    for component in (database, *database.parents):
        info = component.lstat()
        need(not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'CYCLE3_FACTORY_READBACK_PATH')
    info = database.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 16 * 1024 * 1024
         and seal(database.read_bytes()) == accepted['db_sha256'], 'CYCLE3_FACTORY_DATABASE_PIN')
    result = accepted['result']
    body = {key: value for key, value in result.items() if key != 'receipt_sha256'}
    need(factory_seal(body)['sha256'] == result['receipt_sha256'], 'CYCLE3_FACTORY_RESULT_PIN')
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
        stored = connection.execute(
            f'SELECT canonical_sha256, document, immutable FROM {TABLE} WHERE experiment_id = ?',
            (packet['experiment_id'],)).fetchone()
    need(stored is not None and stored[2] == 1, 'CYCLE3_FACTORY_PACKAGE_MISSING')
    package = json.loads(stored[1])
    ledger, report = package['trade_event_ledger'], package['factory_report']
    for artifact, pin in ((package, result['package_sha256']), (ledger, result['trade_ledger_sha256']),
                          (report, result['factory_report_sha256'])):
        need(factory_seal({key: value for key, value in artifact.items() if key != 'sha256'}) == artifact
             and artifact['sha256'] == pin, 'CYCLE3_FACTORY_PACKAGE_PIN')
    batch = plugin.verify_factory_signal_batch(packet['scanner_signal_batch'])
    need(stored[0] == package['sha256'] and result['input_sha256'] == package['input_sha256'] == packet['sha256']
         and result['scanner_batch_sha256'] == ledger['scanner_receipt_sha256'] == batch.sha256
         and report['ledger_sha256'] == ledger['sha256'], 'CYCLE3_FACTORY_READBACK_BINDING')
    return batch.data['events'], ledger['events']


def reconcile_fixture(*, query, source, opportunity_file, opportunity_pin, census, census_pin,
                      packet, accepted, database, retained_evidence=None):
    need(accepted['packet_sha256'] == packet['sha256'] and accepted['status'] == 'PASS',
         'CYCLE3_FIXTURE_FACTORY_BINDING')
    definition = _opportunity_definition(opportunity_file, opportunity_pin, query)
    scanner_rows, factory_rows = _factory_readback(database, packet, accepted)
    scanner_events = {event['bar_open_ms']: event for event in scanner_rows}
    factory_events = {event['bar_open_ms']: event for event in factory_rows}
    decisions, objects, anchors = [], {}, {}
    for row in census['opportunities']:
        opened, identity = row['open_ms'], row['opportunity_id']
        event, factory_event = scanner_events[opened], factory_events[opened]
        need(factory_event['scanner_event_sha256'] == event['event_sha256']
             and factory_event['signal_state'] == event['signal_state']
             and event['source_observed'] is True and factory_event['source_observed'] is True,
             'CYCLE3_ENGINE_DELIVERY_BINDING')
        anchor = dict(scanner_event_sha256=event['event_sha256'],
                      factory_event_sha256=seal(canonical(factory_event)),
                      factory_result_sha256=accepted['result']['receipt_sha256'])
        anchors[identity] = anchor
        disposition = 'REJECTED' if factory_event['signal_state'] == 'UNKNOWN' else 'ACCEPTED'
        reason = 'FIXTURE_INDICATOR_WARMUP' if disposition == 'REJECTED' else 'FIXTURE_SIGNAL_EVALUATED'
        delivery = canonical(dict(schema='aql.cycle3.delivery-evidence.v2', opportunity_id=identity,
                                  observation_sha256=row['observation_sha256'], decision_cutoff=row['decision_cutoff'],
                                  engine=anchor))
        delivery_pin = seal(delivery)
        decision = dict(opportunity_id=identity, disposition=disposition, reason=reason)
        raw = canonical(dict(decision, schema='aql.cycle3.decision-evidence.v1', delivery_sha256=delivery_pin))
        decision_pin = seal(raw)
        decisions.append(dict(decision, evidence_sha256=decision_pin))
        objects.update({delivery_pin: delivery, decision_pin: raw})
    evidence = dict(decisions=decisions, objects={pin: json.loads(raw) for pin, raw in objects.items()})
    if retained_evidence is not None:
        need(retained_evidence == evidence, 'CYCLE3_RETAINED_ENGINE_EVIDENCE')
    result = reconcile(census, census_pin, source=source, source_pin=seal(canonical(source)),
                       definition=definition, definition_pin=opportunity_pin, decisions=decisions,
                       evidence_objects=objects, engine_deliveries=anchors)
    return dict(result, retained_engine_evidence=evidence)
