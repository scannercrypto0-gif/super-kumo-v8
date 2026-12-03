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
    (private / 'warehouse-authority.json').write_text(json.dumps(nine.AUTHORITY))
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

        def __init__(self, symbol):
            self.symbol = symbol
            self.archive = KEY.replace('BTCUSDT', symbol)
            self.raw, self.checksum = fixture(key=self.archive)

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
    assert downloaded.count('BNBUSDT') == 1
    assert downloaded.count('XRPUSDT') == 2
    assert downloaded[-1] == 'SOLUSDT'
    assert retry['symbol_reports'][1]['transport_interruptions'] == 1
    assert owned(btc) == before
    assert (lock.stat().st_ino, lock.stat().st_mtime_ns) == lock_before
    marker = tmp_path / 'reports' / 'warehouse-nine-eth-trial.json'
    body = json.loads(marker.read_bytes())
    body['authority_sha256'] = '0' * 64
    marker.write_bytes(nine.canonical(body))
    with pytest.raises(ValueError, match='ETH_TRIAL_REQUIRED'):
        nine.execute(tmp_path, mode='continue', **kwargs)


def test_missing_trial_and_low_capacity_fail_before_source(tmp_path, setup):
    def refuse(**kwargs):
        pytest.fail('source opened')

    with pytest.raises(ValueError, match='ETH_TRIAL_REQUIRED'):
        nine.execute(tmp_path, mode='continue', factory=warehouse, source_factory=refuse,
                     free_space=lambda _: 2*nine.RESERVE_BYTES)
    with pytest.raises(ValueError, match='WAREHOUSE_FREE_RESERVE'):
        nine.execute(tmp_path, mode='trial', factory=warehouse, source_factory=refuse,
                     free_space=lambda _: 0)


def test_all_online_urls_use_only_authorized_host():
    urls = []

    def reject_request(request, timeout):
        urls.append(request.full_url)
        raise ValueError('fixture stop')

    source = nine.ScopedVision(authority=nine.AUTHORITY, symbol='ETHUSDT', opener=reject_request)
    with pytest.raises(ValueError, match='fixture stop'):
        source.discover(now_ms=START + DAY)
    assert urls[0].startswith('https://data.binance.vision/?')
    with pytest.raises(ValueError, match='SOURCE_HOST_DENIED'):
        source.open('https://example.invalid/')
    assert len(urls) == 1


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


def test_trial_refuses_trailing_missing_minutes(tmp_path, setup):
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
    assert result['reason'] == 'ETH_TRIAL_TRAILING_MINUTES_MISSING'
    assert not (tmp_path / 'reports' / 'warehouse-nine-eth-trial.json').exists()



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


@pytest.mark.parametrize('mode', ['backfill', 'continue'])
def test_owner_session_refuses_known_eth_gap(mode):
    with pytest.raises(ValueError, match='ETH_FULL_HISTORY_BLOCKED_2017_09_GAP'):
        nine.owner_session_scope(mode)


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
