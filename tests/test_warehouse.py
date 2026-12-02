"""Generated source fixtures only. No provider, task or WS service calls."""
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import json
import os
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from aql.warehouse.engine import HistoricalWarehouse, DAY, parse_archive
from aql.warehouse.storage import seal
from aql.warehouse.source import VisionHTTP, HOST
from aql.warehouse.adapters import register_window

START = 1704067200000
KEY = 'data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2024-01-01.zip'
AUTH = dict(bulk_download_ref='TEST_ONLY', source_rights_ref='TEST_ONLY', network_permission_ref='TEST_ONLY')


def fixture(start=START, key=KEY, count=1440, missing=(), changed=None, unit=1):
    data = []
    for i in range(count):
        if i in missing:
            continue
        opened = (start + i * 60000) * unit
        close = '2' if i == changed else '1'
        data.append(f'{opened},1,2,1,{close},3,{opened+60000*unit-1},4,1,2,3,0\n')
    out = BytesIO()
    with ZipFile(out, 'w', compression=ZIP_DEFLATED) as z:
        z.writestr(key.rsplit('/', 1)[1][:-4] + '.csv', ''.join(data))
    raw = out.getvalue()
    checksum = (seal(raw) + '  ' + key.rsplit('/', 1)[1] + '\n').encode()
    return raw, checksum


def warehouse(path, **kw):
    return HistoricalWarehouse(path, reserve=0, test_root=True, **kw)


def test_replay_restart_native_read_and_gap_repair(tmp_path):
    raw, check = fixture(missing=(7,))
    w = warehouse(tmp_path)
    with w.writer():
        first = w.import_archive(raw, check, KEY, observed_ms=START+DAY)
        assert first['inserted_rows'] == 1439
        assert w.report()['internal_gaps'] == [[START+7*60000, START+8*60000]]
    w = warehouse(tmp_path)
    with w.writer():
        repeat = w.import_archive(raw, check, KEY, observed_ms=START+2*DAY)
        assert repeat['inserted_rows'] == 0
        repaired, check2 = fixture()
        repair = w.import_archive(repaired, check2, KEY, observed_ms=START+2*DAY)
        assert repair['inserted_rows'] == repair['repaired_internal_minutes'] == 1
    report = w.report()
    assert report['one_minute_rows'] == 1440 and not report['internal_gaps']
    assert report['available_complete_projections']['15m'] == 96
    assert len(list((tmp_path/'raw').glob('*.zip'))) == 2
    row = w.query('15m', START, START+900000, cutoff_ms=START+2*DAY)[0]
    assert row['v'] == '45' and row['source_class'] == 'RETROSPECTIVE_NON_PIT'
    from research_wp_r0.historical_library import HistoricalLibrary
    lib = HistoricalLibrary()
    manifest = register_window(w, lib, dataset_id='warehouse-test', interval='15m',
                               start_ms=START, end_ms=START+DAY, cutoff_ms=START+2*DAY)
    assert manifest.bar_count == 96 and manifest.verify_integrity()


def test_corruption_conflict_future_and_immutability(tmp_path):
    w = warehouse(tmp_path)
    raw, check = fixture()
    with w.writer():
        with pytest.raises(ValueError, match='CHECKSUM'):
            w.import_archive(raw+b'x', check, KEY, observed_ms=START+DAY)
        assert not list((tmp_path/'bars').glob('*.sqlite'))
        w.import_archive(raw, check, KEY, observed_ms=START+DAY)
        before = (tmp_path/'bars/2024-01-01.sqlite').read_bytes()
        changed, check2 = fixture(changed=2)
        with pytest.raises(ValueError, match='SOURCE_BAR_CONFLICT'):
            w.import_archive(changed, check2, KEY, observed_ms=START+DAY)
        assert (tmp_path/'bars/2024-01-01.sqlite').read_bytes() == before
        with pytest.raises(ValueError, match='INCOMPLETE_SOURCE'):
            w.import_archive(raw, check, KEY, observed_ms=START+DAY-1)
    with pytest.raises(ValueError, match='FUTURE|UNAVAILABLE'):
        w.query('15m', START, START+900000, cutoff_ms=START+900000)


def test_storage_caps_paths_links_lock_and_unknown_data(tmp_path):
    w = warehouse(tmp_path/'cap', cap=1000)
    with w.writer():
        with pytest.raises(ValueError, match='BUDGET'):
            w.write_once('raw/test', b'x'*1001)
        assert not (tmp_path/'cap/raw/test').exists()
        for name in ('../escaped', 'raw/../../escaped', '/escaped', 'raw/C:escaped'):
            with pytest.raises(ValueError, match='PATH_ESCAPE'):
                w.path(name)
        other = warehouse(tmp_path/'cap', cap=1000)
        with pytest.raises(ValueError, match='BUSY'):
            with other.writer():
                pass
    outside = tmp_path/'outside'
    outside.mkdir()
    symlink = tmp_path/'linked'
    try:
        symlink.symlink_to(outside, target_is_directory=True)
    except OSError:
        pass  # Windows runner without symlink privilege; reparse covered separately.
    else:
        with pytest.raises(ValueError, match='REPARSE'):
            warehouse(symlink)
    occupied = tmp_path/'occupied'
    occupied.mkdir()
    (occupied/'existing').write_text('keep')
    with pytest.raises(ValueError, match='UNMANAGED'):
        with warehouse(occupied).writer():
            pass
    assert (occupied/'existing').read_text() == 'keep'


@pytest.mark.parametrize('unit,start,key', [
    (1, START, KEY),
    (1000, 1735689600000, KEY.replace('2024-01-01', '2025-01-01')),
])
def test_timestamp_units(unit, start, key):
    raw, check = fixture(start, key, unit=unit)
    rows, meta = parse_archive(raw, check, key, start+DAY)
    assert rows[-1]['open_ms'] == start+1439*60000
    assert meta['timestamp_unit'] == ('us' if unit == 1000 else 'ms')


class Response(BytesIO):
    def __init__(self, raw, status=200, headers=None, fail_after=None):
        super().__init__(raw)
        self.status = status
        self.headers = headers or {'Content-Length': str(len(raw))}
        self.fail_after = fail_after
    def read(self, size=-1):
        if self.fail_after is not None:
            if self.tell() >= self.fail_after:
                raise ConnectionResetError('fixture disconnect')
            size = min(size, self.fail_after-self.tell())
        return super().read(size)


def test_interrupted_download_resumes_range_and_checksum(tmp_path):
    raw, check = fixture()
    requests = []
    disconnected = [False]
    def opener(req, timeout):
        requests.append((req.full_url, dict(req.header_items())))
        if req.full_url.endswith('.CHECKSUM'):
            return Response(check)
        offset = int(req.get_header('Range').split('=')[1].split('-')[0]) if req.has_header('Range') else 0
        if not disconnected[0]:
            disconnected[0] = True
            return Response(raw, fail_after=200)
        assert offset == 200
        return Response(raw[offset:], 206, {'Content-Range': f'bytes {offset}-{len(raw)-1}/{len(raw)}'})
    http = VisionHTTP(authority=AUTH, opener=opener)
    w = warehouse(tmp_path)
    with w.writer():
        with pytest.raises(ConnectionResetError):
            http.acquire(w, KEY, expected_size=len(raw))
    with warehouse(tmp_path).writer() as w:
        path, retained = http.acquire(w, KEY, expected_size=len(raw))
        assert path.read_bytes() == raw and retained == check
    assert any('Range' in h for _, h in requests)


def test_recover_after_shard_commit_before_catalog(tmp_path, monkeypatch):
    w = warehouse(tmp_path)
    raw, check = fixture()
    original = w.write_once
    def crash(relative, data):
        if relative.startswith('catalog/') and relative != 'catalog/warehouse-policy.json':
            raise OSError('fixture crash')
        return original(relative, data)
    with w.writer():
        monkeypatch.setattr(w, 'write_once', crash)
        with pytest.raises(OSError, match='crash'):
            w.import_archive(raw, check, KEY, observed_ms=START+DAY)
    with warehouse(tmp_path).writer() as recovered:
        result = recovered.import_archive(raw, check, KEY, observed_ms=START+2*DAY)
        assert result['inserted_rows'] == 0
        assert recovered.report()['one_minute_rows'] == 1440


def test_weekly_monday_membership_and_all_intervals(tmp_path):
    w = warehouse(tmp_path)
    with w.writer():
        for d in range(7):
            start = START+d*DAY
            key = KEY.replace('2024-01-01', f'2024-01-{d+1:02d}')
            raw, check = fixture(start, key)
            w.import_archive(raw, check, key, observed_ms=START+8*DAY)
    report = w.report()
    assert report['available_complete_projections'] == {
        '1m':10080, '5m':2016, '15m':672, '30m':336, '1h':168, '1d':7, '1w':1}
    weekly = w.query('1w', START, START+7*DAY, cutoff_ms=START+8*DAY)[0]
    assert weekly['constituent_count'] == 10080 and weekly['v'] == '30240'
    with pytest.raises(ValueError, match='QUERY_BOUND'):
        w.query('1w', START+DAY, START+8*DAY, cutoff_ms=START+8*DAY)


def test_retained_daily_import_no_source_calls(tmp_path):
    from aql.warehouse.daily import import_retained
    source = tmp_path/'task-output'
    source.mkdir()
    raw, check = fixture()
    name = KEY.rsplit('/', 1)[1]
    (source/name).write_bytes(raw)
    (source/(name+'.CHECKSUM')).write_bytes(check)
    w = warehouse(tmp_path/'warehouse')
    report = import_retained(w, source, observed_ms=START+DAY)
    assert report['source_network_calls'] == report['scheduler_changes'] == 0
    assert report['one_minute_rows'] == 1440
    replay = import_retained(w, source, observed_ms=START+2*DAY)
    assert replay['this_run'][0]['inserted_rows'] == 0


@pytest.mark.parametrize('missing', [(), (3,)])
def test_source_run_completeness_truth(tmp_path, missing):
    from aql.warehouse.runner import run
    raw, check = fixture(missing=missing)
    class Source:
        authority = AUTH
        def discover(self, now_ms):
            return [dict(key=KEY, size=len(raw), start_ms=START, end_ms=START+DAY)]
        def acquire(self, w, key, expected_size):
            return w.write_once(f'raw/{seal(raw)}.zip', raw), check
    report = run(warehouse(tmp_path), Source(), now_ms=START+DAY, archive_limit=1)
    assert report['full_history_verified'] == (not missing)
    if not missing:
        assert run(warehouse(tmp_path), Source(), now_ms=START+DAY)['this_run'] == []


@pytest.mark.parametrize('status,content_range', [(206,'bytes 99-200/201'), (302,''), (200,'')])
def test_bad_download_response_is_rejected(tmp_path, status, content_range):
    raw, check = fixture()
    def opener(req, timeout):
        if req.full_url.endswith('.CHECKSUM'):
            return Response(check)
        return Response(raw, status, {'Content-Range':content_range, 'Content-Length':'0'})
    with warehouse(tmp_path).writer() as w:
        with pytest.raises(ValueError, match='RANGE|STATUS|LENGTH'):
            VisionHTTP(authority=AUTH, opener=opener).acquire(w, KEY)


def test_corrupt_download_quarantined(tmp_path):
    raw, check = fixture()
    bad = raw[:-1] + bytes([raw[-1]^1])
    def opener(req, timeout):
        return Response(check if req.full_url.endswith('.CHECKSUM') else bad)
    with warehouse(tmp_path).writer() as w:
        with pytest.raises(ValueError, match='CHECKSUM_MISMATCH'):
            VisionHTTP(authority=AUTH, opener=opener).acquire(w, KEY)
        assert len(list((tmp_path/'quarantine').glob('*.zip'))) == 1
        assert not (tmp_path/f'raw/{seal(raw)}.zip').exists()


def test_listing_pagination_and_complete_periods():
    pages = [b'''<ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>x</NextContinuationToken>
      <Contents><Key>data/spot/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-2024-01.zip</Key><Size>100</Size></Contents></ListBucketResult>''',
      b'<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>',
      (f'<ListBucketResult><IsTruncated>false</IsTruncated><Contents><Key>{KEY}</Key><Size>100</Size></Contents>'
       '<Contents><Key>data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2024-01-02.zip</Key><Size>100</Size></Contents></ListBucketResult>').encode()]
    urls = []
    def opener(req, timeout):
        urls.append(req.full_url)
        return Response(pages.pop(0))
    result = VisionHTTP(authority=AUTH, opener=opener).discover(now_ms=START+DAY)
    assert len(result) == 1 and result[0]['key'] == KEY
    assert 'continuation-token=x' in urls[1]


def test_runtime_reserve_and_reparse_attribute(tmp_path, monkeypatch):
    import aql.warehouse.storage as storage
    with warehouse(tmp_path).writer() as w:
        monkeypatch.setattr(storage.shutil, 'disk_usage', lambda path: type('Usage', (), {'free':0})())
        with pytest.raises(ValueError, match='FREE_RESERVE'):
            w.write_once('raw/not-written', b'x')
    class S:
        st_mode = 0o040755
        st_file_attributes = 0x400
    monkeypatch.setattr(storage.Path, 'lstat', lambda self: S())
    with pytest.raises(ValueError, match='REPARSE'):
        storage.safe(tmp_path)


def test_kernel_lock_released_on_process_death_and_ws_untouched(tmp_path):
    import os
    import subprocess
    import sys
    root = tmp_path/'warehouse'
    ws = tmp_path/'existing-ws'
    ws.mkdir()
    (ws/'receipt.json').write_text('{"existing":"unchanged"}')
    before = (ws/'receipt.json').read_bytes()
    code = '''import os,sys
from aql.warehouse.engine import HistoricalWarehouse
with HistoricalWarehouse(sys.argv[1],reserve=0,test_root=True).writer():
    os._exit(17)
'''
    result = subprocess.run([sys.executable, '-c', code, str(root)])
    assert result.returncode == 17
    with warehouse(root).writer() as w:
        w.write_once('receipts/recovered.json', b'{}')
    assert (ws/'receipt.json').read_bytes() == before
    # Capture modules are not dependencies of the warehouse acquisition/import.
    import ast
    modules = Path(__file__).resolve().parents[1]/'src/aql/warehouse'
    for path in modules.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not any(x in (node.module or '') for x in ('collector', 'research_ws', 'scheduler'))


def test_monthly_then_daily_does_not_download_duplicate_history(tmp_path):
    from aql.warehouse.runner import run
    monthly_key = KEY.replace('/daily/', '/monthly/').replace('2024-01-01.zip', '2024-01.zip')
    raw, check = fixture(key=monthly_key)
    calls = []
    class Source:
        authority = AUTH
        def discover(self, now_ms):
            return [dict(key=monthly_key, size=len(raw), start_ms=START, end_ms=START+31*DAY),
                    dict(key=KEY, size=100, start_ms=START, end_ms=START+DAY)]
        def acquire(self, w, key, expected_size):
            calls.append(key)
            assert key == monthly_key
            return w.write_once(f'raw/{seal(raw)}.zip', raw), check
    report = run(warehouse(tmp_path), Source(), now_ms=START+31*DAY)
    assert calls == [monthly_key] and report['one_minute_rows'] == 1440
    assert report['full_history_verified'] is False


def test_lost_daily_shard_recovers_from_retained_partial_month_without_network(tmp_path):
    from aql.warehouse.runner import run
    monthly_key = KEY.replace('/daily/', '/monthly/').replace('2024-01-01.zip','2024-01.zip')
    raw, check = fixture(key=monthly_key)
    calls = []
    class Source:
        authority = AUTH
        def discover(self, now_ms):
            return [dict(key=monthly_key,size=len(raw),start_ms=START,end_ms=START+31*DAY)]
        def acquire(self, w, key, expected_size):
            calls.append(key)
            return w.write_once(f'raw/{seal(raw)}.zip',raw),check
    w = warehouse(tmp_path)
    run(w,Source(),now_ms=START+31*DAY)
    (tmp_path/'bars/2024-01-01.sqlite').unlink()
    report = run(warehouse(tmp_path),Source(),now_ms=START+31*DAY)
    assert len(calls) == 1 and report['one_minute_rows'] == 1440
    assert report['this_run'][0]['inserted_rows'] == 1440


def _assert_namespace_rejected(root, error):
    btc = warehouse(root)
    with pytest.raises(ValueError, match=error):
        btc.used()
    with pytest.raises(ValueError, match=error), btc.writer():
        pytest.fail("invalid namespace reached writer")
    with pytest.raises(ValueError, match=error):
        warehouse(root, symbol="ETHUSDT")


def test_symbol_namespace_regular_file_is_rejected(tmp_path):
    namespace = tmp_path / "by-symbol"
    namespace.write_bytes(b"not a directory")
    _assert_namespace_rejected(tmp_path, "WAREHOUSE_SYMBOL_NAMESPACE_NOT_DIRECTORY")
    assert namespace.read_bytes() == b"not a directory"
    assert not (tmp_path / "catalog").exists()


@pytest.mark.parametrize("dangling", [False, True])
def test_symbol_namespace_symlink_is_rejected(tmp_path, dangling):
    outside = tmp_path / "outside"
    if not dangling:
        outside.mkdir()
    namespace = tmp_path / "by-symbol"
    try:
        namespace.symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Directory symlinks unavailable for this user: {exc}")
    _assert_namespace_rejected(tmp_path, "REPARSE_PATH_DENIED")
    assert namespace.is_symlink()
    if dangling:
        assert not outside.exists()
    else:
        assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction test")
def test_symbol_namespace_windows_junction_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    namespace = tmp_path / "by-symbol"
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(namespace), str(outside)],
                            capture_output=True, text=True)
    if result.returncode:
        pytest.skip(f"Windows directory junction unavailable: {result.stderr.strip()}")
    try:
        _assert_namespace_rejected(tmp_path, "REPARSE_PATH_DENIED")
        assert list(outside.iterdir()) == []
    finally:
        namespace.rmdir()


@pytest.mark.parametrize(("name", "is_file"), [
    ("legacy-backup.zip", True), ("ETHUSDT", True), ("legacy", False),
    ("BTCUSDT", False), ("ethusdt", False),
])
def test_symbol_namespace_unmanaged_entry_is_rejected_without_writes(tmp_path, name, is_file):
    eth = warehouse(tmp_path, symbol="ETHUSDT")
    namespace = tmp_path / "by-symbol"
    namespace.mkdir()
    entry = namespace / name
    if is_file:
        entry.write_bytes(b"original data")
    else:
        entry.mkdir()

    error = "WAREHOUSE_SYMBOL_NAMESPACE_UNMANAGED_ENTRY"
    _assert_namespace_rejected(tmp_path, error)
    with pytest.raises(ValueError, match=error), eth.writer():
        pytest.fail("invalid namespace reached writer")

    assert list(tmp_path.iterdir()) == [namespace]
    assert list(namespace.iterdir()) == [entry]
    if is_file:
        assert entry.read_bytes() == b"original data"
    else:
        assert list(entry.iterdir()) == []


def test_symbol_namespace_accepts_empty_approved_directory(tmp_path):
    root = tmp_path / "by-symbol" / "ETHUSDT"
    root.mkdir(parents=True)
    btc = warehouse(tmp_path)
    assert btc.used() == 0
    with btc.writer():
        assert list(root.iterdir()) == []
    eth = warehouse(tmp_path, symbol="ETHUSDT")
    with eth.writer():
        assert eth.path("catalog/warehouse-policy.json").is_file()


def test_preexisting_unmanaged_symbol_child_is_never_adopted(tmp_path):
    payload = tmp_path / "by-symbol" / "ETHUSDT" / "unmanaged.zip"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"legacy unmanaged data")
    btc = warehouse(tmp_path)
    assert btc.used() == 0
    with btc.writer():
        assert btc.path("catalog/warehouse-policy.json").is_file()
    eth = warehouse(tmp_path, symbol="ETHUSDT")
    with pytest.raises(ValueError, match="UNMANAGED_EXISTING_WAREHOUSE_REQUIRES_ADOPTION"), eth.writer():
        pytest.fail("unmanaged symbol root was adopted")
    assert not eth.path("catalog/warehouse-policy.json").exists()
    assert payload.read_bytes() == b"legacy unmanaged data"


@pytest.mark.parametrize(("first_symbol", "second_symbol"), [
    ("BTCUSDT", "ETHUSDT"), ("ETHUSDT", "BTCUSDT"), ("ETHUSDT", "SOLUSDT"),
])
def test_writers_sharing_a_base_root_serialize_across_symbols(tmp_path, first_symbol, second_symbol):
    first = warehouse(tmp_path, symbol=first_symbol)
    second = warehouse(tmp_path, symbol=second_symbol)
    with first.writer():
        with pytest.raises(ValueError, match="WAREHOUSE_WRITER_BUSY"), second.writer():
            pytest.fail("writers overlapped across symbols")
        assert not second.locked
        assert not second.path("catalog/warehouse-policy.json").exists()
    with second.writer():
        assert second.locked


def test_existing_legacy_btc_policy_and_usage_survive_eth_creation(tmp_path):
    btc = warehouse(tmp_path)
    # Simulate the on-disk legacy layout before any symbol namespace exists.
    policy = btc.path("catalog/warehouse-policy.json")
    policy.parent.mkdir()
    legacy_policy = (
        f'{{"cap":{btc.cap},"reserve":0,"root":{json.dumps(str(tmp_path))},'
        '"schema":"aql.warehouse.policy.v1"}'
    ).encode()
    policy.write_bytes(legacy_policy)
    (policy.parent / "writer.lock").touch()
    with btc.writer():
        btc.write_once("raw/legacy", b"original BTC data")
    baseline = btc.used()
    assert not (tmp_path / "by-symbol").exists()
    eth = warehouse(tmp_path, symbol="ETHUSDT")
    with eth.writer():
        eth.write_once("raw/synthetic", b"ETH data")
    with btc.writer():
        assert btc.used() == baseline
        assert policy.read_bytes() == legacy_policy
        assert btc.path("raw/legacy").read_bytes() == b"original BTC data"


@pytest.fixture
def socket_denied(monkeypatch):
    import socket

    def fail(*args, **kwargs):
        pytest.fail("warehouse plan attempted network access")

    monkeypatch.setattr(socket, 'socket', fail)
    monkeypatch.setattr(socket, 'getaddrinfo', fail)


def test_plan_matches_fresh_backfill_with_fake_fetcher(tmp_path, monkeypatch, capsys, socket_denied):
    from aql.warehouse.runner import main, plan, run
    from aql.warehouse.source import archive_window

    root = tmp_path / 'warehouse'
    symbol = 'ETHUSDT'
    keys = [f'data/spot/monthly/klines/{symbol}/1m/{symbol}-1m-2024-{month}.zip'
            for month in ('01', '02')]
    raw, checksum = fixture(key=keys[0])
    archives = []
    for key in keys:
        start, end = archive_window(key, symbol=symbol)
        archives.append(dict(key=key, start_ms=start, end_ms=end, size=len(raw)))
    now = archives[-1]['end_ms']
    listing = tmp_path / 'listing.json'
    payload = json.dumps(dict(schema='aql.warehouse.source-listing.v1',
                              observed_ms=now, archives=archives[::-1]))
    listing.write_text(payload, encoding='utf-8')
    monkeypatch.setattr('sys.argv', ['runner', 'plan', '--root', str(root), '--symbol',
                                   symbol, '--archive-limit', '1', '--listing', str(listing)])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'planned'
    assert report['warehouse_directory'] == str(root / 'by-symbol' / symbol)
    assert report['start'] == '2024-01'
    assert not report['warehouse_directory_exists']
    assert set(report['authorization_fields']) == set(AUTH)
    short = plan(root, symbol, 3, listing=json.loads(payload))
    assert short['status'] == 'refused: monthly listing cannot fill archive limit'
    assert len(short['archives']) == 2
    assert list(tmp_path.iterdir()) == [listing]
    assert listing.read_text(encoding='utf-8') == payload

    requested = []

    class FakeFetcher:
        authority = AUTH

        def discover(self, *, now_ms):
            assert now_ms == now
            return archives

        def acquire(self, target, key, *, expected_size):
            requested.append(key)
            assert expected_size == len(raw)
            return target.write_once(f'raw/{seal(raw)}.zip', raw), checksum

    fetcher = FakeFetcher()
    fetcher.symbol = symbol
    result = run(warehouse(root, symbol=symbol), fetcher, now_ms=now, archive_limit=1)
    assert result['failures'] == []
    assert requested == keys[:1]
    assert report['archives'] == [
        dict(name=key.rsplit('/', 1)[1], zip_url=HOST+key, checksum_url=HOST+key+'.CHECKSUM')
        for key in requested
    ]


@pytest.mark.parametrize(('symbol', 'existing', 'status'), [
    ('BTCUSDT', False, 'start unknown'),
    ('BTCUSDT', True, 'refused'),
    ('ETHUSDT', True, 'refused'),
    ('FAKEUSDT', False, None),
])
def test_plan_refusal_is_read_only(tmp_path, monkeypatch, capsys, socket_denied,
                                   symbol, existing, status):
    from aql.warehouse.runner import main

    root = tmp_path / 'warehouse'
    directory = root if symbol == 'BTCUSDT' else root / 'by-symbol' / symbol
    if existing:
        directory.mkdir(parents=True)
    before = list(tmp_path.rglob('*'))
    monkeypatch.setattr('sys.argv', ['runner', 'plan', '--root', str(root), '--symbol', symbol])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    output = capsys.readouterr()
    if status is None:
        assert 'invalid choice' in output.err
    else:
        report = json.loads(output.out)
        assert report['status'] == status
        assert report['warehouse_directory_exists'] is existing
        assert report['warehouse_directory'] == str(directory)
        assert report['archives'] == []
    assert list(tmp_path.rglob('*')) == before
