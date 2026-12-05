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
from tests.test_warehouse import AUTH, KEY, START, Response, fixture, warehouse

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
def test_resume_after_process_death(tmp_path, monkeypatch, symbol, stage, resilient):
    root = tmp_path / 'interrupted'
    repo = Path(__file__).resolve().parents[1]
    # The full suite adds pinned historical trees to its own sys.path.
    # The crash worker must import the checkout under test.
    historical = tmp_path / 'historical'
    (historical / 'aql').mkdir(parents=True)
    (historical / 'aql' / '__init__.py').write_text(
        "raise AssertionError('crash worker imported the historical tree')\n", encoding='utf-8')
    monkeypatch.syspath_prepend(str(historical))
    worker_paths = [str(repo / 'src'), str(repo)]
    if inherited := os.environ.get('PYTHONPATH'):
        worker_paths.append(inherited)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["crash_worker"]('
         'sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "True")',
         str(Path(__file__).resolve()), str(root), symbol, stage, str(resilient)],
        cwd=repo,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(worker_paths)),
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


@pytest.mark.parametrize('symbol', ['BTCUSDT', 'ETHUSDT'])
def test_restart_after_trial_bootstrap_before_progress(tmp_path, monkeypatch, symbol):
    from aql.warehouse import resume

    target = warehouse(tmp_path / 'trial', symbol=symbol)
    def interrupted(*args, **kwargs):
        raise OSError('fixture stopped before first progress write')

    with monkeypatch.context() as patch:
        patch.setattr(resume, 'atomic_state', interrupted)
        with pytest.raises(OSError, match='stopped before first progress'):
            run(target, FakeFetcher(symbol), now_ms=NOW, trial=True)
    assert target.root.is_dir()
    assert not target.path(resume.PROGRESS).exists()
    assert resume.bootstrap_paths(target)[0].exists()
    assert not run(target, FakeFetcher(symbol), now_ms=NOW, trial=True, archive_limit=1)['failures']
    assert target.path(resume.PROGRESS).is_file()
    assert not resume.bootstrap_paths(target)[0].exists()


def test_bootstrap_marker_does_not_adopt_other_contents(tmp_path):
    from aql.warehouse import resume

    target = warehouse(tmp_path / 'trial')
    marker, body = resume.bootstrap_paths(target)
    resume.prepare_bootstrap(marker, body)
    target.root.mkdir()
    unrelated = target.root / 'unmanaged'
    unrelated.write_bytes(b'fixture')
    with pytest.raises(ValueError, match='BACKFILL_TRIAL_PROGRESS_REQUIRED'):
        run(target, FakeFetcher('BTCUSDT'), now_ms=NOW, trial=True)
    assert list(target.root.iterdir()) == [unrelated]
    assert unrelated.read_bytes() == b'fixture'


def test_complete_unreceipted_zip_is_reused(tmp_path, monkeypatch):
    source = FakeFetcher('BTCUSDT')
    raw, checksum = source.payloads[source.keys[0]]
    requests = []

    def opener(request, timeout):
        requests.append(request.full_url)
        return Response(checksum if request.full_url.endswith('.CHECKSUM') else raw)

    vision = VisionHTTP(authority=AUTH, opener=opener)
    vision.discover = source.discover
    root = tmp_path / 'trial'
    target = warehouse(root)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(target, 'import_archive', interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(target, vision, now_ms=NOW, trial=True, archive_limit=1)
    archive = target.path(f'raw/{seal(raw)}.zip')
    stat = archive.stat()
    assert not target.path(f'catalog/{seal(raw)}.json').exists()
    target = warehouse(root)
    assert not run(target, vision, now_ms=NOW, trial=True, archive_limit=1)['failures']
    assert len(requests) == 3 and requests[0] == requests[2]
    assert archive.read_bytes() == raw
    assert archive.stat().st_mtime_ns == stat.st_mtime_ns
    assert archive.stat().st_ino == stat.st_ino
    assert target.path(f'catalog/{seal(raw)}.json').is_file()


@pytest.mark.parametrize('resilient', [False, True])
def test_publication_error_stops_without_quarantine_or_registry_sync(tmp_path, monkeypatch, resilient):
    target = warehouse(tmp_path / 'trial')
    replace = commit.durable_replace

    def interrupted(source, path):
        if path.name == '2024-01-02.sqlite':
            from aql.warehouse.registry import snapshot
            with pytest.raises(ValueError, match='REGISTRY_UNCOMMITTED_OR_MISSING_ROWS'):
                snapshot(target, synchronize=True)
            raise OSError('fixture publication failure')
        return replace(source, path)

    with monkeypatch.context() as patch:
        patch.setattr(commit, 'durable_replace', interrupted)
        with pytest.raises(ValueError, match='ARCHIVE_COMMIT_RECOVERY_REQUIRED'):
            run(target, FakeFetcher('BTCUSDT'), now_ms=NOW, trial=True,
                continue_on_source_error=resilient)
    assert target.path(commit.INTENT).exists()
    assert not list(target.path('quarantine').iterdir())
    assert not target.path('catalog/registry').exists()
    assert not list(target.path('receipts').iterdir())
    restarted = FakeFetcher('BTCUSDT')
    assert not run(target, restarted, now_ms=NOW, trial=True,
                   continue_on_source_error=resilient)['failures']
    assert restarted.requested == restarted.keys[1:]
    assert not target.path(commit.INTENT).exists()


@pytest.mark.parametrize('resilient', [False, True])
def test_checksum_valid_zip_with_conflicting_listing_size_is_preserved(tmp_path, resilient):
    source = FakeFetcher('BTCUSDT')
    key = source.keys[0]
    raw, checksum = source.payloads[key]
    target = warehouse(tmp_path / 'resume')
    with target.writer():
        retained = target.write_once(f'raw/{seal(raw)}.zip', raw)
    before = retained.stat()

    def opener(request, timeout):
        assert request.full_url.endswith('.CHECKSUM'), 'verified ZIP must not be fetched'
        return Response(checksum)

    vision = VisionHTTP(authority=AUTH, opener=opener)
    item = {**source.discover(now_ms=NOW)[0], 'size': len(raw) + 1}
    vision.discover = lambda **_: [item]
    result = run(target, vision, now_ms=NOW, continue_on_source_error=resilient)

    assert [failure['reason'] for failure in result['failures']] == ['RETAINED_RAW_SIZE_CONFLICT']
    assert result['one_minute_rows'] == 0
    assert not target.path(f'catalog/{seal(raw)}.json').exists()
    assert retained.read_bytes() == raw
    after = retained.stat()
    assert (after.st_mtime_ns, after.st_ino) == (before.st_mtime_ns, before.st_ino)


@pytest.mark.parametrize(('problem', 'error'), [
    ('other-symbol', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('intent', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('progress', 'BACKFILL_PROGRESS_INVALID'),
    ('scratch', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('marker', 'BACKFILL_BOOTSTRAP_INVALID'),
    ('raw', 'REGISTRY_ORIGINAL_DIGEST'),
    ('checksum', 'REGISTRY_ORIGINAL_DIGEST'),
    ('receipt', 'SOURCE_CATALOG_INTEGRITY'),
    ('foreign', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('orphan-zip', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('orphan-checksum', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('orphan-bars', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('orphan-receipt', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('orphan-catalog', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('registry-missing', 'REGISTRY_COMMITTED_EVIDENCE_PENDING_SYNC'),
    ('registry-extra', 'REGISTRY_MISSING_LINEAGE'),
    ('holdout', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
    ('empty', 'BACKFILL_TRIAL_PROGRESS_REQUIRED'),
])
def test_legacy_eth_adoption_refuses_without_writes(tmp_path, problem, error):
    from aql.warehouse.resume import PROGRESS, backfill_writer, bootstrap_paths
    from aql.warehouse.runner import catalog_index
    from aql.warehouse.storage import canonical

    root = tmp_path / 'warehouse'
    with warehouse(root).writer():
        pass
    symbol = 'SOLUSDT' if problem == 'other-symbol' else 'ETHUSDT'
    target = warehouse(root, symbol=symbol)
    key = KEY.replace('BTCUSDT', symbol)
    with target.writer():
        if problem != 'empty':
            raw, checksum = fixture(key=key)
            target.import_archive(raw, checksum, key, observed_ms=START+DAY)
    source_catalog = next(target.path('catalog').glob('[0-9a-f]' * 64 + '.json'), None)
    marker, _ = bootstrap_paths(target)
    if problem in {'intent', 'progress', 'scratch', 'marker', 'foreign'}:
        paths = {'intent': target.path(commit.INTENT), 'progress': target.path(PROGRESS),
                 'scratch': target.path(PROGRESS+'.tmp'), 'marker': marker,
                 'foreign': target.path('raw/unknown.zip')}
        paths[problem].write_bytes(b'synthetic invalid evidence')
    elif problem in {'orphan-zip', 'orphan-checksum', 'orphan-bars', 'orphan-receipt', 'orphan-catalog'}:
        orphan = canonical(dict(schema='synthetic-unexplained'))
        pin = seal(orphan)
        relative = {
            'orphan-zip': f'raw/{pin}.zip',
            'orphan-checksum': f'raw/{pin}.CHECKSUM',
            'orphan-bars': 'bars/2024-02-01.sqlite',
            'orphan-receipt': f'receipts/{pin}.json',
            'orphan-catalog': f'catalog/{pin}.json',
        }[problem]
        if problem == 'orphan-bars':
            orphan = next(target.path('bars').glob('*.sqlite')).read_bytes()
        target.path(relative).write_bytes(orphan)
    elif problem in {'raw', 'checksum'}:
        suffix = '*.zip' if problem == 'raw' else '*.CHECKSUM'
        next(target.path('raw').glob(suffix)).write_bytes(b'altered')
    elif problem == 'receipt':
        source_catalog.write_bytes(b'{"schema":"aql.research.warehouse-source.v1"}')
    elif problem == 'registry-missing':
        for evidence in target.path('catalog/registry').glob('*.json'):
            evidence.unlink()
    elif problem == 'registry-extra':
        with target.writer():
            extra = target.document('quarantine', dict(key=key, reason='synthetic'))
            target.rebuild_registry()
        extra.unlink()
    elif problem == 'holdout':
        import json

        receipt = json.loads(source_catalog.read_bytes())
        receipt['key'] = key.replace('2024-01-01', '2026-11-23')
        receipt.pop('receipt_sha256')
        receipt['receipt_sha256'] = seal(canonical(receipt))
        source_catalog.write_bytes(canonical(receipt))

    # Include both lock files and the external bootstrap marker in the inventory.
    def hashes():
        return {path: seal(path.read_bytes()) for path in tmp_path.rglob('*') if path.is_file()}

    before = hashes()
    with pytest.raises(ValueError, match=error):
        with backfill_writer(target, catalog_index, trial=True, adopt_legacy_eth=True):
            pytest.fail('ineligible warehouse was adopted')
    assert hashes() == before


def test_legacy_eth_adoption_rechecks_quarantine_after_preflight(tmp_path):
    from aql.warehouse.resume import PROGRESS, backfill_writer
    from aql.warehouse.runner import catalog_index
    from aql.warehouse.storage import canonical
    from tools import warehouse_nine as nine

    root = tmp_path / 'DataWarehouse'
    with warehouse(root).writer():
        pass
    store = warehouse(root, symbol='ETHUSDT')
    key = KEY.replace('BTCUSDT', store.symbol)
    raw, checksum = fixture(key=key)
    with store.writer():
        store.import_archive(raw, checksum, key, observed_ms=START+DAY)
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(canonical(nine.AUTHORITY))
    assert nine.check_prerequisites(tmp_path, 'trial', factory=warehouse,
                                    free_space=lambda _: 2 * nine.RESERVE_BYTES) == nine.AUTHORITY

    # Simulate an independent writer completing after the outer preflight.
    with store.writer():
        store.document('quarantine', dict(key=key, reason='SOURCE_BAR_CONFLICT'))
        store.rebuild_registry()
    before = {p: seal(p.read_bytes()) for p in tmp_path.rglob('*') if p.is_file()}
    with pytest.raises(ValueError, match='BACKFILL_TRIAL_PROGRESS_REQUIRED'):
        with backfill_writer(store, catalog_index, trial=True, adopt_legacy_eth=True,
                             admission_check=nine.guard_existing):
            pytest.fail('accepted a new integrity rejection')
    assert not store.path(PROGRESS).exists()
    assert {p: seal(p.read_bytes()) for p in tmp_path.rglob('*') if p.is_file()} == before
