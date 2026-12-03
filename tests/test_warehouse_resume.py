"""Process death and transfer interruption using generated archives only."""

import os
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from aql.warehouse import commit
from aql.warehouse.engine import DAY
from aql.warehouse.runner import run
from aql.warehouse.source import VisionHTTP
from aql.warehouse.storage import seal
from tests.test_warehouse import AUTH, START, Response, fixture, warehouse

NOW = START + 61 * DAY


def fixed_archive(start, key):
    raw, _ = fixture(start, key, count=1441)
    result = BytesIO()
    with ZipFile(BytesIO(raw)) as original, ZipFile(result, 'w') as stable:
        member, = original.infolist()
        member.date_time = (2024, 1, 1, 0, 0, 0)
        stable.writestr(member, original.read(member))
    raw = result.getvalue()
    return raw, f"{seal(raw)}  {key.rsplit('/', 1)[1]}\n".encode()


class FakeFetcher:
    authority = AUTH

    def __init__(self, symbol):
        self.symbol = symbol
        self.keys = [f'data/spot/monthly/klines/{symbol}/1m/{symbol}-1m-2024-{m}.zip'
                     for m in ('01', '02')]
        self.starts = [START, START + 31 * DAY]
        self.payloads = {key: fixed_archive(start, key)
                         for start, key in zip(self.starts, self.keys)}
        self.requested = []

    def discover(self, *, now_ms):
        return [dict(key=key, size=len(self.payloads[key][0]), start_ms=start, end_ms=end)
                for key, start, end in zip(self.keys, self.starts, [self.starts[1], NOW-DAY])]

    def acquire(self, target, key, *, expected_size):
        self.requested.append(key)
        raw, checksum = self.payloads[key]
        return target.write_once(f'raw/{seal(raw)}.zip', raw), checksum


def verified_bytes(target):
    return {p.relative_to(target.root).as_posix(): seal(p.read_bytes())
            for pattern in ('raw/*.zip', 'raw/*.CHECKSUM', 'bars/*.sqlite',
                            'catalog/' + '[0-9a-f]' * 64 + '.json')
            for p in target.root.glob(pattern)}


def crash_worker(root, symbol, stage, resilient):
    source = FakeFetcher(symbol)
    target = warehouse(root, symbol=symbol)
    def progress(event):
        if stage == 'checkpoint' and event['event'] == 'ARCHIVE_IMPORTED':
            os._exit(73)

    if stage == 'mid-ingest':
        replace = commit.durable_replace
        def interrupted(source, target):
            replace(source, target)
            if target.name == '2024-02-01.sqlite':
                os._exit(73)
        commit.durable_replace = interrupted
    if stage == 'downloaded':
        ingest = target.import_archive
        def interrupted(raw, checksum, key, **options):
            if key == source.keys[1]:
                os._exit(73)
            return ingest(raw, checksum, key, **options)
        target.import_archive = interrupted

    run(target, source, now_ms=NOW, trial=True,
        progress=progress, continue_on_source_error=resilient)


@pytest.mark.parametrize(('symbol', 'stage', 'resilient'), [
    ('BTCUSDT', 'checkpoint', False),
    ('BTCUSDT', 'downloaded', False),
    ('ETHUSDT', 'mid-ingest', True),
])
def test_resume_after_process_death(tmp_path, symbol, stage, resilient):
    root = tmp_path / 'interrupted'
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["crash_worker"]('
         'sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "True")',
         str(Path(__file__).resolve()), str(root), symbol, stage, str(resilient)],
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(
            [str(Path(__file__).resolve().parent), *sys.path])),
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 73, result.stderr
    interrupted = warehouse(root, symbol=symbol)
    if stage == 'mid-ingest':
        with pytest.raises(ValueError, match='REGISTRY_UNCOMMITTED_OR_MISSING_ROWS'):
            interrupted.report()
    before = verified_bytes(interrupted)
    fetcher = FakeFetcher(symbol)
    recovered = run(interrupted, fetcher, now_ms=NOW, trial=True,
                    continue_on_source_error=resilient)
    assert fetcher.requested == ([] if stage == 'mid-ingest' else fetcher.keys[1:])
    after = verified_bytes(interrupted)
    assert all(after[name] == digest for name, digest in before.items())

    clean = warehouse(tmp_path / 'uninterrupted', symbol=symbol)
    uninterrupted = run(clean, FakeFetcher(symbol), now_ms=NOW,
                      continue_on_source_error=resilient)
    assert after == verified_bytes(clean)
    assert recovered['one_minute_rows'] == uninterrupted['one_minute_rows']
    assert recovered['internal_gaps'] == uninterrupted['internal_gaps']
    assert recovered['internal_gaps'] and not recovered['full_history_verified']
    assert interrupted.path('catalog/backfill-progress.json').is_file()


def test_backfill_discards_short_download_before_refetch(tmp_path):
    source = FakeFetcher('BTCUSDT')
    key = source.keys[0]
    raw, checksum = source.payloads[key]
    requests = []

    def opener(request, timeout):
        if request.full_url.endswith('.CHECKSUM'):
            return Response(checksum)
        requests.append(dict(request.header_items()))
        if len(requests) == 1:
            return Response(raw, fail_after=200)
        return Response(raw)

    vision = VisionHTTP(authority=AUTH, opener=opener)
    vision.discover = source.discover
    target = warehouse(tmp_path / 'trial')
    first = run(target, vision, now_ms=NOW, archive_limit=1, trial=True)
    assert first['failures']
    assert target.path(f'raw/{seal(raw)}.part').stat().st_size == 200
    assert not target.path(f'catalog/{seal(raw)}.json').exists()
    target.path(f'raw/{seal(raw)}.zip').write_bytes(raw[:200])
    target.path(f'raw/{seal(checksum)}.CHECKSUM').write_bytes(b'incomplete checksum')
    resumed = run(target, vision, now_ms=NOW, archive_limit=1, trial=True)
    assert not resumed['failures']
    assert requests == [{}, {}]
    assert target.path(f'raw/{seal(raw)}.zip').read_bytes() == raw
    assert target.path(f'raw/{seal(checksum)}.CHECKSUM').read_bytes() == checksum
    assert not target.path(f'raw/{seal(raw)}.part').exists()


@pytest.mark.parametrize(('corrupt', 'error'), [
    (False, 'BACKFILL_TRIAL_PROGRESS_REQUIRED'), (True, 'BACKFILL_PROGRESS_INVALID'),
])
def test_trial_refuses_unmanaged_or_corrupted_progress(tmp_path, corrupt, error):
    target = warehouse(tmp_path / 'trial')
    if corrupt:
        with target.writer():
            target.path('catalog/backfill-progress.json').write_bytes(b'truncated')
    else:
        target.root.mkdir()
    def files():
        return {p.relative_to(target.root): p.read_bytes()
                for p in target.root.rglob('*') if p.is_file()}
    before = files()
    fetcher = FakeFetcher('BTCUSDT')
    fetcher.discover = lambda **_: pytest.fail('discovery before progress validation')
    with pytest.raises(ValueError, match=error):
        run(target, fetcher, now_ms=NOW, trial=True)
    assert files() == before
