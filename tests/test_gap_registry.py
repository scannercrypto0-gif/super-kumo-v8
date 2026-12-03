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
    report = dict(stored_first_open_ms=None, stored_last_open_ms=None, one_minute_rows=0,
                  source_listing_first_ms=START, source_listing_last_complete_end_ms=START+DAY)
    with store.writer():
        gap_registry.publish(store, report, complete=False)
    ledger = gap_registry.read(store)
    assert ledger['status'] == 'NO_VERIFIED_ROWS'
    assert ledger['warning'] == 'WARNING_GAP_RATIO'
    assert ledger['gaps'][0]['missing_candles'] == 1440
    assert ledger['gaps'][0]['sources'] == ['NO_COMMITTED_SOURCE']
