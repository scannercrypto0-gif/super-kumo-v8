"""Synthetic validation of the two pinned legacy adoption artifacts."""


import pytest

from aql.warehouse import resume
from aql.warehouse.september_correction import ETH_KEY
from aql.warehouse.source import archive_window
from aql.warehouse.storage import canonical, seal


@pytest.fixture
def legacy_metadata(monkeypatch):
    def build(store, source, failure, other_pin):
        august = source['key']
        keys = [august, ETH_KEY, ETH_KEY.replace('monthly', 'daily').replace('2017-09.zip', '2026-11-23.zip')]
        listing = dict(schema='aql.warehouse.source-listing.v1', source_class='RETROSPECTIVE_NON_PIT',
                       observed_ms=resume.LEGACY_ETH_OBSERVED_MS,
                       authority=dict(bulk_download_ref='fixture-bulk',
                                      network_permission_ref='fixture-network',
                                      source_rights_ref='fixture-rights'), archives=[])
        for key in keys:
            start, end = archive_window(key, symbol='ETHUSDT')
            listing['archives'].append(dict(key=key, start_ms=start, end_ms=end, size=10, last_modified=None))
        report = dict(schema='aql.research.warehouse-report.v1', root=str(store.root),
                      status='RUN_BLOCKED', source_class='RETROSPECTIVE_NON_PIT', trading_authority='NONE',
                      orders_enabled=False, pit_oos='NOT_ATTESTED', full_history_verified=False,
                      acquisition_plan_exhausted=False, archive_count=1, one_minute_rows=source['rows'],
                      stored_first_open_ms=source['first_open_ms'], stored_last_open_ms=source['last_open_ms'],
                      listing_snapshot_sha256=seal(canonical(listing)),
                      this_run=[dict(status='ARCHIVE_IMPORTED', key=august,
                                     source_sha256=source['source_zip_sha256'], source_rows=source['rows'],
                                     inserted_rows=source['rows'], conflicts=0)], failures=[failure])
        for key, value in dict(AUTHORITY_PIN=seal(canonical(listing['authority'])),
                               SOURCE_PIN=source['source_zip_sha256'], RECEIPT_PIN=source['receipt_sha256'],
                               FAILURE_PIN=seal(canonical(failure)), REJECTION_PIN=other_pin,
                               ARCHIVE_COUNT=3, LATER_COUNT=1, FIRST_OPEN=source['first_open_ms'],
                               LAST_OPEN=source['last_open_ms'], ROWS=source['rows']).items():
            monkeypatch.setattr(resume, 'LEGACY_ETH_' + key, value)
        return listing, report
    return build


def retain_pair(store, monkeypatch, listing, report):
    listing_raw, report_raw = canonical(listing), canonical(report)
    listing_pin, report_pin = seal(listing_raw), seal(report_raw)
    monkeypatch.setattr(resume, 'LEGACY_ETH_LISTING_PIN', listing_pin)
    monkeypatch.setattr(resume, 'LEGACY_ETH_REPORT_PIN', report_pin)
    files = {
        f'catalog/{listing_pin}.json': listing_raw,
        f'receipts/{report_pin}.json': report_raw,
    }
    for name, raw in files.items():
        store.path(name).write_bytes(raw)
    return {name: store.path(name) for name in files}


@pytest.mark.parametrize('case', [
    'listing-byte', 'report-byte', 'schema', 'pin', 'observed', 'extra-key', 'missing-key',
    'duplicate', 'window', 'symbol', 'extra-later', 'authority', 'status', 'trading-authority',
    'orders-enabled', 'pit-oos', 'report-link', 'import', 'failure-file', 'failure-event',
    'hardlink', 'oversize',
])
def test_pinned_eth_metadata_refuses_mismatches(tmp_path, monkeypatch, legacy_metadata, case):
    from tests.test_warehouse import warehouse

    store = warehouse(tmp_path, symbol='ETHUSDT')
    for name in ('catalog', 'receipts', 'quarantine'):
        store.path(name).mkdir(parents=True)
    failure = dict(key=ETH_KEY, reason='NATIVE_TIME_OR_MARKET_FIELDS')
    failure_pin = seal(canonical(failure))
    other_pin = '1' * 64
    source = dict(source_zip_sha256='2' * 64, receipt_sha256='3' * 64,
                  key=ETH_KEY.replace('2017-09', '2017-08'), rows=1,
                  first_open_ms=1502942400000, last_open_ms=1502942400000)
    listing, report = legacy_metadata(store, source, failure, other_pin)
    events = [dict(event_type='SOURCE_REJECTED_QUARANTINED', evidence_sha256=pin,
                   after=dict(key=ETH_KEY)) for pin in (failure_pin, other_pin)]
    for pin in (failure_pin, other_pin):
        store.path(f'quarantine/{pin}.json').write_bytes(canonical(failure))

    if case in {'schema', 'observed', 'extra-key', 'missing-key', 'duplicate', 'window',
                'symbol', 'extra-later', 'authority'}:
        if case == 'schema':
            listing['schema'] = 'synthetic-other'
        elif case == 'observed':
            listing['observed_ms'] += 1
        elif case == 'extra-key':
            listing['extra'] = True
        elif case == 'missing-key':
            del listing['source_class']
        elif case == 'duplicate':
            listing['archives'][1] = dict(listing['archives'][0])
        elif case == 'window':
            listing['archives'][0]['end_ms'] += 1
        elif case == 'symbol':
            listing['archives'][0]['key'] = listing['archives'][0]['key'].replace('ETHUSDT', 'BTCUSDT')
        elif case == 'extra-later':
            item = dict(listing['archives'][-1])
            item['key'] = item['key'].replace('2026-11-23', '2026-11-24')
            item['start_ms'], item['end_ms'] = archive_window(item['key'], symbol='ETHUSDT')
            listing['archives'][0] = item
        else:
            listing['authority']['source_rights_ref'] = 'altered'
        report['listing_snapshot_sha256'] = seal(canonical(listing))
    if case in {'status', 'trading-authority', 'orders-enabled', 'pit-oos', 'report-link'}:
        field, value = {
            'status': ('status', 'BOUNDED_RUN_FINISHED'), 'trading-authority': ('trading_authority', 'OTHER'),
            'orders-enabled': ('orders_enabled', True), 'pit-oos': ('pit_oos', 'ATTESTED'),
            'report-link': ('listing_snapshot_sha256', 'f' * 64),
        }[case]
        report[field] = value
    if case == 'import':
        report['this_run'][0]['source_rows'] += 1
    owned = retain_pair(store, monkeypatch, listing, report)
    listing_path, report_path = owned.values()
    for pin in (failure_pin, other_pin):
        path = store.path(f'quarantine/{pin}.json')
        owned[path.relative_to(store.root).as_posix()] = path
    if case in {'listing-byte', 'report-byte'}:
        path = listing_path if case == 'listing-byte' else report_path
        path.write_bytes(path.read_bytes() + b' ')
    elif case == 'pin':
        renamed = listing_path.with_name('a' * 64 + '.json')
        listing_path.rename(renamed)
        del owned[listing_path.relative_to(store.root).as_posix()]
        owned[renamed.relative_to(store.root).as_posix()] = renamed
    elif case == 'failure-file':
        del owned[f'quarantine/{failure_pin}.json']
    elif case == 'failure-event':
        events[0]['after']['key'] = source['key']
    elif case == 'hardlink':
        import os

        os.link(listing_path, tmp_path / 'extra-link')
    elif case == 'oversize':
        listing_path.write_bytes(b' ' * (8 * 1024 * 1024 + 1))
    before = {path: seal(path.read_bytes()) for path in owned.values()}
    with pytest.raises(ValueError, match='^BACKFILL_TRIAL_PROGRESS_REQUIRED$'):
        resume._pinned_legacy_eth_documents(store, owned, {source['source_zip_sha256']: source}, events)
    assert {path: seal(path.read_bytes()) for path in owned.values()} == before


def test_legacy_listing_is_ineligible_for_acquisition(tmp_path, monkeypatch, legacy_metadata):
    from aql.warehouse.gap_registry import acquisition, checkpoint_discovery
    from tests.test_warehouse import warehouse

    store = warehouse(tmp_path, symbol='ETHUSDT')
    source = dict(source_zip_sha256='2' * 64, receipt_sha256='3' * 64,
                  key=ETH_KEY.replace('2017-09', '2017-08'), rows=1,
                  first_open_ms=1502942400000, last_open_ms=1502942400000)
    listing, historical = legacy_metadata(store, source, dict(key=ETH_KEY), '1' * 64)
    with store.writer():
        retain_pair(store, monkeypatch, listing, historical)
        pin = resume.LEGACY_ETH_LISTING_PIN
        checkpoint_discovery(store, 'trial', pin)
        evidence = store.document('receipts', dict(schema='aql.warehouse.gap-acquisition.v1',
                                  symbol='ETHUSDT', phase='trial', listing_sha256=pin))
    with pytest.raises(ValueError, match='^GAP_REGISTRY_LISTING_IDENTITY$'):
        acquisition(store, evidence.stem, [])
