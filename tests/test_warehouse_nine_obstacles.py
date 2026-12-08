"""Exercise the production Nine policy using only locally generated archives."""

import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError

import pytest

from aql.warehouse import gap_registry
from aql.warehouse.commit import INTENT
from aql.warehouse.resume import acquire_archive
from aql.warehouse.source import VisionHTTP
from aql.warehouse.storage import seal
from tests.test_warehouse import DAY, KEY, START, fixture, warehouse
from tests.test_warehouse_eth_inflight_anomaly import december as december_source, eth_archives, inflight, SEPTEMBER
from tests.test_warehouse_nine import setup
from tools import warehouse_nine as nine


@pytest.fixture
def december(tmp_path, monkeypatch):
    return december_source.__wrapped__(tmp_path / 'DataWarehouse', monkeypatch)


@pytest.fixture
def lane(tmp_path, setup):
    root, _ = setup
    calls, unavailable = [], {}

    class Source:
        authority = nine.AUTHORITY

        def __init__(self, symbol):
            self.symbol = symbol
            self.key = KEY.replace('BTCUSDT', symbol)
            self.raw, self.checksum = fixture(key=self.key, count=8, missing=(3,))

        def discover(self, **_):
            return [dict(key=self.key, start_ms=START, end_ms=START+DAY, size=len(self.raw))]

        def acquire(self, store, key, *, expected_size):
            calls.append(self.symbol)
            outcomes = unavailable.get(self.symbol, [])
            if outcomes:
                error = outcomes.pop(0)
                if error:
                    raise error
            return store.write_once(f'raw/{seal(self.raw)}.zip', self.raw), self.checksum

    def execute(mode, *symbols):
        reports = tmp_path / 'reports'
        return nine.execute(tmp_path, mode=mode, symbols=symbols, factory=warehouse,
                            source_factory=lambda *, authority, symbol: Source(symbol),
                            free_space=lambda _: 2*nine.RESERVE_BYTES, now_ms=START+DAY,
                            operations=nine.NineOperations(reports, lambda _: None))

    return root, calls, unavailable, execute


def unavailable_archive():
    return HTTPError('https://data.binance.vision', 404, 'synthetic unavailable archive', {}, None)


def test_http_404_is_pending_then_closes_without_quarantine(lane):
    root, calls, unavailable, execute = lane
    unavailable['ETHUSDT'] = [unavailable_archive(), unavailable_archive()]
    result = execute('trial')
    assert calls == ['ETHUSDT'] * 2
    assert result['status'] == 'PARTIAL - NOT FULLY ACQUIRED'
    store = warehouse(root, symbol='ETHUSDT')
    ledger = gap_registry.read(store)
    assert ledger['status'] == 'PARTIAL'
    assert ledger['gaps'][0]['status'] == 'ACQUISITION_PENDING'
    assert ledger['missing_candles'] == 0
    assert nine.quarantine_census(store)['quarantine_records'] == 0
    report_dir = root.parent / 'reports' / 'warehouse-nine-obstacles'
    history = {path.name: path.read_bytes() for path in report_dir.glob('*.json')}
    assert execute('trial')['status'] == 'PASS'
    assert all((report_dir / path).read_bytes() == raw for path, raw in history.items())
    assert any(json.loads(path.read_bytes())['body']['status'] == 'RESOLVED'
               for path in report_dir.glob('*.json'))
    assert gap_registry.read(store)['rows'] == 7


def test_timeout_retries_bounded_then_revisit(lane):
    _, calls, unavailable, execute = lane
    unavailable['ETHUSDT'] = [TimeoutError()] * 3
    assert execute('trial')['status'] == 'PASS'
    assert calls == ['ETHUSDT'] * 4


def test_forged_obstacle_fails_current_ledger(lane):
    root, _, unavailable, execute = lane
    unavailable['ETHUSDT'] = [unavailable_archive(), unavailable_archive()]
    execute('trial')
    store = warehouse(root, symbol='ETHUSDT')
    pin, = gap_registry.read(store)['acquisition']['source_obstacles'].values()
    file = root.parent / 'reports' / 'warehouse-nine-obstacles' / f'{pin}.json'
    file.write_bytes(file.read_bytes() + b' ')
    with pytest.raises(ValueError, match='NINE_OBSTACLE_HASH_MISMATCH'):
        gap_registry.read(store)
    assert execute('trial')['status'] == 'STOP'


def test_eth_pending_prevents_other_coins_and_full_marker(lane):
    root, calls, unavailable, execute = lane
    execute('trial')
    # A new synthetic market date would require another source; fail discovery
    # via an unavailable archive in a separate backfill invocation below.
    with pytest.raises(ValueError, match='ETH_FULL_HISTORY_REQUIRED'):
        execute('continue', 'BNBUSDT')
    assert calls == ['ETHUSDT']
    assert not (root.parent / 'reports' / 'warehouse-nine-eth-gap-acquisition.json').exists()


def test_local_pending_parks_and_leaves_next_coin_available(lane):
    root, calls, _, execute = lane
    execute('trial')
    execute('backfill', 'ETHUSDT')
    store = warehouse(root, symbol='BNBUSDT')
    with store.writer():
        store.path(INTENT).write_bytes(b'synthetic blocked state')
    result = execute('continue', 'BNBUSDT', 'XRPUSDT')
    assert result['status'] == 'PARTIAL - NOT FULLY ACQUIRED'
    assert [item['status'] for item in result['symbol_reports']] == ['PARKED', 'ACQUIRED_WITH_GAPS']
    assert calls == ['ETHUSDT', 'XRPUSDT']
    assert store.path(INTENT).read_bytes() == b'synthetic blocked state'


@pytest.mark.parametrize('content', [None, b'synthetic corrupt bytes'])
def test_checksum_404_with_orphan_stops_without_reading_zip(tmp_path, monkeypatch, content):
    store = warehouse(tmp_path)
    raw, _ = fixture(count=4)
    pin = seal(raw)

    class OfflineVision(VisionHTTP):
        def open(self, url, headers=None):
            assert url.endswith('.CHECKSUM')
            raise unavailable_archive()

    with store.writer():
        path = store.write_once(f'raw/{pin}.zip', raw if content is None else content)
        before = seal(path.read_bytes())
        read_bytes = Path.read_bytes

        def read(candidate):
            assert candidate != path
            return read_bytes(candidate)

        with monkeypatch.context() as patch:
            patch.setattr(Path, 'read_bytes', read)
            with pytest.raises(ValueError, match='NINE_UNBOUND_RETAINED_RAW_CUSTODY'):
                acquire_archive(OfflineVision(authority=nine.AUTHORITY), store,
                                dict(key=KEY, size=len(raw)), nine_index={})
        assert seal(path.read_bytes()) == before


@pytest.mark.parametrize('kind', ['zip', 'checksum', 'healthy', 'part'])
def test_nine_retained_objects_checked_before_restart_cleanup(tmp_path, kind):
    store = warehouse(tmp_path)
    raw, check = fixture(count=4)
    pin = seal(raw)
    source = VisionHTTP(authority=nine.AUTHORITY)
    source.checksums[KEY] = check
    with store.writer():
        target = store.write_once(f'raw/{pin}.zip', b'wrong' if kind == 'zip' else raw)
        check_path = store.write_once(f'raw/{seal(check)}.CHECKSUM', b'wrong' if kind == 'checksum' else check)
        if kind == 'part':
            store.write_once(f'raw/{pin}.part', b'partial')
        before = (seal(target.read_bytes()), seal(check_path.read_bytes()))
        if kind in {'zip', 'checksum'}:
            reason = 'RAW' if kind == 'zip' else 'CHECKSUM'
            with pytest.raises(ValueError, match=f'NINE_RETAINED_{reason}_INTEGRITY_MISMATCH'):
                acquire_archive(source, store, dict(key=KEY, size=len(raw)), nine_index={})
        else:
            assert acquire_archive(source, store, dict(key=KEY, size=len(raw)), nine_index={}) == (target, check)
            assert not store.path(f'raw/{pin}.part').exists()
        assert (seal(target.read_bytes()), seal(check_path.read_bytes())) == before


@pytest.fixture
def recovery_checkout(tmp_path, monkeypatch):
    root = tmp_path / 'checkout'
    root.mkdir()

    def git(*args):
        return subprocess.run(['git', *args], cwd=root, check=True,
                              capture_output=True, text=True).stdout.strip()

    git('init', '-q')
    git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
        'commit', '--allow-empty', '-qm', 'Synthetic recovery checkout')
    monkeypatch.setattr(nine, 'REPOSITORY_ROOT', root)
    return root, git('rev-parse', 'HEAD')


def test_recover_named_eth_intent_and_refuse_replay(inflight, recovery_checkout):
    store, _ = inflight
    atlas = store.base_root.parent
    private = atlas / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(nine.canonical(nine.AUTHORITY))
    intent = store.path(INTENT)
    pin = seal(intent.read_bytes())
    _, expected_head = recovery_checkout
    for key, digest in [(SEPTEMBER, '0'*64), (SEPTEMBER.replace('2017-09', '2017-10'), pin)]:
        with pytest.raises(ValueError, match='NINE_RECOVER_INTENT_IDENTITY'):
            nine.recover(atlas, symbol='ETHUSDT', key=key, expected_digest=digest, expected_head=expected_head, confirmed=True, factory=warehouse)
    assert seal(intent.read_bytes()) == pin
    before = {path.name: seal(path.read_bytes()) for path in store.path('bars').glob('*.sqlite')}
    assert nine.recover(atlas, symbol='ETHUSDT', key=SEPTEMBER, expected_digest=pin, expected_head=expected_head,
                        confirmed=True, factory=warehouse) > 0
    assert {path.name: seal(path.read_bytes()) for path in store.path('bars').glob('*.sqlite')} == before
    with pytest.raises(ValueError, match='NINE_RECOVER_NAMED_INTENT_REQUIRED'):
        nine.recover(atlas, symbol='ETHUSDT', key=SEPTEMBER, expected_digest=pin, expected_head=expected_head,
                     confirmed=True, factory=warehouse)


def test_no_orphan_checksum_404_defers_with_real_source_boundary(tmp_path):
    store = warehouse(tmp_path)
    source = VisionHTTP(authority=nine.AUTHORITY, opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(
        unavailable_archive()))
    with store.writer():
        with pytest.raises(HTTPError, match='404'):
            acquire_archive(source, store, dict(key=KEY, size=1), nine_index={})


def test_global_custody_stop_prevents_next_coin(lane):
    _, calls, unavailable, execute = lane
    execute('trial')
    execute('backfill', 'ETHUSDT')
    unavailable['BNBUSDT'] = [ValueError('NINE_UNBOUND_RETAINED_RAW_CUSTODY')]
    result = execute('continue', 'BNBUSDT', 'XRPUSDT')
    assert result['status'] == 'STOP'
    assert result['reason'] == 'NINE_UNBOUND_RETAINED_RAW_CUSTODY'
    assert calls == ['ETHUSDT', 'BNBUSDT']


def test_real_quarantine_still_stops_eth(lane):
    root, calls, _, execute = lane
    store = warehouse(root, symbol='ETHUSDT')
    with store.writer():
        entry = store.document('quarantine', dict(reason='SYNTHETIC_INTEGRITY_FAILURE'))
    before = seal(entry.read_bytes())
    assert execute('trial')['reason'] == 'NINE_EXISTING_INTEGRITY'
    assert not calls and seal(entry.read_bytes()) == before


@pytest.mark.parametrize('failure', ['WAREHOUSE_WRITER_BUSY', 'WAREHOUSE_FREE_RESERVE',
                                    'NINE_SOURCE_SCOPE_REQUIRED', 'NINE_ARCHIVE_HOLDOUT'])
def test_shared_errors_stop_nine(lane, failure):
    _, calls, unavailable, execute = lane
    execute('trial')
    execute('backfill', 'ETHUSDT')
    unavailable['BNBUSDT'] = [ValueError(failure)]
    assert execute('continue', 'BNBUSDT', 'XRPUSDT')['reason'] == failure
    assert calls == ['ETHUSDT', 'BNBUSDT']


def test_stop_report_contains_chained_cause(lane, capsys):
    root, _, unavailable, execute = lane
    try:
        try:
            raise ValueError('REGISTRY_SOURCE_IDENTITY')
        except ValueError as inner:
            raise ValueError('REGISTRY_SNAPSHOT_PENDING_OR_CORRUPT') from inner
    except ValueError as outer:
        unavailable['ETHUSDT'] = [outer]
    result = execute('trial')
    assert result['status'] == 'STOP'
    directory = root.parent / 'reports' / 'warehouse-nine-obstacles'
    report = directory / (result['obstacle_sha256'] + '.json')
    assert seal(report.read_bytes()) == result['obstacle_sha256']
    chain = json.loads(report.read_bytes())['body']['error_chain']
    assert [error['message'] for error in chain] == ['REGISTRY_SNAPSHOT_PENDING_OR_CORRUPT', 'REGISTRY_SOURCE_IDENTITY']
    assert 'REGISTRY_SOURCE_IDENTITY' in capsys.readouterr().out
    assert not warehouse(root, symbol='ETHUSDT').path(gap_registry.POINTER).exists()


def test_obstacle_write_failure_prints_original_and_does_not_continue(lane, monkeypatch, capsys):
    _, calls, unavailable, execute = lane
    unavailable['ETHUSDT'] = [unavailable_archive()]

    def refuse(*args, **kwargs):
        raise OSError('synthetic full disk')

    monkeypatch.setattr(nine.NineOperations, 'save', refuse)
    result = execute('trial')
    assert result['status'] == 'STOP'
    assert result['reason'] == 'NINE_OBSTACLE_WRITE_FAILED'
    assert calls == ['ETHUSDT']
    assert 'HTTP 404' in capsys.readouterr().out


def test_real_shared_and_coin_lock_contention_stop(lane):
    root, calls, _, execute = lane
    execute('trial')
    execute('backfill', 'ETHUSDT')
    with nine.writer_lock(root):
        with pytest.raises(ValueError, match='WAREHOUSE_WRITER_BUSY'):
            execute('continue', 'BNBUSDT', 'XRPUSDT')
    assert calls == ['ETHUSDT']
    execute('continue', 'BNBUSDT')
    store = warehouse(root, symbol='BNBUSDT')
    local_lock = store.path('catalog/writer.lock')
    previous = (local_lock.stat().st_ino, local_lock.read_bytes())
    with nine._writer_lock(local_lock):
        assert execute('continue', 'BNBUSDT', 'XRPUSDT')['reason'] == 'WAREHOUSE_WRITER_BUSY'
    assert calls == ['ETHUSDT', 'BNBUSDT']
    assert (local_lock.stat().st_ino, local_lock.read_bytes()) == previous


def test_eth_open_full_obstacle_stops_entire_backfill(lane, monkeypatch):
    root, calls, unavailable, execute = lane
    execute('trial')
    original = nine.bounded_listing
    second_key = KEY.replace('BTCUSDT', 'ETHUSDT').replace('2024-01-01', '2023-12-31')

    def with_earlier_archive(source, cutoff, symbol):
        bounded = original(source, cutoff, symbol)
        discover = bounded.discover
        if symbol == 'ETHUSDT':
            bounded.discover = lambda **kwargs: [dict(key=second_key, start_ms=START-DAY,
                end_ms=START, size=1), *discover(**kwargs)]
        return bounded

    monkeypatch.setattr(nine, 'bounded_listing', with_earlier_archive)
    unavailable['ETHUSDT'] = [unavailable_archive(), unavailable_archive()]
    result = execute('backfill', 'ETHUSDT', 'BNBUSDT')
    assert result['status'] == 'PARTIAL - NOT FULLY ACQUIRED'
    assert calls == ['ETHUSDT'] * 3
    assert not (root.parent / 'reports' / 'warehouse-nine-eth-gap-acquisition.json').exists()
    assert not warehouse(root, symbol='BNBUSDT').root.exists()


def test_checksum_unavailable_with_committed_binding_preserves_evidence(tmp_path):
    from aql.warehouse.runner import catalog_index

    store = warehouse(tmp_path)
    raw, check = fixture(count=4)
    pin = seal(raw)
    def refuse(*_args, **_kwargs):
        raise unavailable_archive()

    source = VisionHTTP(authority=nine.AUTHORITY, opener=refuse)
    with store.writer():
        store.import_archive(raw, check, KEY, observed_ms=START+DAY)
        path = store.path(f'raw/{pin}.zip')
        with pytest.raises(HTTPError, match='404'):
            acquire_archive(source, store, dict(key=KEY, size=len(raw)), nine_index=catalog_index(store))
        assert seal(path.read_bytes()) == pin
        path.write_bytes(b'corrupt committed object')
        before = seal(path.read_bytes())
        source.checksums[KEY] = check
        with pytest.raises(ValueError, match='NINE_RETAINED_RAW_INTEGRITY_MISMATCH'):
            acquire_archive(source, store, dict(key=KEY, size=len(raw)), nine_index=catalog_index(store))
        assert seal(path.read_bytes()) == before


def test_checksum_metadata_binds_orphan_without_receipt(tmp_path):
    store = warehouse(tmp_path)
    raw, check = fixture(count=4)
    source = VisionHTTP(authority=nine.AUTHORITY, opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(
        unavailable_archive()))
    with store.writer():
        path = store.write_once(f'raw/{seal(raw)}.zip', raw)
        evidence = store.write_once(f'raw/{seal(check)}.CHECKSUM', check)
        before = seal(path.read_bytes()), seal(evidence.read_bytes())
        with pytest.raises(HTTPError, match='404'):
            acquire_archive(source, store, dict(key=KEY, size=len(raw)), nine_index={})
        assert (seal(path.read_bytes()), seal(evidence.read_bytes())) == before


def test_holdout_archive_is_refused_before_acquire(tmp_path, setup):
    root, _ = setup
    limit = gap_registry.HOLDOUT_START_MS
    key = KEY.replace('BTCUSDT', 'ETHUSDT').replace('2024-01-01', '2026-11-23')

    class LaterSource:
        symbol = 'ETHUSDT'
        authority = nine.AUTHORITY

        def discover(self, **_):
            return [dict(key=key, start_ms=limit, end_ms=limit+DAY, size=1)]

        def acquire(self, *args, **kwargs):
            pytest.fail('attempted Holdout payload acquisition')

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
                          source_factory=lambda **_: LaterSource(), now_ms=limit+DAY,
                          free_space=lambda _: 2*nine.RESERVE_BYTES,
                          operations=nine.NineOperations(tmp_path / 'reports', lambda _: None))
    assert result['reason'] == 'NINE_ELIGIBLE_LISTING_EMPTY'
    assert not warehouse(root, symbol='ETHUSDT').path(gap_registry.POINTER).exists()


def test_interruption_preserves_existing_verified_coin_and_never_passes(lane):
    root, calls, unavailable, execute = lane
    execute('trial')
    execute('backfill', 'ETHUSDT')
    unavailable['XRPUSDT'] = [KeyboardInterrupt()]
    report = execute('continue', 'BNBUSDT', 'XRPUSDT', 'SOLUSDT')
    assert report['status'] == 'STOP'
    assert [item['symbol'] for item in report['symbol_reports']] == ['BNBUSDT']
    assert gap_registry.read(warehouse(root, symbol='BNBUSDT'))['status'] == 'ACQUIRED_WITH_GAPS'
    assert calls == ['ETHUSDT', 'BNBUSDT', 'XRPUSDT']


def test_documented_anomaly_still_excludes_only_invalid_rows(tmp_path, setup, monkeypatch):
    from aql.warehouse import native_anomaly
    from tests.test_warehouse_native_anomaly import archive, pin_fixture
    from tests.test_warehouse_native_anomaly import END, KEY as anomaly_key, START as anomaly_start

    root, _ = setup
    raw, check = archive([
        (anomaly_start + index * 60_000, anomaly_start + (index + 1) * 60_000 - 1 - (index == 0), 2)
        for index in range(100)
    ])
    pin_fixture(monkeypatch, raw, check)

    class NativeFixture(VisionHTTP):
        def open(self, *args, **kwargs):
            pytest.fail('native anomaly fixture attempted external network')

        def publisher_pin(self, key):
            assert key == anomaly_key
            self.checksums[key] = check
            return seal(raw)

        def discover(self, **_):
            return [dict(key=anomaly_key, start_ms=anomaly_start, end_ms=END, size=len(raw))]

        def acquire(self, store, key, **_):
            return store.write_once(f'raw/{seal(raw)}.zip', raw), check

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
        source_factory=lambda **kw: NativeFixture(**kw), now_ms=END,
        free_space=lambda _: 2*nine.RESERVE_BYTES,
        operations=nine.NineOperations(tmp_path / 'reports', lambda _: None))
    store = warehouse(root, symbol='ETHUSDT')
    assert result['status'] == 'PASS_WITH_DOCUMENTED_ANOMALIES'
    assert native_anomaly.records(store)[0]['excluded_opens'] == [anomaly_start]
    ledger = gap_registry.read(store)
    assert ledger['first_open_ms'] == anomaly_start + 60_000 and ledger['rows'] == 99
    assert ledger['gaps'][0]['anomaly_id']


def test_recovery_refuses_other_incomplete_stage_without_writing(inflight, recovery_checkout, monkeypatch):
    from aql.warehouse import native_anomaly as native
    from tests.test_warehouse_native_anomaly import archive

    store, _ = inflight
    _, head = recovery_checkout
    atlas = store.base_root.parent
    private = atlas / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(nine.canonical(nine.AUTHORITY))
    later = SEPTEMBER.replace('2017-09', '2017-10')
    start, end = native.archive_window(later, symbol='ETHUSDT')
    raw, check = archive([(start, start+1, 2)], key=later)
    _, _, facts = native.inspect(raw, check, later, symbol='ETHUSDT',
                                 source_url=native.HOST+later, observed_ms=end)
    # Simulate the real detected-stage document existing when a separate
    # archive's producer was interrupted. No completion is written.
    stage = store.path(native.stage_path(later, 'detected'))
    stage.write_bytes(nine.canonical(facts))
    def inventory():
        return {path.relative_to(store.root): seal(path.read_bytes())
                for path in store.root.rglob('*') if path.is_file()}
    before = inventory()
    monkeypatch.setattr(type(store), 'writer', lambda *a, **kw: pytest.fail('entered writer'))
    with pytest.raises(ValueError, match='NINE_RECOVER_OTHER_INCOMPLETE_ANOMALY'):
        nine.recover(atlas, symbol='ETHUSDT', key=SEPTEMBER,
                     expected_digest=seal(store.path(INTENT).read_bytes()), expected_head=head,
                     confirmed=True, factory=warehouse)
    assert inventory() == before


def test_recovery_checkout_pin_and_dirty_worktree(recovery_checkout):
    root, head = recovery_checkout
    nine.check_recovery_checkout(head)
    with pytest.raises(ValueError, match='NINE_RECOVER_HEAD_MISMATCH'):
        nine.check_recovery_checkout('0' * 40)
    (root / 'untracked.txt').write_text('synthetic drift', encoding='utf8')
    with pytest.raises(ValueError, match='NINE_RECOVER_WORKTREE_DIRTY'):
        nine.check_recovery_checkout(head)


def test_corrupt_zip_bound_to_other_archive_is_global_on_checksum_404(tmp_path):
    from tests.test_warehouse import fixture

    store = warehouse(tmp_path)
    other_key = KEY.replace('2024-01-01', '2024-01-02')
    raw, check = fixture(start=START+DAY, key=other_key, count=4)

    def refuse(*_args, **_kwargs):
        raise unavailable_archive()

    with store.writer():
        target = store.write_once(f'raw/{seal(raw)}.zip', b'wrong local bytes')
        check_path = store.write_once(f'raw/{seal(check)}.CHECKSUM', check)
        before = [seal(p.read_bytes()) for p in (target, check_path)]
        with pytest.raises(ValueError, match='NINE_RETAINED_RAW_INTEGRITY_MISMATCH'):
            acquire_archive(VisionHTTP(authority=nine.AUTHORITY, opener=refuse), store,
                            dict(key=KEY, size=1), nine_index={})
        assert [seal(p.read_bytes()) for p in (target, check_path)] == before


def test_orphan_report_restored_and_linked_after_interrupted_publication(lane, monkeypatch):
    root, _, unavailable, execute = lane
    unavailable['ETHUSDT'] = [unavailable_archive(), unavailable_archive()]
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        patch.setattr(gap_registry, 'publish', interrupt)
        assert execute('trial')['status'] == 'STOP'
    store = warehouse(root, symbol='ETHUSDT')
    assert not store.path(gap_registry.POINTER).exists()
    directory = root.parent / 'reports' / 'warehouse-nine-obstacles'
    original = {path.stem: path.read_bytes() for path in directory.glob('*.json')
                if json.loads(path.read_bytes())['body']['status'] == 'DEFERRED_SOURCE'}
    assert original
    assert execute('trial')['status'] == 'PASS'
    resolutions = [json.loads(path.read_bytes())['body'] for path in directory.glob('*.json')]
    assert any(item['status'] == 'RESOLVED' and item['previous_obstacle_sha256'] in original
               for item in resolutions)
    assert all((directory / f'{pin}.json').read_bytes() == raw for pin, raw in original.items())


def test_uppercase_untrusted_exception_message_is_never_exposed(lane, capsys):
    root, _, unavailable, execute = lane
    # Compose a token-shaped synthetic value, rather than using a credential.
    sensitive = '_'.join(['SYNTHETIC', 'PRIVATE', 'VALUE', 'ABCDEF0123456789'])
    try:
        raise ValueError(sensitive)
    except ValueError as exc:
        unavailable['ETHUSDT'] = [exc]
    result = execute('trial')
    assert result['status'] == 'STOP'
    assert sensitive not in capsys.readouterr().out
    for path in (root.parent / 'reports').rglob('*.json'):
        assert sensitive.encode() not in path.read_bytes()


@pytest.mark.parametrize('case', [
    'no_failure', 'sealed_failure', 'resealed_ledger', 'resealed_ledger_no_failure',
    'modified_ledger', 'forged_failure', 'outside_listing', 'never_pending',
])
def test_eth_backfill_recovers_only_verified_stale_ledger(december, recovery_checkout, monkeypatch, case, capsys):
    from aql.warehouse import native_anomaly as native
    from aql.warehouse.commit import atomic_state
    from tests.test_warehouse_eth_inflight_anomaly import DECEMBER, DECEMBER_END, DAY_KEY, DAY_END
    from tests.test_warehouse_eth_inflight_anomaly import END as SEPT_END, START as SEPT_START
    from tests.test_warehouse_native_anomaly import archive

    store, dec_raw, dec_checksum, failure, _ = december
    atlas = store.base_root.parent
    private, reports = atlas / 'private', atlas / 'reports'
    private.mkdir()
    reports.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(nine.canonical(nine.AUTHORITY))
    _, head = recovery_checkout
    dec_start, _ = native.archive_window(DECEMBER, symbol=store.symbol)
    sep_raw, sep_checksum = archive([
        (SEPT_START + i*60_000, SEPT_START + (i+1)*60_000 - 1 - (i == 0), 2)
        for i in range(100)
    ], key=SEPTEMBER)
    pins = native.catalog()
    _, _, detected = native.inspect(sep_raw, sep_checksum, SEPTEMBER, symbol=store.symbol,
                                    source_url=native.HOST+SEPTEMBER, observed_ms=SEPT_END)
    pins[SEPTEMBER] = {key: detected[key] for key in pins[DECEMBER]}
    pins[SEPTEMBER]['disposition'] = 'ROW_EXCLUDED'
    monkeypatch.setattr(native, 'catalog', lambda: pins)
    daily_raw, daily_checksum = fixture(start=SEPT_START, key=DAY_KEY, count=100, missing=(0,))
    has_failure = case not in {'no_failure', 'resealed_ledger_no_failure'}
    old_rows = [dict(key=DAY_KEY, start_ms=SEPT_START, end_ms=DAY_END, size=len(daily_raw)),
                dict(key=DECEMBER, start_ms=dec_start, end_ms=DECEMBER_END, size=len(dec_raw))]
    with store.writer():
        store.import_archive(daily_raw, daily_checksum, DAY_KEY, observed_ms=DAY_END)
        nine.BackfillProgress(store).refresh(nine.catalog_index(store))
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority=nine.AUTHORITY, observed_ms=DECEMBER_END, archives=old_rows))
        if has_failure:
            failure_path = store.document('quarantine', failure)
            store.report()
        for phase in ('trial', 'backfill'):
            failures = [failure] if phase == 'backfill' and has_failure else []
            gap_registry.checkpoint_discovery(store, phase, listing.stem)
            old_pin = gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem,
                gap_phase=phase, failures=failures, pending_source_partitions=[DECEMBER],
                acquisition_plan_exhausted=False))
            if phase == 'trial':
                marker = reports / 'warehouse-nine-eth-gap-trial.json'
                nine.mark_eth(marker, store, nine.AUTHORITY, gap_registry.read(store))

        native.process(store, dec_raw, dec_checksum, DECEMBER, DECEMBER_END)
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == store.path(INTENT):
                raise OSError('synthetic interruption before intent cleanup')
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, 'unlink', interrupt)
            with pytest.raises(OSError, match='synthetic interruption'):
                native.process(store, sep_raw, sep_checksum, SEPTEMBER, SEPT_END)
    nine.recover(atlas, symbol='ETHUSDT', key=SEPTEMBER, expected_head=head,
                 expected_digest=seal(store.path(INTENT).read_bytes()), confirmed=True, factory=warehouse)
    assert not store.path(INTENT).exists()
    strict = ('GAP_REGISTRY_FAILURE_SCOPE' if has_failure
              else 'GAP_REGISTRY_(EXHAUSTION|FACTS)_MISMATCH')
    with pytest.raises(ValueError, match=strict):
        gap_registry.read(store)

    if case == 'modified_ledger':
        ledger_path = store.path(f'catalog/{old_pin}.gap-registry.json')
        ledger_path.write_bytes(ledger_path.read_bytes() + b'\n')
        with pytest.raises(ValueError, match='GAP_REGISTRY_HASH_MISMATCH'):
            gap_registry.verify_nine_resume(store)
        return
    if case == 'forged_failure':
        before = failure_path.read_bytes()
        failure_path.write_bytes(nine.canonical(dict(failure, reason='ALTERED_FAILURE')))
        assert failure_path.read_bytes() != before
        with pytest.raises(ValueError, match='GAP_REGISTRY_EVIDENCE_HASH_MISMATCH'):
            gap_registry.verify_nine_resume(store)
        return
    if case in {'outside_listing', 'never_pending'}:
        # Keep the quarantine object, witness and ledger individually sealed.
        # The witness now names a key that was never pending in the old listing.
        false_key = DECEMBER.replace('2017-12', '2017-11') if case == 'outside_listing' else DAY_KEY
        stale = gap_registry.read_artifact(store, old_pin)
        original_witness = stale['acquisition']['evidence_sha256']
        witness = gap_registry.sealed_object(store, 'receipts', original_witness)
        with store.writer():
            false_failure = store.document('quarantine', dict(failure, key=false_key)).stem
            false_witness = store.document('receipts', dict(witness, failure_sha256s=[false_failure])).stem
            stale['acquisition'].update(evidence_sha256=false_witness,
                                        failure_sha256s=[false_failure],
                                        failed_source_partitions=[false_key])
            raw = nine.canonical(stale)
            forged_pin = seal(raw)
            store.write_once(f'catalog/{forged_pin}.gap-registry.json', raw)
            atomic_state(store, gap_registry.POINTER, dict(schema=gap_registry.SCHEMA,
                sha256=forged_pin, acquisition_sha256=false_witness))
        with pytest.raises(ValueError, match='GAP_REGISTRY_FAILURE_SCOPE'):
            gap_registry.verify_nine_resume(store)
        return

    tamper = case in {'resealed_ledger', 'resealed_ledger_no_failure'}
    if tamper:
        stale = gap_registry.read_artifact(store, old_pin)
        forged = nine.canonical(dict(stale, missing_candles=0))
        forged_pin = seal(forged)
        with store.writer():
            store.write_once(f'catalog/{forged_pin}.gap-registry.json', forged)
            atomic_state(store, gap_registry.POINTER, dict(schema=gap_registry.SCHEMA, sha256=forged_pin,
                acquisition_sha256=stale['acquisition']['evidence_sha256']))

    class OfflineVision(VisionHTTP):
        def discover(self, **_):
            assert not tamper
            return [*old_rows, dict(key=SEPTEMBER, start_ms=SEPT_START,
                                   end_ms=SEPT_END, size=len(sep_raw))]

        def open(self, *args, **kwargs):
            pytest.fail('unexpected network for retained archive')

    result = nine.execute(atlas, mode='backfill', symbols=('ETHUSDT',), factory=warehouse,
        source_factory=lambda **kw: OfflineVision(**kw), now_ms=DECEMBER_END,
        free_space=lambda _: 2*nine.RESERVE_BYTES,
        operations=nine.NineOperations(reports, lambda _: None))
    if tamper:
        assert result['status'] == 'STOP' and result['reason'] == 'GAP_REGISTRY_FACTS_MISMATCH'
    else:
        assert result['status'] == 'PASS_WITH_DOCUMENTED_ANOMALIES'
        assert f'NOT CURRENT ETHUSDT {old_pin}' in capsys.readouterr().out
        assert len(gap_registry.read(store)['native_anomalies']) == 2


def test_non_eth_does_not_enter_historical_failure_scope_reproof(tmp_path):
    store = warehouse(tmp_path, symbol='BNBUSDT')
    key = KEY.replace('BTCUSDT', store.symbol)
    raw, check = fixture(key=key, count=4)
    failure = dict(key=key, reason='SYNTHETIC_FAILURE')
    with store.writer():
        store.document('quarantine', failure)
        listing = store.document('catalog', dict(schema='aql.warehouse.source-listing.v1',
            authority=nine.AUTHORITY, observed_ms=START+DAY,
            archives=[dict(key=key, start_ms=START, end_ms=START+DAY)]))
        gap_registry.checkpoint_discovery(store, 'backfill', listing.stem)
        gap_registry.publish(store, dict(listing_snapshot_sha256=listing.stem,
            gap_phase='backfill', failures=[failure], pending_source_partitions=[key],
            acquisition_plan_exhausted=False))
        store.import_archive(raw, check, key, observed_ms=START+DAY)
    for verify in (gap_registry.read, gap_registry.verify_nine_resume):
        with pytest.raises(ValueError, match='GAP_REGISTRY_FAILURE_SCOPE'):
            verify(store)
