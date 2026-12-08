"""Synthetic ETH native anomaly recovery through the real registry snapshot."""

from pathlib import Path

import pytest

from aql.warehouse import gap_registry, native_anomaly as native, registry
from aql.warehouse.commit import INTENT, read_state, shard_digest
from aql.warehouse.storage import canonical, seal
from tests.test_eth_december_documented_anomaly import END as DECEMBER_END, december
from tests.test_warehouse import fixture
from tests.test_warehouse_native_anomaly import archive

DECEMBER = native.ETH_DECEMBER_KEY
SEPTEMBER = DECEMBER.replace('2017-12', '2017-09')
DAY_KEY = SEPTEMBER.replace('/monthly/', '/daily/').replace('2017-09.zip', '2017-09-01.zip')
START, END = native.archive_window(SEPTEMBER, symbol='ETHUSDT')
_, DAY_END = native.archive_window(DAY_KEY, symbol='ETHUSDT')


@pytest.fixture
def eth_archives(december, monkeypatch):
    store, dec_raw, dec_checksum, _, _ = december
    raw, checksum = archive([
        (START + minute * 60_000, START + (minute + 1) * 60_000 - 1 - (minute == 0), 2)
        for minute in range(100)
    ], key=SEPTEMBER)
    pins = native.catalog()
    _, _, facts = native.inspect(raw, checksum, SEPTEMBER, symbol=store.symbol,
                                 source_url=native.HOST + SEPTEMBER, observed_ms=END)
    pins[SEPTEMBER] = {field: facts[field] for field in pins[DECEMBER]}
    pins[SEPTEMBER]['disposition'] = 'ROW_EXCLUDED'
    monkeypatch.setattr(native, 'catalog', lambda: pins)
    with store.writer():
        assert native.process(store, dec_raw, dec_checksum, DECEMBER, DECEMBER_END)[
            'disposition'] == 'FILE_EXCLUDED'
    return store, raw, checksum


def test_eth_completed_december_allows_second_native_anomaly_ingestion(eth_archives):
    store, raw, checksum = eth_archives
    with store.writer():
        assert native.process(store, raw, checksum, SEPTEMBER, END)['disposition'] == 'ROW_EXCLUDED'
    assert not store.path(INTENT).exists()
    assert native.read_stage(store, SEPTEMBER, 'ingestion_complete') is not None
    assert registry.snapshot(store)['physical_rows'] == 99
    assert sum(event['event_type'] == 'DOCUMENTED_PUBLISHER_ANOMALY'
               for event in registry.history(store)) == 1


@pytest.fixture
def inflight(eth_archives, monkeypatch):
    store, raw, checksum = eth_archives
    daily_raw, daily_checksum = fixture(start=START, key=DAY_KEY, count=100, missing=(0,))
    with store.writer():
        store.import_archive(daily_raw, daily_checksum, DAY_KEY, observed_ms=DAY_END)
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority={}, observed_ms=DAY_END,
            archives=[dict(key=DAY_KEY, start_ms=START, end_ms=DAY_END)]))
        gap_registry.checkpoint_discovery(store, 'trial', listing.stem)
        trial_pin = gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem,
            gap_phase='trial', pending_source_partitions=[], acquisition_plan_exhausted=True,
            failures=[]))
    intent = store.path(INTENT)
    unlink = Path.unlink

    def interrupt(path, *args, **kwargs):
        if path == intent:
            raise OSError('Interrupted before intent cleanup')
        return unlink(path, *args, **kwargs)

    with store.writer(), monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', interrupt)
        with pytest.raises(OSError, match='Interrupted before intent cleanup'):
            native.process(store, raw, checksum, SEPTEMBER, END)

    state = read_state(intent, 'ARCHIVE_COMMIT_INVALID')
    assert state['receipt']['key'] == SEPTEMBER and state['shards'] == {}
    assert store.path(f'catalog/{seal(raw)}.json').read_bytes() == canonical(state['receipt'])
    assert store.path(f"receipts/{seal(canonical(state['result']))}.json").is_file()
    assert native.read_stage(store, SEPTEMBER, 'disposition_committed') is not None
    assert native.read_stage(store, SEPTEMBER, 'ingestion_complete') is None
    return store, trial_pin


def test_native_records_default_rejects_inflight_anomaly(inflight):
    store, _ = inflight
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_INCOMPLETE'):
        native.records(store)


def test_native_records_selected_key_verifies_completed_record(inflight):
    store, _ = inflight
    record, = native.records(store, keys=(DECEMBER,))
    assert record['key'] == DECEMBER and record['disposition'] == 'FILE_EXCLUDED'


def test_native_records_rejects_unknown_key(eth_archives):
    store, _, _ = eth_archives
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_UNKNOWN_KEY'):
        native.records(store, keys=(DECEMBER, SEPTEMBER))


def test_native_records_selected_key_rejects_corrupt_evidence(inflight):
    store, _ = inflight
    record, = native.records(store, keys=(DECEMBER,))
    manifest = store.path(f"catalog/{record['anomaly_id']}.native-anomaly.json")
    manifest.write_bytes(manifest.read_bytes() + b'\n')
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_REGISTRATION_MISMATCH'):
        native.records(store, keys=(DECEMBER,))


def shards(store):
    return {path.name: shard_digest(path) for path in store.path('bars').glob('*.sqlite')}


def recover(store):
    with store.writer():
        assert not store.path(INTENT).exists()
        raw, checksum, observed = native.retained(store, SEPTEMBER)
        native.process(store, raw, checksum, SEPTEMBER, observed)


def test_eth_native_anomaly_interrupted_commit_recovers(inflight):
    store, _ = inflight
    before = shards(store)
    assert before
    with store.writer():
        assert not store.path(INTENT).exists()
        assert shards(store) == before
        assert native.read_stage(store, SEPTEMBER, 'ingestion_complete') is None
    recover(store)
    assert shards(store) == before
    assert native.read_stage(store, SEPTEMBER, 'ingestion_complete') is not None
    assert {record['key'] for record in native.records(store)} == {DECEMBER, SEPTEMBER}
    assert registry.snapshot(store)['physical_rows'] == 99


def test_eth_native_anomaly_recovery_is_idempotent(inflight):
    store, _ = inflight
    recover(store)
    before = shards(store)
    events = registry.history(store)
    snapshot = registry.snapshot(store)
    receipts = {path.name: seal(path.read_bytes()) for path in store.path('receipts').glob('*.json')}
    recover(store)
    assert shards(store) == before
    assert registry.history(store) == events
    assert registry.snapshot(store) == snapshot
    assert {path.name: seal(path.read_bytes()) for path in store.path('receipts').glob('*.json')} == receipts


def test_eth_recovered_native_anomaly_allows_historical_trial(inflight):
    store, pin = inflight
    sealed = gap_registry.read_artifact(store, pin)
    recover(store)
    assert gap_registry.historical_trial(store, pin) == dict(sealed, gap_registry_sha256=pin)
