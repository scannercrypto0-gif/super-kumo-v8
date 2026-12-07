"""Generated source ZIPs only; no publisher requests."""

import json

import pytest

from tests.test_warehouse import DAY, KEY, START, fixture, warehouse
from tools import warehouse_nine as nine


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'DataWarehouse'
    btc = warehouse(root)
    with btc.writer():
        raw, checksum = fixture(count=1440)
        btc.import_archive(raw, checksum, KEY, observed_ms=START + DAY)
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_text(json.dumps(nine.AUTHORITY))
    return root, btc


def owned(btc):
    return {p.relative_to(btc.root): p.read_bytes() for p in btc._owned_paths() if p.is_file()}


def test_eth_trial_then_failure_on_third_symbol_stops_and_resumes(tmp_path, setup):
    root, btc = setup
    before = owned(btc)
    lock = btc.path('catalog/writer.lock')
    lock_before = (lock.stat().st_ino, lock.stat().st_mtime_ns)
    opened = []
    downloaded = []
    fail = {'XRPUSDT'}

    class Archive:
        authority = nine.AUTHORITY
        listing_evidence = dict(listing_source=nine.LIST_HOST,
                                listing_authority_sha256=nine.seal(nine.canonical(nine.LISTING_AUTHORITY)))

        def __init__(self, symbol):
            self.symbol = symbol
            self.archive = KEY.replace('BTCUSDT', symbol)
            self.raw, self.checksum = fixture(key=self.archive, missing=(7,))

        def discover(self, **_):
            return [dict(key=self.archive, size=len(self.raw), start_ms=START, end_ms=START + DAY)]

        def acquire(self, store, archive, expected_size):
            downloaded.append(self.symbol)
            if self.symbol in fail:
                fail.remove(self.symbol)
                raise ConnectionResetError('synthetic interruption')
            return store.write_once(f'raw/{nine.canonical(self.symbol).hex()}.zip', self.raw), self.checksum

    def source_factory(*, symbol, authority):
        opened.append(symbol)
        assert authority == nine.AUTHORITY
        return Archive(symbol)

    kwargs = dict(factory=warehouse, source_factory=source_factory,
                  free_space=lambda _: 2*nine.RESERVE_BYTES, now_ms=START + DAY)
    trial = nine.execute(tmp_path, mode='trial', **kwargs)
    assert trial['status'] == 'PASS' and opened == ['ETHUSDT']
    listing_pin = Archive.listing_evidence['listing_authority_sha256']
    trial_marker = json.loads((tmp_path / 'reports' / 'warehouse-nine-eth-gap-trial.json').read_bytes())
    assert trial_marker['listing_authority_sha256'] == listing_pin
    trial_proof = nine.gap_registry.read(warehouse(root, symbol='ETHUSDT'))['acquisition']
    assert trial_proof['listing_authority_sha256'] == listing_pin
    assert trial_proof['authority_sha256'] == nine.seal(nine.canonical(nine.AUTHORITY))
    assert [p.name for p in (root / 'by-symbol').iterdir()] == ['ETHUSDT']
    with pytest.raises(ValueError, match='ETH_FULL_HISTORY_REQUIRED'):
        nine.execute(tmp_path, mode='continue', **kwargs)
    assert nine.execute(tmp_path, mode='backfill', symbols=('ETHUSDT',), **kwargs)['status'] == 'PASS'
    stopped = nine.execute(tmp_path, mode='continue',
                           symbols=('BNBUSDT', 'XRPUSDT', 'SOLUSDT'), **kwargs)
    assert stopped['status'] == 'STOP'
    assert opened == ['ETHUSDT', 'ETHUSDT', 'BNBUSDT', 'XRPUSDT']
    # The retained transport failure is reported, and the identical run resumes.
    retry = nine.execute(tmp_path, mode='continue',
                         symbols=('BNBUSDT', 'XRPUSDT', 'SOLUSDT'), **kwargs)
    assert retry['status'] == 'PASS'
    assert all(item['gap_status'] == 'ACQUIRED_WITH_GAPS' and item['missing_candles'] == 1
               and item['full_history_verified'] is False for item in retry['symbol_reports'])
    assert downloaded.count('BNBUSDT') == 1
    assert downloaded.count('XRPUSDT') == 2
    assert downloaded[-1] == 'SOLUSDT'
    assert retry['symbol_reports'][1]['transport_interruptions'] == 1
    assert owned(btc) == before
    assert (lock.stat().st_ino, lock.stat().st_mtime_ns) == lock_before
    marker = tmp_path / 'reports' / 'warehouse-nine-eth-gap-trial.json'
    body = json.loads(marker.read_bytes())
    original_marker = marker.read_bytes()
    altered = dict(body, gap_registry_sha256=retry['symbol_reports'][0]['gap_registry_sha256'])
    marker.write_bytes(nine.canonical(altered))
    with pytest.raises((ValueError, FileNotFoundError)):
        nine.execute(tmp_path, mode='continue', **kwargs)
    marker.write_bytes(original_marker)
    body['authority_sha256'] = '0' * 64
    marker.write_bytes(nine.canonical(body))
    with pytest.raises(ValueError, match='ETH_TRIAL_REQUIRED'):
        nine.execute(tmp_path, mode='continue', **kwargs)
    from contextlib import closing
    import sqlite3

    eth = warehouse(root, symbol='ETHUSDT')
    full_marker = tmp_path / 'reports' / 'warehouse-nine-eth-gap-acquisition.json'
    evidence = json.loads(full_marker.read_bytes())
    with eth.writer():
        with closing(sqlite3.connect(eth.path('bars/2024-01-01.sqlite'))) as connection:
            connection.execute('DELETE FROM finalized_bars WHERE open_ms = ?', (START + 60_000,))
            connection.commit()
        forged = nine.gap_registry.publish(eth, dict(
            listing_snapshot_sha256=evidence['listing_snapshot_sha256'], gap_phase='backfill',
            pending_source_partitions=[], acquisition_plan_exhausted=True, failures=[]), complete=True)
    full_marker.write_bytes(nine.canonical(dict(evidence, gap_registry_sha256=forged)))
    with pytest.raises(ValueError, match='REGISTRY_UNCOMMITTED_OR_MISSING_ROWS'):
        nine.require_eth(full_marker, eth, nine.AUTHORITY, full=True)


def test_missing_trial_and_low_capacity_fail_before_source(tmp_path, setup):
    def refuse(**kwargs):
        pytest.fail('source opened')

    with pytest.raises(ValueError, match='ETH_TRIAL_REQUIRED'):
        nine.execute(tmp_path, mode='continue', factory=warehouse, source_factory=refuse,
                     free_space=lambda _: 2*nine.RESERVE_BYTES)
    with pytest.raises(ValueError, match='WAREHOUSE_FREE_RESERVE'):
        nine.execute(tmp_path, mode='trial', factory=warehouse, source_factory=refuse,
                     free_space=lambda _: 0)


def authorize_listing_fixture(atlas, authority=None):
    private = atlas / 'private'
    private.mkdir(exist_ok=True)
    (private / nine.LISTING_FILE).write_bytes(nine.canonical(
        nine.LISTING_AUTHORITY if authority is None else authority))


@pytest.mark.parametrize('wrong', [False, True])
def test_listing_requires_separate_authority_before_network(tmp_path, wrong):
    if wrong:
        authorize_listing_fixture(tmp_path, {'listing_permission_ref': 'fixture-altered'})
    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT',
                              opener=lambda *_args, **_kwargs: pytest.fail('S3 requested'))
    with pytest.raises(ValueError, match='NINE_LISTING_AUTHORITY_REQUIRED'):
        source.discover(now_ms=START+DAY)


def test_scoped_listing_and_archive_requests(tmp_path):
    from urllib.parse import parse_qs, urlencode, urlsplit
    from tests.test_warehouse import Response

    authorize_listing_fixture(tmp_path)
    key = KEY.replace('BTCUSDT', 'ETHUSDT')
    calls = []

    def opener(request, timeout):
        calls.append(request)
        if request.full_url.startswith(nine.LIST_HOST + '?'):
            query = parse_qs(urlsplit(request.full_url).query)
            entries = (f'<Contents><Key>{key}</Key><Size>23</Size></Contents>'
                       if '/daily/' in query['prefix'][0] else '')
            return Response(f'<ListBucketResult><IsTruncated>false</IsTruncated>{entries}</ListBucketResult>'.encode(),
                            headers={'Content-Type': 'application/xml'})
        return Response(b'archive fixture')

    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT', opener=opener)
    assert [item['key'] for item in source.discover(now_ms=START+DAY)] == [key]
    source.open(nine.HOST + key)
    source.open(nine.HOST + key + '.CHECKSUM')
    assert all(request.get_method() == 'GET' for request in calls)
    assert [r.full_url for r in calls[-2:]] == [nine.HOST + key, nine.HOST + key + '.CHECKSUM']
    assert all(r.full_url.startswith(nine.LIST_HOST + '?') for r in calls[:2])
    with pytest.raises(ValueError, match='NINE_LISTING_QUERY_SCOPE'):
        source.open(nine.LIST_HOST + '?' + urlencode({'list-type': '2', 'max-keys': '1000',
                    'prefix': 'data/spot/daily/klines/BTCUSDT/1m/'}))
    for url in (nine.LIST_HOST + '/' + key, nine.LIST_HOST + '/' + key + '.CHECKSUM',
                'https://example.invalid/'):
        with pytest.raises(ValueError, match='SOURCE_HOST_DENIED'):
            source.open(url)
    assert len(calls) == 4


@pytest.mark.parametrize(('body', 'error'), [
    (b'<!DOCTYPE html><html></html>', 'LIST_XML_UNSAFE'),
    (b'<html><IsTruncated>false</IsTruncated></html>', 'LIST_XML_UNSAFE'),
    (b'<ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>a&amp;b=+</NextContinuationToken></ListBucketResult>',
     'LIST_PAGINATION_INVALID'),
])
def test_scoped_listing_rejects_unsafe_xml_and_repeated_tokens(tmp_path, body, error):
    from tests.test_warehouse import Response

    authorize_listing_fixture(tmp_path)
    urls = []
    def opener(request, timeout):
        urls.append(request.full_url)
        return Response(body, headers={'Content-Type': 'application/xml'})

    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT', opener=opener)
    with pytest.raises(ValueError, match=error):
        source.discover(now_ms=START+DAY)
    if error == 'LIST_PAGINATION_INVALID':
        assert len(urls) == 2 and 'continuation-token=a%26b%3D%2B' in urls[1]


@pytest.mark.parametrize('headers', [
    {'Content-Length': '0'},
    {'Content-Type': ''},
    {'Content-Type': 'text/html'},
], ids=['missing', 'empty', 'html'])
def test_listing_requires_xml_content_type(tmp_path, headers):
    from tests.test_warehouse import Response

    authorize_listing_fixture(tmp_path)
    # A valid XML body must still be rejected when its declared MIME type is unsafe.
    response = Response(b'<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>',
                        headers=headers)
    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT',
                              opener=lambda *_args, **_kwargs: response)
    with pytest.raises(ValueError, match='^LIST_XML_UNSAFE$'):
        source.discover(now_ms=START+DAY)
    assert response.closed


def test_scoped_listing_keeps_rows_from_both_pages(tmp_path):
    from urllib.parse import parse_qs, urlsplit
    from tests.test_warehouse import Response

    authorize_listing_fixture(tmp_path)
    first = KEY.replace('BTCUSDT', 'ETHUSDT')
    second = first.replace('2024-01-01.zip', '2024-01-02.zip')
    queries = []

    def opener(request, timeout):
        query = parse_qs(urlsplit(request.full_url).query)
        queries.append(query)
        if '/monthly/' in query['prefix'][0]:
            body = '<IsTruncated>false</IsTruncated>'
        elif 'continuation-token' not in query:
            body = ('<IsTruncated>true</IsTruncated><NextContinuationToken>a&amp;b=+</NextContinuationToken>'
                    f'<Contents><Key>{first}</Key><Size>23</Size></Contents>')
        else:
            assert query['continuation-token'] == ['a&b=+']
            body = (f'<IsTruncated>false</IsTruncated>'
                    f'<Contents><Key>{second}</Key><Size>24</Size></Contents>')
        return Response(f'<ListBucketResult>{body}</ListBucketResult>'.encode(),
                        headers={'Content-Type': 'Application/XML; charset=UTF-8'})

    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT', opener=opener)
    assert [(row['key'], row['size']) for row in source.discover(now_ms=START+2*DAY)] == [
        (first, 23), (second, 24),
    ]
    assert len(queries) == 3


def test_scoped_listing_default_opener_blocks_redirect(tmp_path, monkeypatch):
    from urllib.request import HTTPSHandler, build_opener
    import socket

    authorize_listing_fixture(tmp_path)
    class RedirectFixture(HTTPSHandler):
        def https_open(self, request):
            return self.parent.error('http', request, None, 302, 'fixture',
                                     {'location': 'https://example.invalid/'})

    monkeypatch.setattr(socket, 'create_connection', lambda *_a, **_kw: pytest.fail('network attempted'))
    original = build_opener
    monkeypatch.setattr(nine, 'build_opener',
                        lambda *handlers: original(*handlers, RedirectFixture()))
    source = nine.ScopedVision(atlas=tmp_path, authority=nine.AUTHORITY, symbol='ETHUSDT')
    with pytest.raises(ValueError, match='SOURCE_REDIRECT_DENIED'):
        source.discover(now_ms=START+DAY)


def test_listing_authorization_preserves_both_download_authority_pins(tmp_path, setup):
    from aql.warehouse.resume import LEGACY_ETH_AUTHORITY_PIN

    original = tmp_path / 'private' / 'warehouse-gap-authority.json'
    before = original.read_bytes()
    authorize_listing_fixture(tmp_path)
    assert nine.seal(nine.canonical(nine.load_authority(tmp_path))) == (
        '8f8387670aab835689ed642953347995d7b4c78422137d9accb51f4414bcdd0a')
    assert LEGACY_ETH_AUTHORITY_PIN == '37b543bd8e9d9899a193a482271b5252fbf9cefeb621bc123e7240f7c9c3eff3'
    assert original.read_bytes() == before


def test_explicit_listing_attestation_creates_only_immutable_listing_file(tmp_path, setup, monkeypatch, capsys):
    from pathlib import Path

    old = tmp_path / 'private' / 'warehouse-gap-authority.json'
    before = old.read_bytes()
    path = old.with_name(nine.LISTING_FILE)
    is_dir = Path.is_dir
    monkeypatch.setattr(nine, 'ATLAS', tmp_path)
    monkeypatch.setattr(Path, 'is_dir', lambda self: self == Path('E:/') or is_dir(self))
    with monkeypatch.context() as env:
        env.setattr(nine.sys, 'platform', 'win32')
        env.setattr(nine.sys, 'argv', ['nine', 'authorize-listing'])
        assert nine.main() == 2
        assert not path.exists()
        env.setattr(nine.sys, 'argv', ['nine', 'authorize-listing', '--attest-owner-listing'])
        assert nine.main() == 0
        original = path.read_bytes()
        assert original == nine.canonical(nine.LISTING_AUTHORITY)
        assert nine.main() == 0
        path.write_bytes(b'{"listing_permission_ref":"different"}')
        assert nine.main() == 2
    assert path.read_bytes() == b'{"listing_permission_ref":"different"}'
    assert old.read_bytes() == before
    output = capsys.readouterr().out
    assert 'STOP NINE_LISTING_ATTESTATION_REQUIRED' in output
    assert 'PASS listing authority' in output
    assert 'STOP FORWARD_OUTPUT_CONFLICT' in output


def test_owner_entry_fails_before_io_outside_windows(monkeypatch, capsys):
    monkeypatch.setattr(nine.sys, 'platform', 'linux')
    monkeypatch.setattr(nine.sys, 'argv', ['nine', 'report'])
    assert nine.main() == 2
    assert capsys.readouterr().out.strip() == 'STOP E_DRIVE_MISSING'


def test_owner_launchers_pin_e_and_disable_python_bytecode():
    from pathlib import Path
    import re

    tools = Path(nine.__file__).parent
    for name in ('ATLAS-WAREHOUSE-NINE.ps1', 'ATLAS-WAREHOUSE-AUTH.ps1'):
        text = (tools / name).read_text()
        assert not re.search(r'(?i)[cd]:[\\/]', text)
        if name.endswith('AUTH.ps1'):
            assert '[switch]$AttestOwnerReferences' in text and r'\$AttestOwnerReferences' not in text
        assert "Test-Path -LiteralPath 'E:\\'" in text and '$Python -I -B' in text and 'Assert-AtlasRuntime' in text


def test_trial_accepts_and_records_trailing_missing_minutes(tmp_path, setup):
    _, _btc = setup
    archive = KEY.replace('BTCUSDT', 'ETHUSDT')
    raw, manifest = fixture(key=archive, count=1439)

    class TruncatedDay:
        symbol = 'ETHUSDT'
        authority = nine.AUTHORITY

        def discover(self, **_):
            return [dict(key=archive, size=len(raw), start_ms=START, end_ms=START + DAY)]

        def acquire(self, store, _archive, *, expected_size):
            return store.write_once('raw/synthetic.zip', raw), manifest

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
                          source_factory=lambda **_: TruncatedDay(),
                          free_space=lambda _: 2*nine.RESERVE_BYTES, now_ms=START + DAY)
    assert result['status'] == 'PASS'
    assert result['symbol_reports'][0]['missing_candles'] == 1
    assert (tmp_path / 'reports' / 'warehouse-nine-eth-gap-trial.json').exists()



def test_holdout_checked_before_discovery_and_archive_requests():
    from datetime import datetime, timezone

    cutoff = nine.HOLDOUT_START_MS
    label = datetime.fromtimestamp(cutoff / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
    key = KEY.replace('BTCUSDT', 'ETHUSDT').replace(KEY[-14:-4], label)
    start, end = nine.archive_window(key, symbol='ETHUSDT')
    source = nine.ScopedVision(authority=nine.AUTHORITY, symbol='ETHUSDT',
                              opener=lambda *_args, **_kwargs: pytest.fail('network attempted'))
    for suffix in ('', '.CHECKSUM'):
        with pytest.raises(ValueError, match='NINE_ARCHIVE_HOLDOUT'):
            source.open(nine.HOST + key + suffix)

    def discover(*, now_ms):
        assert now_ms == cutoff
        return [dict(key=key, start_ms=start, end_ms=end)]

    source.discover = discover
    nine.bounded_listing(source, cutoff, 'ETHUSDT')
    with pytest.raises(ValueError, match='NINE_ELIGIBLE_LISTING_EMPTY'):
        source.discover(now_ms=cutoff + DAY)


@pytest.mark.parametrize('mode', ['report', 'trial'])
@pytest.mark.parametrize('pending', [False, True])
def test_refuses_later_shard_or_pending_before_open(tmp_path, setup, mode, pending):
    root, _ = setup
    store = warehouse(root, symbol='ETHUSDT')
    path = store.path(nine.INTENT if pending else 'bars/2026-11-23.sqlite')
    path.parent.mkdir(parents=True)
    path.write_bytes(b'fixture must not be opened')

    def deny(**_):
        pytest.fail('discovery or download attempted')

    expected = 'NINE_PENDING_COMMIT_RECOVERY_BLOCKED' if pending else 'NINE_SHARD_HOLDOUT'
    with pytest.raises(ValueError, match=expected):
        nine.execute(tmp_path, mode=mode, symbols=('ETHUSDT',), factory=warehouse,
                     source_factory=deny, free_space=lambda _: 2*nine.RESERVE_BYTES)
    assert path.read_bytes() == b'fixture must not be opened'
    assert not (tmp_path / 'reports').exists()


def test_pending_created_after_preflight_is_refused_before_recovery(tmp_path, setup):
    root, _ = setup
    store = warehouse(root, symbol='ETHUSDT')
    path = store.path(nine.INTENT)

    def open_source(**_):
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture recovery must not see this')
        return nine.ScopedVision(authority=nine.AUTHORITY, symbol='ETHUSDT')

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
                          source_factory=open_source, free_space=lambda _: 2*nine.RESERVE_BYTES)
    assert result['reason'] == 'NINE_PENDING_COMMIT_RECOVERY_BLOCKED'
    assert path.read_bytes() == b'fixture recovery must not see this'
    assert not store.path('catalog/warehouse-policy.json').exists()


def test_report_refuses_retained_catalog_archive_before_raw_io(tmp_path, setup):
    root, _ = setup
    store = warehouse(root, symbol='ETHUSDT')
    key = KEY.replace('BTCUSDT', 'ETHUSDT').replace('2024-01-01', '2026-11-23')
    raw, manifest = fixture(nine.HOLDOUT_START_MS, key, count=2, unit=1000)
    with store.writer():
        store.import_archive(raw, manifest, key, observed_ms=nine.HOLDOUT_START_MS + DAY)
    source_path = store.path(f'raw/{nine.seal(raw)}.zip')
    source_path.unlink()
    with pytest.raises(ValueError, match='NINE_ARCHIVE_HOLDOUT'):
        nine.execute(tmp_path, mode='report', symbols=('ETHUSDT',), factory=warehouse,
                     free_space=lambda _: 2*nine.RESERVE_BYTES)


def test_report_refuses_undated_quarantine_without_reading_payload(tmp_path, setup):
    root, _ = setup
    store = warehouse(root, symbol='ETHUSDT')
    path = store.path('quarantine/undated.zip')
    path.parent.mkdir(parents=True)
    path.write_bytes(b'fixture must not be opened')
    with pytest.raises(ValueError, match='NINE_QUARANTINE_ZIP_WINDOW_UNKNOWN'):
        nine.execute(tmp_path, mode='report', symbols=('ETHUSDT',), factory=warehouse,
                     free_space=lambda _: 2*nine.RESERVE_BYTES)


def test_monthly_gap_does_not_fetch_duplicate_daily_to_repair(tmp_path, setup):
    from datetime import datetime, timezone

    monthly_key = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2024-01.zip'
    daily_key = KEY.replace('BTCUSDT', 'ETHUSDT')
    end = int(datetime(2024, 2, 1, tzinfo=timezone.utc).timestamp() * 1000)
    raw, manifest = fixture(key=monthly_key, count=12, missing=(6,))

    class Publisher:
        symbol = 'ETHUSDT'
        authority = nine.AUTHORITY

        def discover(self, *, now_ms):
            store = warehouse(setup[0], symbol='ETHUSDT')
            pin = nine.seal(nine.gap_registry.contract_bytes())
            assert store.path(f'catalog/{pin}.gap-contract.json').is_file()
            return [dict(key=monthly_key, size=len(raw), start_ms=START, end_ms=end),
                    dict(key=daily_key, size=len(raw), start_ms=START, end_ms=START+DAY)]

        def acquire(self, store, key, *, expected_size):
            assert key == monthly_key
            return store.write_once('raw/monthly-fixture.zip', raw), manifest

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
                          source_factory=lambda **_: Publisher(),
                          free_space=lambda _: 2*nine.RESERVE_BYTES, now_ms=end)
    assert result['status'] == 'PASS'
    item = result['symbol_reports'][0]
    assert item['one_minute_rows'] == 11
    assert item['missing_candles'] == (end-START)//60_000 - 11
    assert item['gap_status'] == 'ACQUIRED_WITH_GAPS'


def test_report_refuses_missing_gap_ledger(tmp_path, setup):
    result = nine.execute(tmp_path, mode='report', symbols=('ETHUSDT',), factory=warehouse,
                          free_space=lambda _: 2*nine.RESERVE_BYTES)
    assert result['status'] == 'STOP'
    assert result['reason'] == 'GAP_REGISTRY_REQUIRED'
    assert not (setup[0] / 'by-symbol').exists()


def test_full_eth_retries_after_ledger_publication_interruption(tmp_path, setup, monkeypatch):
    first = KEY.replace('BTCUSDT', 'ETHUSDT')
    second = first.replace('2024-01-01', '2024-01-02')
    archives = {first: fixture(START, first, count=6),
                second: fixture(START+DAY, second, count=6)}

    class Publisher:
        symbol = 'ETHUSDT'
        authority = nine.AUTHORITY

        def discover(self, **_):
            return [dict(key=key, size=len(archives[key][0]), start_ms=START+offset*DAY,
                         end_ms=START+(offset+1)*DAY) for offset, key in enumerate(archives)]

        def acquire(self, store, key, *, expected_size):
            raw, manifest = archives[key]
            return store.write_once(f'raw/{nine.seal(raw)}.zip', raw), manifest

    options = dict(factory=warehouse, source_factory=lambda **_: Publisher(), now_ms=START+2*DAY,
                   free_space=lambda _: 2*nine.RESERVE_BYTES)
    assert nine.execute(tmp_path, mode='trial', **options)['status'] == 'PASS'
    store = warehouse(setup[0], symbol='ETHUSDT')
    trial_pin = nine.gap_registry.read(store)['gap_registry_sha256']
    write_state = nine.gap_registry.atomic_state
    with monkeypatch.context() as interrupted:
        def stop(warehouse, relative, body):
            if relative == nine.gap_registry.POINTER:
                raise OSError('simulated gap pointer interruption')
            return write_state(warehouse, relative, body)

        interrupted.setattr(nine.gap_registry, 'atomic_state', stop)
        failed = nine.execute(tmp_path, mode='backfill', symbols=('ETHUSDT',), **options)
    assert failed['status'] == 'STOP'
    with pytest.raises(ValueError, match='EXHAUSTION_MISMATCH|FACTS_MISMATCH'):
        nine.gap_registry.read(store)
    resumed = nine.execute(tmp_path, mode='backfill', symbols=('ETHUSDT',), **options)
    assert resumed['status'] == 'PASS'
    ledger = nine.gap_registry.read(store)
    assert ledger['rows'] == 12 and ledger['gap_registry_sha256'] != trial_pin
    assert store.path(f'catalog/{trial_pin}.gap-registry.json').exists()
