"""Offline synthetic fixtures for the exact ETH December documentation."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from aql.warehouse import gap_registry, native_anomaly as native, quarantine, registry
from aql.warehouse.diagnose import diagnose_archive
from aql.warehouse.engine import HistoricalWarehouse
from aql.warehouse.source import HOST, archive_window
from aql.warehouse.storage import canonical, seal
from tests.test_september_correction import eth_source, generated_source, legacy_eth_rejection


KEY = native.ETH_DECEMBER_KEY
START, END = archive_window(KEY, symbol='ETHUSDT')


def test_sealed_entry_and_coordinator_attestation():
    pin = native.catalog()[KEY]
    assert seal(native.CATALOG.read_bytes().replace(b'\r\n', b'\n')) == native.CATALOG_SHA256
    assert pin == dict(key=KEY,
        zip_sha256='3b6a9be23a2f36d0a2934f9c3b979ada13d0e405f73d69978db637b685389b16',
        checksum_object_sha256='56f1b711478524b43e2ed61aa95ecd5157795dd9de3432a9604901d9872dd3b0',
        csv_sha256='609241ea57aa6963f1d8d8b4edba36b07691b5b8971c711cfa160848fdc4f9ec',
        rows=44564, failed_rows=20403, close_failures=3, offgrid_failures=20401,
        failing_list_sha256='35a6b84ad5db1af96fa63118762d3ddbe7b2054e461b436ccb2bea9306b22bef',
        first_fail=1512367200000, last_fail=1513600140000, disposition='FILE_EXCLUDED')
    assert native._ETH_DECEMBER_B2 == dict(
        excluded_opens_count=pin['rows'], excluded_first=START, excluded_last=END - 60000,
        excluded_opens_json_sha256='c7e108ecd23a3238b82ac1d48f1ad5f2d3e4e83e0143c85d50377e424257a0cd',
        source_open_time_gaps=[[1513591280810,1513592040000],[1513600200000,1513604040000]])
    assert (START, END, (END-START)//60000) == (1512086400000, 1514764800000, 44640)
    notice = (Path(__file__).resolve().parents[1] / 'docs/research/nine-coin-download.md').read_text(encoding='utf-8')
    assert KEY in notice and 'catalog/registry/event-<12-digit-sequence>.json' in notice
    assert 'GAP_FILLING_POSTPONED_UNTIL_ACTUAL_OPERATION' in notice


@pytest.fixture
def december(tmp_path, monkeypatch):
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol='ETHUSDT')
    name = KEY.rsplit('/', 1)[1]
    opens = [START, START + 60_000, START + 120_001]
    csv = ''.join(f'{t},1,2,1,1,3,{t+59999-(i==1)},4,1,2,3,0\n'
                  for i, t in enumerate(opens)).encode()
    output = BytesIO()
    with ZipFile(output, 'w') as archive:
        archive.writestr(name[:-4] + '.csv', csv)
    raw = output.getvalue()
    checksum = f'{seal(raw)}  {name}\n'.encode()
    pins = dict(key=KEY, zip_sha256=seal(raw), checksum_object_sha256=seal(checksum),
                csv_sha256=seal(csv), rows=3, failed_rows=2, close_failures=1, offgrid_failures=1,
                failing_list_sha256=seal(f'{opens[1]},close\n{opens[2]},offgrid\n'.encode()),
                first_fail=opens[1], last_fail=opens[2], disposition='FILE_EXCLUDED')
    monkeypatch.setattr(native, 'catalog', lambda: {KEY: pins})
    monkeypatch.setattr(native, '_ETH_DECEMBER_B2', dict(
        excluded_opens_count=3, excluded_first=opens[0], excluded_last=opens[-1],
        excluded_opens_json_sha256=seal(canonical(opens)),
        source_open_time_gaps=[[START + 120_000, START + 120_001]]))
    legacy = diagnose_archive(raw, checksum, KEY, observed_ms=END, symbol=store.symbol)
    first = dict(schema='aql.warehouse.rejection.v1', key=KEY, source_sha256=seal(raw),
                 checksum_sha256=seal(checksum), observed_ms=END, trading_authority='NONE',
                 policy_ref='STRICT_NATIVE_VALIDATION', reason='NATIVE_TIME_OR_MARKET_FIELDS')
    second = dict(key=KEY, reason=first['reason'], error_type='ValueError', native_diagnostic=legacy)
    with store.writer():
        pass
    store.path(f'raw/{seal(raw)}.zip').write_bytes(raw)
    store.path(f'raw/{seal(checksum)}.CHECKSUM').write_bytes(checksum)
    return store, raw, checksum, first, second


def test_four_record_census(december, eth_source):
    store, _, _, first, second = december
    raw, checksum, _ = eth_source
    store.path(f'raw/{seal(raw)}.zip').write_bytes(raw)
    store.path(f'raw/{seal(checksum)}.CHECKSUM').write_bytes(checksum)
    september = legacy_eth_rejection()
    september_legacy = dict(key=september['key'], reason=september['reason'],
        native_diagnostic=dict(source_zip_sha256=seal(raw), checksum_sha256=seal(checksum)))
    for row in (first, second, september, september_legacy):
        body = canonical(row)
        store.path(f'quarantine/{seal(body)}.json').write_bytes(body)
        assert quarantine.recognized_eth_rejection(store, row)
    census = quarantine.quarantine_census(store)
    assert census == dict(quarantine_records=4, transport_interruptions=0,
                          documented_eth_anomaly_records=4, integrity_quarantine_records=0)
    unrelated = canonical(dict(key=KEY, reason='UNRELATED'))
    store.path(f'quarantine/{seal(unrelated)}.json').write_bytes(unrelated)
    assert quarantine.quarantine_census(store)['integrity_quarantine_records'] == 1


@pytest.mark.parametrize(('field', 'value'), [
    ('source_sha256', '0'*64), ('checksum_sha256', '0'*64),
    ('key', KEY.replace('2017-12', '2017-11')), ('key', KEY.replace('/1m/', '/5m/')),
    ('schema', 'unknown'), ('reason', 'UNRELATED'),
])
def test_unknown_engine_record_refused(december, field, value):
    store, _, _, first, _ = december
    assert not quarantine.recognized_eth_rejection(store, dict(first, **{field:value}))


@pytest.mark.parametrize('field', [
    'status', 'member_sha256', 'failed_rows',
    'first_failure', 'source_open_time_gaps', 'failures',
])
def test_altered_legacy_record_refused(december, field):
    store, _, _, _, second = december
    second['native_diagnostic'][field] = 'altered'
    assert not quarantine.recognized_eth_rejection(store, second)


def test_legacy_diagnose_archive_shape_recognized(december):
    store, _, _, _, second = december
    assert {'close_failures', 'offgrid_failures'}.isdisjoint(second['native_diagnostic'])
    assert quarantine.recognized_eth_rejection(store, second)


def test_reordered_legacy_failures_refused(december):
    store, _, _, _, second = december
    failures = second['native_diagnostic']['failures']
    assert len(failures) > 1
    failures.reverse()
    assert not quarantine.recognized_eth_rejection(store, second)


def test_unknown_legacy_field_cannot_replace_required_evidence(december):
    store, _, _, _, second = december
    diagnostic = second['native_diagnostic']
    diagnostic['unknown_checksum'] = diagnostic.pop('checksum_sha256')
    assert not quarantine.recognized_eth_rejection(store, second)


@pytest.mark.parametrize('field', ['checksum_sha256', 'failures'])
def test_missing_legacy_evidence_refused(december, field):
    store, _, _, _, second = december
    del second['native_diagnostic'][field]
    assert not quarantine.recognized_eth_rejection(store, second)


@pytest.mark.parametrize('field', [
    'excluded_first', 'excluded_last', 'excluded_opens_json_sha256', 'excluded_opens_count',
    'source_open_time_gaps',
])
def test_disagreeing_attestation_refused(december, monkeypatch, field):
    store, _, _, first, _ = december
    monkeypatch.setitem(native._ETH_DECEMBER_B2, field, 'altered')
    assert not quarantine.recognized_eth_rejection(store, first)


@pytest.mark.parametrize('mode', ['zip_byte', 'missing_zip', 'missing_checksum'])
def test_retained_source_required(december, mode):
    store, raw, checksum, first, second = december
    path = store.path(f'raw/{seal(raw)}.zip')
    if mode == 'zip_byte':
        path.write_bytes(raw + b'x')
    elif mode == 'missing_zip':
        path.unlink()
    else:
        store.path(f'raw/{seal(checksum)}.CHECKSUM').unlink()
    assert not quarantine.recognized_eth_rejection(store, first)
    assert not quarantine.recognized_eth_rejection(store, second)


def test_event_replay_snapshot_and_whole_month_gap(december):
    store, raw, checksum, _, _ = december
    with store.writer():
        assert native.process(store, raw, checksum, KEY, END)['disposition'] == 'FILE_EXCLUDED'
        assert not list(store.path('bars').glob('*.sqlite'))
        report = registry.snapshot(store, synchronize=True)
        event, = registry.history(store)
        assert event['event_type'] == 'DOCUMENTED_PUBLISHER_ANOMALY'
        assert event['previous_sha256'] == registry.ZERO
        assert event['after']['documented_gap_ranges'] == [[START, END]]
        assert event['after']['missing_minutes'] == 44640
        assert report['event_watermark'] == 1
        assert report['event_head_sha256'] == event['event_sha256']
        assert registry.snapshot(store, synchronize=True) == report
        assert registry.history(store) == [event]
        checkpoint = store.path('catalog/registry/checkpoint-000000000001.json')
        assert checkpoint.read_bytes() == canonical(dict(sequence=1, event_sha256=event['event_sha256']))
        listing = store.document('catalog', dict(
            schema='aql.warehouse.source-listing.v1', authority={}, observed_ms=END,
            archives=[dict(key=KEY, start_ms=START, end_ms=END)],
        )).stem
        gap_registry.checkpoint_discovery(store, 'backfill', listing)
        gap_registry.publish(store, dict(
            listing_snapshot_sha256=listing, failures=[], gap_phase='backfill',
            pending_source_partitions=[], acquisition_plan_exhausted=True,
        ), complete=True)
        ledger = gap_registry.read(store)
        assert ledger['missing_candles'] == 44640
        assert ledger['rows'] == 0
        assert ledger['gaps'][0]['anomaly_id']
        assert not native.monthly_substitution(dict(key=KEY, start_ms=START), [KEY], store.symbol)
        daily = KEY.replace('/monthly/', '/daily/').replace('2017-12.zip', '2017-12-01.zip')
        assert native.monthly_substitution(dict(key=daily, start_ms=START), [KEY], store.symbol)
    assert registry.snapshot(store) == report


@pytest.mark.parametrize(('section', 'field', 'value', 'error'), [
    ('event', 'previous_sha256', '1' * 64, 'REGISTRY_CHAIN_OR_IDENTITY'),
    ('event', 'sequence', 2, 'REGISTRY_CHAIN_OR_IDENTITY'),
    ('checkpoint', 'event_sha256', '1' * 64, 'REGISTRY_CHECKPOINT_DIGEST'),
])
def test_registry_integrity_preserved(december, section, field, value, error):
    import json

    store, raw, checksum, _, _ = december
    with store.writer():
        native.process(store, raw, checksum, KEY, END)
        registry.snapshot(store, synchronize=True)
    target = store.path(f'catalog/registry/{section}-000000000001.json')
    doc = json.loads(target.read_bytes())
    doc[field] = value
    if section == 'event':
        doc['event_sha256'] = seal(canonical({k:v for k,v in doc.items() if k != 'event_sha256'}))
    target.write_bytes(canonical(doc))
    with pytest.raises(ValueError, match=error):
        registry.history(store)


@pytest.mark.parametrize('field', [
    'csv_sha256', 'failed_rows', 'close_failures', 'offgrid_failures',
    'first_fail', 'last_fail', 'failing_list_sha256', 'disposition',
])
def test_disagreeing_catalog_facts_refused(december, monkeypatch, field):
    store, _, _, first, _ = december
    monkeypatch.setitem(native.catalog()[KEY], field, 'altered')
    assert not quarantine.recognized_eth_rejection(store, first)


def test_non_eth_source_and_wrong_url_refused(december):
    store, raw, checksum, first, _ = december
    other = HistoricalWarehouse(store.base_root, reserve=0, test_root=True, symbol='BTCUSDT')
    assert not quarantine.recognized_eth_rejection(other, first)
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_SOURCE_URL'):
        native.inspect(raw, checksum, KEY, symbol=store.symbol, source_url='https://example.invalid',
                       observed_ms=END)
