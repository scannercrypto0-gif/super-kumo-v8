import pytest

from aql.warehouse import gap_registry, gap_research
from tests.test_warehouse import DAY, KEY, START, fixture, warehouse

KEY = KEY.replace('BTCUSDT', 'ETHUSDT')


@pytest.fixture
def gapped(tmp_path):
    store = warehouse(tmp_path, symbol='ETHUSDT')
    raw, manifest = fixture(key=KEY, count=13, missing=(6,))
    with store.writer():
        store.import_archive(raw, manifest, KEY, observed_ms=START + DAY)
        pin = gap_registry.publish(store, store.report(), complete=False)
    return store, pin, raw


def test_mandatory_registry_overlap_and_no_fill(gapped):
    store, pin, raw = gapped
    minute = gap_registry.MINUTE
    ledger = gap_registry.read(store)
    assert ledger['gap_registry_sha256'] == pin
    assert ledger['section_keys'] == ['top_alts']
    assert ledger['rows'] == 12
    assert ledger['warning'] == 'WARNING_GAP_RATIO'
    gap = ledger['gaps'][0]
    assert (gap['start_ms'], gap['end_ms'], gap['missing_candles']) == (
        START + 6*minute, START + 7*minute, 1)
    assert gap['sources'] == [KEY]
    assert gap['repair_status'] is gap['fill_source'] is None
    assert ledger['source_archives'][0]['publisher_zip_sha256'] == gap_registry.seal(raw)
    assert 'WARNING_GAP_RATIO' in store.path(f'receipts/{pin}.gap-registry.txt').read_text()
    with pytest.raises(ValueError, match='SOURCE_GAP_REGISTERED.*WARNING_GAP_RATIO'):
        store.query('1m', START, START+13*minute, cutoff_ms=START+DAY)
    sections = gap_research.research_sections(store, START, START+13*minute, cutoff_ms=START+DAY)
    observed = [row['open_ms'] for group in sections['sections'] for row in group['bars']]
    assert observed == [START+i*minute for i in range(13) if i != 6]
    assert sections['coverage']['warning'] == 'WARNING_GAP_RATIO'
    assert gap_registry.window(ledger, START, START+6*minute)['warning'] is None
    store.path(gap_registry.POINTER).unlink()
    with pytest.raises(ValueError, match='GAP_REGISTRY_REQUIRED'):
        gap_research.research_sections(store, START, START+minute, cutoff_ms=START+DAY)


def test_ema_restarts_warmup_and_never_fills_across_gap(gapped):
    store, _, _ = gapped
    minute = gap_registry.MINUTE
    result = gap_research.ema_sections(store, START, START+13*minute, cutoff_ms=START+DAY,
                                      fast=2, slow=3)
    first, second = result['sections']
    for section in first, second:
        assert section['warmup_candles'] == 3
        assert section['decisions'][0]['decision_cutoff_ms'] == section['start_ms'] + 4*minute
        assert all(d['decision_cutoff_ms'] < section['end_ms'] for d in section['decisions'])
    assert second['start_ms'] - first['end_ms'] == minute


@pytest.mark.parametrize('target', ['registry', 'raw'])
def test_reader_rejects_digest_mismatch(gapped, target):
    store, pin, raw = gapped
    path = (store.path(f'catalog/{pin}.gap-registry.json') if target == 'registry'
            else store.path(f'raw/{gap_registry.seal(raw)}.zip'))
    path.write_bytes(path.read_bytes() + b'fixture corrupted')
    with pytest.raises(ValueError, match='GAP_REGISTRY_(RAW_)?HASH_MISMATCH'):
        gap_registry.read(store)


def test_zero_row_acquisition_still_records_listing_and_status(tmp_path):
    store = warehouse(tmp_path, symbol='ETHUSDT')
    with store.writer():
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
                                 authority={}, observed_ms=START+DAY,
                                 archives=[dict(key=KEY, start_ms=START, end_ms=START+DAY)]))
        gap_registry.checkpoint_discovery(store, 'trial', listing.stem)
        gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem, gap_phase='trial',
                                        pending_source_partitions=[KEY], acquisition_plan_exhausted=False,
                                        failures=[]))
    ledger = gap_registry.read(store)
    assert ledger['status'] == 'NO_VERIFIED_ROWS'
    assert ledger['warning'] is None
    assert ledger['gaps'][0]['missing_candles'] == 0
    assert ledger['gaps'][0]['pending_candles'] == 1440


@pytest.mark.parametrize('field', ['status', 'gaps', 'sections', 'rows', 'acquisition'])
def test_resealed_false_ledger_is_rejected(gapped, field):
    import json

    from aql.warehouse.commit import atomic_state
    from aql.warehouse.storage import canonical, seal

    store, pin, _ = gapped
    body = json.loads(store.path(f'catalog/{pin}.gap-registry.json').read_bytes())
    body[field] = {'status': 'ACQUIRED_NO_GAPS', 'gaps': [], 'sections': [],
                   'rows': 1440, 'acquisition': {'exhausted': True}}[field]
    raw = canonical(body)
    forged = seal(raw)
    with store.writer():
        store.write_once(f'catalog/{forged}.gap-registry.json', raw)
        atomic_state(store, gap_registry.POINTER, dict(schema=gap_registry.SCHEMA, sha256=forged))
    with pytest.raises(ValueError, match='GAP_REGISTRY_FACTS_MISMATCH'):
        gap_registry.read(store)


def test_request_and_alt_shard_census_precede_any_payload_access(gapped, monkeypatch):
    from pathlib import Path

    store, _, _ = gapped
    limit = gap_registry.HOLDOUT_START_MS
    original = Path.open

    def forbid_payload(path, *args, **kwargs):
        assert path.suffix not in {'.zip', '.sqlite'}, f'opened {path.name}'
        return original(path, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(Path, 'open', forbid_payload)
        with pytest.raises(ValueError, match='HOLDOUT'):
            gap_research.research_sections(store, limit, limit+60_000, cutoff_ms=limit+60_000)
    later = store.path('bars/2026-11-23.sqlite')
    later.write_bytes(b'fixture must remain unopened')
    monkeypatch.setattr(Path, 'open', forbid_payload)
    with pytest.raises(ValueError, match='SHARD_HOLDOUT'):
        gap_registry.read(store)
    with pytest.raises(ValueError, match='SHARD_HOLDOUT'):
        store.query('1m', START, START+60_000, cutoff_ms=START+DAY)


def test_btc_census_enumerates_real_gaps_and_excludes_later_bytes(tmp_path, monkeypatch):
    from pathlib import Path

    from tests.test_warehouse import KEY as btc_key
    from tools.btc_pipeline_proof import inventory

    store = warehouse(tmp_path)
    omitted = tuple(range(1, 71, 2))
    raw, manifest = fixture(key=btc_key, count=72, missing=omitted)
    with store.writer():
        store.import_archive(raw, manifest, btc_key, observed_ms=START+DAY)
    later = store.path('bars/2026-11-23.sqlite')
    later.write_bytes(b'fixture must remain unopened')
    original = Path.open

    def forbid_later(path, *args, **kwargs):
        assert path != later
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', forbid_later)
    before = inventory(store)
    ledger = gap_registry.read(store)
    assert 'without an independently pinned persistent ledger' in ledger['verification_scope']
    assert ledger['rows'] == 37
    assert len(ledger['gaps']) == 35
    assert [gap['start_ms'] for gap in ledger['gaps']] == [START+minute*60_000 for minute in omitted]
    assert inventory(store) == before
    assert not store.path(gap_registry.POINTER).exists()


def test_partial_listing_separates_pending_and_verified_gaps_and_refuses_false_exhaustion(gapped):
    store, _, _ = gapped
    second = KEY.replace('2024-01-01', '2024-01-02')
    with store.writer():
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority={}, observed_ms=START+2*DAY,
            archives=[dict(key=KEY, start_ms=START, end_ms=START+DAY),
                      dict(key=second, start_ms=START+DAY, end_ms=START+2*DAY)]))
        gap_registry.checkpoint_discovery(store, 'trial', listing.stem)
        report = dict(listing_snapshot_sha256=listing.stem, gap_phase='trial',
                      pending_source_partitions=[second], acquisition_plan_exhausted=False, failures=[])
        gap_registry.publish(store, report)
        forged = dict(report, acquisition_plan_exhausted=True, pending_source_partitions=[])
        with pytest.raises(ValueError, match='EXHAUSTION_MISMATCH'):
            gap_registry.publish(store, forged, complete=True)
    ledger = gap_registry.read(store)
    assert ledger['status'] == 'PARTIAL' and ledger['end_ms'] == START+2*DAY
    assert ledger['pending_candles'] == 1440
    assert ledger['missing_candles'] == 1440-12
    assert ledger['acquisition']['pending_source_partitions'] == [second]
    assert ledger['gaps'][-1]['status'] == 'ACQUISITION_PENDING'
    assert ledger['gaps'][-1]['missing_candles'] == 0


def test_discovery_failure_with_prior_listing_preserves_scope(gapped):
    store, _, _ = gapped
    with store.writer():
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority={}, observed_ms=START+DAY,
            archives=[dict(key=KEY, start_ms=START, end_ms=START+DAY)]))
        gap_registry.checkpoint_discovery(store, 'backfill', listing.stem)
        gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem, gap_phase='backfill',
                                         pending_source_partitions=[], acquisition_plan_exhausted=True,
                                         failures=[]), complete=True)
        gap_registry.record_discovery_failure(store, 'backfill', ValueError('fixture'))
    ledger = gap_registry.read(store)
    assert ledger['status'] == 'PARTIAL'
    assert ledger['acquisition']['listing_sha256'] == listing.stem
    assert ledger['acquisition']['discovery_failure_sha256'] is not None


def test_resealed_listing_witness_cannot_claim_unacquired_partition(gapped):
    import json

    from aql.warehouse.commit import atomic_state
    from aql.warehouse.storage import canonical, seal

    store, _, _ = gapped
    second = KEY.replace('2024-01-01', '2024-01-02')
    with store.writer():
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority={}, observed_ms=START+2*DAY,
            archives=[dict(key=KEY, start_ms=START, end_ms=START+DAY),
                      dict(key=second, start_ms=START+DAY, end_ms=START+2*DAY)]))
        gap_registry.checkpoint_discovery(store, 'backfill', listing.stem)
        pin = gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem,
            gap_phase='backfill', pending_source_partitions=[second],
            acquisition_plan_exhausted=False, failures=[]))
        ledger = json.loads(store.path(f'catalog/{pin}.gap-registry.json').read_bytes())
        witness = gap_registry.sealed_object(store, 'receipts', ledger['acquisition']['evidence_sha256'])
        forged_witness = store.document('receipts', dict(witness, acquisition_plan_exhausted=True,
                                                        pending_source_partitions=[])).stem
        ledger['acquisition']['evidence_sha256'] = forged_witness
        ledger['acquisition']['exhausted'] = True
        ledger['status'] = 'ACQUIRED_NO_GAPS'
        raw = canonical(ledger)
        forged_ledger = seal(raw)
        store.write_once(f'catalog/{forged_ledger}.gap-registry.json', raw)
        atomic_state(store, gap_registry.POINTER, dict(schema=gap_registry.SCHEMA, sha256=forged_ledger,
                                                     acquisition_sha256=forged_witness))
    with pytest.raises(ValueError, match='EXHAUSTION_MISMATCH'):
        gap_registry.read(store)


def test_missing_committed_row_with_fully_resealed_ledger_refuses(gapped):
    from contextlib import closing
    import sqlite3

    store, _, _ = gapped
    shard = store.path('bars/2024-01-01.sqlite')
    with store.writer():
        with closing(sqlite3.connect(shard)) as connection:
            connection.execute('DELETE FROM finalized_bars WHERE open_ms = ?', (START+60_000,))
            connection.commit()
        pin = gap_registry.publish(store, {})
    changed = gap_registry.read_artifact(store, pin)
    assert changed['rows'] == 11
    assert changed['gaps'][0]['start_ms'] == START+60_000
    with pytest.raises(ValueError, match='REGISTRY_UNCOMMITTED_OR_MISSING_ROWS'):
        gap_registry.read(store)


def test_shortened_resealed_listing_cannot_replace_discovery_checkpoint(gapped):
    from aql.warehouse.commit import atomic_state
    from aql.warehouse.gap_census import coverage, scope

    store, _, _ = gapped
    second = KEY.replace('2024-01-01', '2024-01-02')
    first_entry = dict(key=KEY, start_ms=START, end_ms=START+DAY)
    listing = dict(schema='aql.warehouse.source-listing.v1', authority={}, observed_ms=START+2*DAY,
                   archives=[first_entry, dict(key=second, start_ms=START+DAY, end_ms=START+2*DAY)])
    with store.writer():
        original = store.document('catalog', listing).stem
        gap_registry.checkpoint_discovery(store, 'backfill', original)
        gap_registry.publish(store, dict(listing_snapshot_sha256=original, gap_phase='backfill',
            pending_source_partitions=[second], acquisition_plan_exhausted=False, failures=[]))
        assert gap_registry.read(store)['acquisition']['pending_source_partitions'] == [second]

        shortened = store.document('catalog', dict(listing, archives=[first_entry])).stem
        shards, index = scope(store)
        records, source_pin = gap_registry.sources(store, index, verify=False)
        witness = gap_registry.acquire_evidence(store, dict(listing_snapshot_sha256=shortened,
            gap_phase='backfill', pending_source_partitions=[], acquisition_plan_exhausted=True,
            failures=[]), records)
        # Build internally consistent forged artifacts, then restore the real
        # pre-acquisition checkpoint that the attacker did not control.
        gap_registry.checkpoint_discovery(store, 'backfill', shortened)
        proof = gap_registry.acquisition(store, witness, records)
        forged = gap_registry.build(store, coverage(store, shards), records, source_pin, proof, [])
        assert forged['status'] == 'ACQUIRED_WITH_GAPS'
        raw = gap_registry.canonical(forged)
        pin = gap_registry.seal(raw)
        store.write_once(f'catalog/{pin}.gap-registry.json', raw)
        atomic_state(store, gap_registry.POINTER,
                     dict(schema=gap_registry.SCHEMA, sha256=pin, acquisition_sha256=witness))
        gap_registry.checkpoint_discovery(store, 'backfill', original)
    with pytest.raises(ValueError, match='DISCOVERY_LISTING_MISMATCH'):
        gap_registry.read(store)
