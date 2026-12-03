"""Synthetic checks for the offline BTC research runner."""

from pathlib import Path
import subprocess
import sys

import pytest

from aql.warehouse.research_inventory import scoped_inventory

from tests.test_warehouse import fixture, warehouse
from tools import btc_research_backtest as backtest


def test_read_only_report_is_deterministic_and_refuses_holdout(tmp_path, monkeypatch):
    store = warehouse(tmp_path)
    first, minute = backtest.START, backtest.MINUTE
    key = 'data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2023-04-01.zip'
    raw, checksum = fixture(first, key, count=120, changed=50)
    holdout = backtest.HOLDOUT_START_MS
    later_archive = key.replace('2023-04-01', '2026-11-23')
    later_raw, later_checksum = fixture(holdout, later_archive, count=2, unit=1000)
    with store.writer():
        store.import_archive(raw, checksum, key, observed_ms=first + 86_400_000)
        store.import_archive(later_raw, later_checksum,
                             later_archive, observed_ms=holdout + 86_400_000)
    assert len(store._existing(holdout)) == 2
    original_read = store._existing
    read_days = []

    def guarded_read(day):
        assert day < holdout
        read_days.append(day)
        return original_read(day)

    def deny_writer():
        pytest.fail('backtest opened a writer')

    monkeypatch.setattr(store, '_existing', guarded_read)
    monkeypatch.setattr(store, 'writer', deny_writer)
    with pytest.raises(ValueError, match='PIPELINE_HOLDOUT_REFUSED'):
        backtest.run(store, start=holdout - minute, end=holdout + minute)
    assert read_days == []

    report = backtest.run(store, start=first, end=first + 120 * minute)
    repeated = backtest.run(store, start=first, end=first + 120 * minute)
    assert backtest.canonical(report) == backtest.canonical(repeated)
    assert report['report_sha256'] == backtest.seal(backtest.canonical(
        {key: value for key, value in report.items() if key != 'report_sha256'}))
    assert read_days == [first, first]
    assert report['warehouse_inventory_before'] == report['warehouse_inventory_after']
    assert report['bar_count'] == 120 and report['first_open_ms'] == first
    assert report['last_open_ms'] == first + 119 * minute
    assert report['orders'] == 0 and report['status'] == 'RESEARCH_ONLY'
    assert report['trading_authority'] == 'NONE'


def test_simulated_crossover_uses_next_open_and_costs():
    minute, first = backtest.MINUTE, backtest.START
    prices = [20] * 23 + [30] * 25 + [10] * 26 + [40] * 26 + [15] * 26
    bars = []
    for i, price in enumerate(prices):
        opened = first + i * minute
        bars.append((opened, opened + minute - 1, price + 1, price + 1, price, price, 1))

    result = backtest.simulate(bars, 10, 5)
    assert result['trade_count'] >= 1
    decisions = {d.decision_cutoff_ms: d.signal for d in backtest.ema_crossover_decisions(bars)}
    by_open = {bar[0]: bar[2] for bar in bars}
    for trade in result['trades']:
        entry, exit_ = trade['entry_open_ms'], trade['exit_open_ms']
        assert decisions[entry] == 'ENTER_LONG' and decisions[exit_] == 'EXIT_LONG'
        assert trade['entry_signal_close_ms'] == entry - 1
        assert trade['exit_signal_close_ms'] == exit_ - 1
        assert trade['entry_price'] == by_open[entry] and trade['exit_price'] == by_open[exit_]
    assert result['net_return'] < result['gross_return']
    assert result['per_month'][0]['trade_count'] == result['trade_count']


def test_inventory_change_refuses_report(tmp_path, monkeypatch):
    store = warehouse(tmp_path)
    hashes = iter(('before', 'after'))
    monkeypatch.setattr(backtest, 'inventory', lambda _: next(hashes))
    monkeypatch.setattr(backtest, 'read_slice', lambda *_: ([], []))
    monkeypatch.setattr(backtest, 'simulate', lambda *_: {})
    with pytest.raises(ValueError, match='PIPELINE_WAREHOUSE_CHANGED'):
        backtest.run(store)


def test_cli_rejects_non_owner_drive_and_test_temp_paths(tmp_path, monkeypatch):
    for root, out in ((tmp_path, r'E:\ATLAS\reports'),
                      (r'E:\ATLAS\DataWarehouse', r'Z:\reports')):
        monkeypatch.setattr(sys, 'argv', ['backtest', '--root', str(root), '--out', str(out)])
        with pytest.raises(ValueError, match='RESEARCH_OWNER_PATH_REQUIRES_E_DRIVE'):
            backtest.main()


def test_inventory_counts_post_holdout_files_without_opening_them(tmp_path, monkeypatch):
    store = warehouse(tmp_path)
    bars = tmp_path / 'bars'
    bars.mkdir()
    old = bars / '2026-11-22.sqlite'
    later = bars / '2026-11-23.sqlite'
    old.write_bytes(b'synthetic old bytes')
    later.write_bytes(b'synthetic later bytes')
    actual_open = Path.open
    opens = []

    def check_open(path, *args, **kwargs):
        assert path != later
        opens.append(path)
        return actual_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', check_open)
    assert len(scoped_inventory(store)) == 64
    assert opens == [old]


def test_runtime_socket_guard_blocks_socket_creation():
    process = subprocess.run([sys.executable, '-B', '-c', """
import socket
import sys
from aql.warehouse.research_inventory import deny_socket
sys.addaudithook(deny_socket)
socket.socket()
"""], capture_output=True, text=True, check=False)
    assert process.returncode != 0 and 'RESEARCH_SOCKET_DENIED' in process.stderr


@pytest.mark.parametrize('path', [
    'E:/ATLAS/reports/../DataWarehouse',
    'E:/ATLAS/reports.',
    'E:/ATLAS/reports ',
    'E:/ATLAS/reports/stream:alternate',
    'E:/ATLAS/DATAWA~1',
])
def test_ambiguous_owner_path_refused_before_native_resolution(path):
    from aql.warehouse.research_inventory import owner_windows_path

    with pytest.raises(ValueError, match='RESEARCH_OWNER_PATH_ALIAS'):
        owner_windows_path(path)


@pytest.mark.parametrize('link_kind', ['symlink', 'junction'])
def test_owner_native_resolution_refuses_link_metadata(tmp_path, monkeypatch, link_kind):
    import stat
    from types import SimpleNamespace
    from aql.warehouse import research_inventory

    candidate = tmp_path / 'alias'
    real_lstat = Path.lstat

    def link_lstat(path):
        if path == candidate:
            return SimpleNamespace(
                st_mode=stat.S_IFLNK if link_kind == 'symlink' else stat.S_IFDIR,
                st_file_attributes=0 if link_kind == 'symlink' else 0x400,
            )
        return real_lstat(path)

    monkeypatch.setattr(Path, 'lstat', link_lstat)
    monkeypatch.setattr(research_inventory, 'owner_windows_path', lambda _: None)
    with pytest.raises(ValueError, match='REPARSE_PATH_DENIED'):
        research_inventory.owner_path(candidate)


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_backtest_refuses_pending_commit(tmp_path, monkeypatch, phase):
    from aql.warehouse.commit import INTENT

    store = warehouse(tmp_path)
    marker = store.path(INTENT)
    marker.parent.mkdir()
    if phase == 'before':
        marker.touch()

    def read(*_):
        assert phase == 'after'
        marker.touch()
        return [], []

    monkeypatch.setattr(backtest, 'read_slice', read)
    monkeypatch.setattr(backtest, 'simulate', lambda *_: pytest.fail('pending commit reached replay'))
    with pytest.raises(ValueError, match='RESEARCH_WAREHOUSE_COMMIT_PENDING'):
        backtest.run(store)
