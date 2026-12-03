"""Run from a checkout with Python 3.11+ and the declared dependencies installed.

    python -B tools/synthetic_warehouse_trial.py

The trial's preflight refuses incomplete periods and existing destinations.
The read case configures the warehouse cutoff with the Atlas Holdout constant. Neither wrapper
changes the production warehouse's admission or query contracts.
"""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
MINUTE = 60_000
MONTH = '2024-02'


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def expect_refusal(action, reason):
    try:
        action()
    except ValueError as exc:
        require(str(exc) == reason, f'expected {reason}, got {exc}')
    else:
        raise ValueError(f'expected refusal: {reason}')


def tree_hash(root, *, exclude_btc_namespace=False):
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if exclude_btc_namespace and relative.parts[0] == 'by-symbol':
            continue
        if path.is_file():
            digest.update(relative.as_posix().encode() + b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def run_cases(work):
    from aql.warehouse.engine import HistoricalWarehouse, parse_archive
    from aql.warehouse.runner import catalog_index
    from aql.warehouse.source import archive_window
    from aql.warehouse.storage import seal
    from tools.atlas_holdout import HOLDOUT_START_MS

    def warehouse(name, symbol='ETHUSDT'):
        return HistoricalWarehouse(work / name, reserve=0, test_root=True, symbol=symbol)

    def publisher(label, symbol='ETHUSDT', period=MONTH, missing=None):
        cadence = 'monthly' if len(period) == 7 else 'daily'
        key = f'data/spot/{cadence}/klines/{symbol}/1m/{symbol}-1m-{period}.zip'
        first, end = archive_window(key, symbol=symbol)
        times = range(first, end, MINUTE)
        location = work / 'publisher' / label
        location.mkdir(parents=True)
        archive = location / key.rsplit('/', 1)[1]
        unit = 1000 if period >= '2025' else 1
        with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as bundle:
            with bundle.open(archive.stem + '.csv', 'w') as csv:
                for index, opened in enumerate(times):
                    if index != missing:
                        price = index % 11 + 1
                        csv.write(f'{opened*unit},{price},{price+1},{price},{price},3,'
                                  f'{(opened+MINUTE)*unit-1},4,1,2,3,0\n'.encode())
        manifest = archive.with_suffix('.zip.CHECKSUM')
        manifest.write_text(f'{seal(archive.read_bytes())}  {archive.name}\n', encoding='ascii')
        return key, archive, manifest, times

    def ingest(target, fixture):
        key, archive, manifest, times = fixture
        if target.root.exists():
            require(key not in catalog_index(target), 'TRIAL_RANGE_ALREADY_INGESTED')
            raise ValueError('TRIAL_DIRECTORY_EXISTS')
        require(manifest.is_file(), 'TRIAL_CHECKSUM_MISSING')
        raw, checksum = archive.read_bytes(), manifest.read_bytes()
        observed = times.stop
        rows, _ = parse_archive(raw, checksum, key, observed, symbol=target.symbol)
        if len(rows) != len(times) or any(row['open_ms'] != t for row, t in zip(rows, times)):
            raise ValueError(f'TRIAL_INCOMPLETE_SERIES first_ms={times.start} '
                             f'last_ms={times[-1]} expected={len(times)} actual={len(rows)}')
        with target.writer():
            target.import_archive(raw, checksum, key, observed_ms=observed)
        return seal(raw)

    eth = warehouse('isolation')
    btc = warehouse('isolation', 'BTCUSDT')
    eth_input = publisher('month')
    btc_input = publisher('btc', 'BTCUSDT', '2024-02-01')
    isolation = {}

    def accept():
        ingest(btc, btc_input)
        isolation['before'] = tree_hash(btc.root, exclude_btc_namespace=True)
        pin = ingest(eth, eth_input)
        _, _, _, times = eth_input
        expected = hashlib.sha256()
        actual = hashlib.sha256()
        for i, opened in enumerate(times):
            p = i % 11 + 1
            expected.update(f'{opened},{p},{p+1},{p},{p},3\n'.encode())
        for day in range(times.start, times.stop, 1440 * MINUTE):
            for row in eth._existing(day):
                fields = ('open_ms', 'o', 'h', 'l', 'c', 'v')
                actual.update((','.join(str(row[field]) for field in fields) + '\n').encode())
        require(actual.digest() == expected.digest(), 'ETH candle readback hash differs')
        require(pin == seal(eth.path(f'raw/{pin}.zip').read_bytes()), 'ETH ZIP readback hash differs')
        return f'{len(times)} ETH minutes; candles SHA-256 {actual.hexdigest()}; ZIP SHA-256 {pin}'

    def refuse_input(label, reason, fixture):
        target = warehouse(label)
        parent = target.base_root
        expect_refusal(lambda: ingest(target, fixture), reason)
        require(not parent.exists(), 'refusal created warehouse paths')
        return reason + '; warehouse absent'

    def wrong_checksum():
        fixture = publisher('wrong', period='2024-02-01')
        fixture[2].write_text(f'{"0"*64}  {fixture[1].name}\n', encoding='ascii')
        return refuse_input('wrong', 'PUBLISHER_CHECKSUM_MISMATCH', fixture)

    def gap(label, missing):
        fixture = publisher(label, period='2024-02-01', missing=missing)
        times = fixture[3]
        reason = (f'TRIAL_INCOMPLETE_SERIES first_ms={times.start} last_ms={times[-1]} '
                  f'expected={len(times)} actual={len(times)-1}')
        return refuse_input(label, reason, fixture)

    def missing_checksum():
        fixture = publisher('no-manifest', period='2024-02-01')
        fixture[2].unlink()
        return refuse_input('no-manifest', 'TRIAL_CHECKSUM_MISSING', fixture)

    def rewrite():
        require(eth.root.is_dir(), 'accepted ETH fixture absent')
        before = tree_hash(eth.root)
        expect_refusal(lambda: ingest(eth, eth_input), 'TRIAL_RANGE_ALREADY_INGESTED')
        require(tree_hash(eth.root) == before, 'rewrite modified ETH files')
        return 'TRIAL_RANGE_ALREADY_INGESTED; ETH tree unchanged'

    def holdout():
        require(HOLDOUT_START_MS == 1795392000000, 'unexpected Holdout')
        target = warehouse('holdout')
        ingest(target, publisher('last-pre-holdout', period='2026-11-22'))
        start = HOLDOUT_START_MS - MINUTE
        with patch.object(target, '_existing', wraps=target._existing) as shard_read:
            rows = target.query('1m', start, HOLDOUT_START_MS, cutoff_ms=HOLDOUT_START_MS)
            require(len(rows) == 1 and rows[0]['open_ms'] == start, 'exact-end read failed')
            shard_read.reset_mock()
            expect_refusal(lambda: target.query('1m', start, HOLDOUT_START_MS + MINUTE,
                                                cutoff_ms=HOLDOUT_START_MS),
                           'QUERY_BOUND_OR_FUTURE')
            require(not shard_read.called, 'crossing read reached shard storage')
        return 'end=1795392000000 allowed; later end refused whole by warehouse query at configured cutoff; writes after Holdout untested'

    def isolated():
        before = isolation.get('before')
        require(before is not None and eth.root.is_dir(), 'BTC/ETH fixtures absent')
        require(tree_hash(btc.root, exclude_btc_namespace=True) == before, 'BTC tree changed')
        return f'populated BTC tree unchanged; SHA-256 {before}; by-symbol excluded'

    def existing():
        target = warehouse('existing')
        target.root.mkdir(parents=True)
        sentinel = target.root / 'sentinel'
        sentinel.write_bytes(b'unmanaged synthetic trial sentinel')
        before = tree_hash(target.base_root)
        expect_refusal(lambda: ingest(target, eth_input), 'TRIAL_DIRECTORY_EXISTS')
        require(tree_hash(target.base_root) == before and list(target.root.iterdir()) == [sentinel],
                'sentinel or file census changed')
        sentinel.unlink()
        expect_refusal(lambda: ingest(target, eth_input), 'TRIAL_DIRECTORY_EXISTS')
        require(not list(target.root.iterdir()), 'empty destination changed')
        return 'TRIAL_DIRECTORY_EXISTS; populated and empty destinations refused unchanged'

    cases = [
        ('A', accept), ('B', wrong_checksum), ('C-middle', lambda: gap('middle', 720)),
        ('C-tail', lambda: gap('tail', 1439)), ('D', missing_checksum),
        ('E', rewrite), ('F', holdout), ('G', isolated), ('H', existing),
    ]
    results = []
    for name, case in cases:
        try:
            details = case()
        except Exception as exc:
            results.append((name, 'FAIL', f'{type(exc).__name__}: {exc}'))
        else:
            results.append((name, 'PASS', details))
    return results


def main():
    os.environ['BINANCE_LIVE_TEST'] = '0'
    for name in list(os.environ):
        if name.upper().startswith('AQL_'):
            del os.environ[name]
    attempts = []

    def no_sockets(event, args):
        if event.startswith('socket.'):
            attempts.append(event)
            raise RuntimeError(f'offline trial denied {event}')

    sys.addaudithook(no_sockets)
    sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
    rows = []
    try:
        sha = subprocess.check_output(
            ['git', '--no-optional-locks', 'rev-parse', 'HEAD'], cwd=ROOT, text=True
        ).strip()
        temp = Path(os.environ.get('TEMP') or os.environ.get('TMP') or '/tmp').resolve()
        require(not temp.is_relative_to(ROOT), 'configured temporary directory is inside checkout')
        with TemporaryDirectory(prefix='aql-synthetic-warehouse-', dir=temp) as directory:
            print(f'Commit {sha} | Python {sys.version.split()[0]} | BINANCE_LIVE_TEST=0 | AQL_* unset')
            print(f'Temp {directory} | Offline guard: Python socket audit hook, no OS network block')
            rows = run_cases(Path(directory))
    except Exception as exc:
        rows.append(('SETUP', 'FAIL', f'{type(exc).__name__}: {exc}'))
    rows.append(('Offline', 'FAIL' if attempts else 'PASS', ', '.join(attempts) or 'no socket calls'))
    print('Case | Result | Detail')
    for row in rows:
        print(' | '.join(row))
    return int(any(result != 'PASS' for _, result, _ in rows))


if __name__ == '__main__':
    raise SystemExit(main())
