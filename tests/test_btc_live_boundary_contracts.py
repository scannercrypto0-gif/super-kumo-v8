import json

import pytest

from aql.observation import btc_live_continuous as continuous
from aql.observation.btc_live_indicators import STEP
from aql.observation.btc_live_retention import restart_manifest
from aql.observation.btc_live_segment import _decode
from aql.warehouse.storage import canonical, seal


def kline(index, *, volume='1'):
    opened = index * STEP
    return dict(stream='btcusdt@kline_15m', data=dict(
        e='kline', s='BTCUSDT', E=opened + STEP - 1,
        k=dict(s='BTCUSDT', i='15m', x=True, t=opened, T=opened + STEP - 1,
               o='1', h='2', l='1', c='1', f=index, L=index, n=1, v=volume, q='1', V='0', Q='0', B='0')))


def trade():
    return dict(stream='btcusdt@aggTrade', data=dict(
        e='aggTrade', s='BTCUSDT', E=1, a=1, f=1, l=1, T=1, p='1', q='2', m=False, M=True))


def run(root, payloads, prior, *, overrides=None):
    plan = dict(run_id='fixture', run_duration_ns=10**12, segment_duration_ns=10**12)
    plan.update(overrides or {})
    frames = iter([*(('TEXT', text) for text in payloads), ('NORMAL_CLOSE', None)])

    class Socket:
        def receive(self, *, timeout):
            return next(frames)

        def close(self):
            pass

    def measure(session):
        return dict(source='fixture', synchronized=True, measurement=dict(
            session=session, utc_ns=0, monotonic_ns=0, offset_us=0, uncertainty_us=0))

    return continuous.collect_stream(
        root, history_root=root.parent / 'original', prior_segments=prior, prior_segments_pin=seal(canonical(prior)),
        plan=plan, plan_pin=seal(canonical(plan)), measure=measure, connect=lambda *_a, **_k: Socket(),
        utc_ns=lambda: 0, monotonic_ns=lambda: 0, sleep=lambda _: None, stop=lambda: False)


def test_rotate_on_byte_limit_without_losing_boundary_frame(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    payloads = [json.dumps(kline(index)) for index in range(3)]
    one = max(len(canonical(dict(text=text, session='a' * 32, local_receive_utc=0,
                                 local_receive_monotonic=0, processing_time_utc=0))) + 1 for text in payloads)
    monkeypatch.setattr(continuous, 'MAX_SEGMENT_BYTES', one)
    inventory = run(root, payloads, {})
    actual = [json.loads((root / f'{key}.capture.ndjson').read_bytes())['text']
              for key, entry in inventory.items() if 'manifest_sha256' in entry]
    assert actual == payloads


@pytest.mark.parametrize('action', ['delete', 'replace-clock'])
def test_finalized_inventory_refuses_missing_or_rewritten_clock_evidence(tmp_path, action):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    inventory = run(root, [json.dumps(kline(0))], {})
    key = next(key for key, state in inventory.items() if 'manifest_sha256' in state)
    target = root / f'{key}.transport.ndjson'
    if action == 'delete':
        target.unlink()
    else:
        original = target.read_bytes()
        assert b'CLOCK_MEASURED' in original
        target.write_bytes(original.replace(b'"offset_us":0', b'"offset_us":1'))
    with pytest.raises(ValueError, match='LIVE_RESTART_FINALIZED_PIN'):
        restart_manifest(root, run_id='restart', prior_segments=inventory,
                         prior_segments_pin=seal(canonical(inventory)), started_utc='2026-12-09T00:00:00Z')


def test_replay_continuity_dedupe_gap_and_conflict(tmp_path):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    candle0 = json.dumps(kline(0))
    first = run(root, [candle0, json.dumps(kline(1))], {})
    next_inventory = run(root, [candle0, json.dumps(kline(3))], first)
    new = next(key for key, state in next_inventory.items() if key not in first and 'manifest_sha256' in state)
    latest = json.loads((root / f'{new}.finalized.json').read_bytes())
    assert latest['raw_records'] == 2 and latest['normalized_records'] == 1
    terminals = [json.loads(path.read_bytes()) for path in root.glob('*.terminal.json')]
    resumed_terminal = next(item for item in terminals if new in item['segments'])
    assert resumed_terminal['observation_counts']['duplicate_records'] == 1
    assert resumed_terminal['segments'][new]['candle_gaps']['count'] == 1
    assert latest['gaps'] == [[2 * STEP, 3 * STEP]]
    assert latest['indicators'][0]['regime'] == 'UNKNOWN'
    conflict = json.dumps(kline(3, volume='2'))
    with pytest.raises(ValueError, match='LIVE_CONFLICTING_FINAL_CANDLE'):
        run(root, [conflict], next_inventory)
    stop = json.loads(next(root.glob('*.stop.json')).read_bytes())
    assert stop['status'] == 'STOP' and stop['reason'] == 'LIVE_CONFLICTING_FINAL_CANDLE'
    assert any(conflict == json.loads(path.read_bytes())['text']
               for path in root.glob('*.capture.ndjson') if path.stem.split('.')[0] not in next_inventory)


@pytest.mark.parametrize('field', ['e', 's', 'E', 'a', 'f', 'l', 'T', 'p', 'q', 'm', 'M'])
def test_missing_aggregate_trade_field_refused(field):
    event = trade()
    del event['data'][field]
    with pytest.raises(ValueError, match='LIVE_'):
        _decode(json.dumps(event))


@pytest.mark.parametrize('field', ['s', 'i', 'x', 't', 'T', 'f', 'L', 'n',
                                   'o', 'c', 'h', 'l', 'v', 'q', 'V', 'Q', 'B'])
def test_missing_kline_payload_field_refused(field):
    event = kline(0)
    del event['data']['k'][field]
    with pytest.raises(ValueError, match='LIVE_'):
        _decode(json.dumps(event))


@pytest.mark.parametrize('field', ['e', 's', 'E', 'k'])
def test_missing_kline_envelope_field_refused(field):
    event = kline(0)
    del event['data'][field]
    with pytest.raises(ValueError, match='LIVE_'):
        _decode(json.dumps(event))


def test_dated_capture_backup_and_restart_use_the_same_inventory(tmp_path):
    pytest.importorskip('pyarrow')
    root, backup = tmp_path / 'live', tmp_path / 'backup'
    root.mkdir()
    backup.mkdir()
    inventory = run(root, [json.dumps(kline(0))], {},
                    overrides=dict(dated_layout=True, backup_root=str(backup)))
    key = next(key for key, state in inventory.items() if 'manifest_sha256' in state)
    date = '1970/01/01'
    for category, suffix in (('raw', '.ndjson.zst'), ('normalized', '.parquet'),
                             ('indicators', '.indicators.json'), ('gaps', '.gaps.json'),
                             ('manifests', '.finalized.json'), ('logs', '.transport.ndjson'),
                             ('runs', '.run.json')):
        relative = f'{category}/{date}/{key}{suffix}'
        assert (root / relative).read_bytes() == (backup / relative).read_bytes()
    restart_manifest(root, run_id='restart', prior_segments=inventory,
                     prior_segments_pin=seal(canonical(inventory)), started_utc='2026-12-09T00:00:00Z')
    from aql.observation.btc_live_retention import backup_segment

    terminal = next(root.rglob('*.terminal.json'))
    terminal_record = json.loads(terminal.read_bytes())
    assert terminal.read_bytes() == (backup / terminal.relative_to(root)).read_bytes()
    assert terminal_record['segments'][key]['backed_up_inventory_sha256'] == seal(canonical(inventory[key]))
    assert terminal_record['observation_counts']['raw_records'] == 1
    assert terminal_record['final_indicator_state']['open_ms'] == 0
    assert terminal_record['strategy'] == terminal_record['trades'] == terminal_record['performance'] == 'NOT_APPLICABLE'

    restored = tmp_path / 'restored'
    restored.mkdir()
    backup_segment(backup, restored, key, manifest_pin=inventory[key]['manifest_sha256'],
                   inventory_record=inventory[key])
    restored_snapshot = {key: inventory[key]}
    restart_manifest(restored, run_id='restore', prior_segments=restored_snapshot,
                     prior_segments_pin=seal(canonical(restored_snapshot)), started_utc='2026-12-09T00:00:00Z')


def test_partial_run_manifest_after_process_death_is_retained_as_interrupted(tmp_path):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    inventory = run(root, [json.dumps(kline(0))], {}, overrides=dict(dated_layout=True))
    key = next(key for key, state in inventory.items() if 'manifest_sha256' in state)
    finalized = inventory[key]
    partial = root / finalized['locations']['.run.json']
    partial.write_bytes(b'{"schema":')
    files = finalized['files'] | {'.run.json': seal(partial.read_bytes())}
    rehashed = inventory | {key: finalized | {'files': files}}
    with pytest.raises(ValueError, match='LIVE_RESTART_FINALIZED_PIN'):
        restart_manifest(root, run_id='restart', prior_segments=rehashed,
                         prior_segments_pin=seal(canonical(rehashed)), started_utc='2026-12-09T00:00:00Z')
    interrupted = inventory | {key: {'interrupted_files': files, 'locations': finalized['locations']}}
    manifest = restart_manifest(root, run_id='restart', prior_segments=interrupted,
                                prior_segments_pin=seal(canonical(interrupted)), started_utc='2026-12-09T00:00:00Z')
    assert manifest['evidence']['prior_segments'][0]['state'] == 'INTERRUPTED'
    assert partial.read_bytes() == b'{"schema":'


@pytest.mark.parametrize('field,value', [
    ('e', 'trade'), ('s', 'ETHUSDT'), ('E', True), ('a', -1), ('f', 4), ('l', -1),
    ('T', '1'), ('p', 'NaN'), ('q', '0'), ('m', 1), ('M', None),
])
def test_invalid_aggregate_trade_field_refused(field, value):
    event = trade()
    event['data'][field] = value
    with pytest.raises(ValueError, match='LIVE_'):
        _decode(json.dumps(event))


@pytest.mark.parametrize('field,value', [
    ('s', 'ETHUSDT'), ('i', '1m'), ('x', 1), ('t', 1), ('T', 0), ('f', -1), ('L', -1), ('n', 2),
    ('o', '3'), ('h', '0'), ('l', '2'), ('c', None), ('v', '-1'), ('q', 'NaN'), ('V', '2'),
    ('Q', '2'), ('B', 0),
])
def test_invalid_kline_payload_field_refused(field, value):
    event = kline(0)
    event['data']['k'][field] = value
    with pytest.raises(ValueError, match='LIVE_'):
        _decode(json.dumps(event))


def test_dated_inventory_rejects_moved_artifact_without_byte_changes(tmp_path):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    inventory = run(root, [json.dumps(kline(0))], {}, overrides=dict(dated_layout=True))
    complete = next(state for state in inventory.values() if 'manifest_sha256' in state)
    original = root / complete['locations']['.transport.ndjson']
    alternate = original.parent.parent / '02' / original.name
    alternate.parent.mkdir()
    original.rename(alternate)
    with pytest.raises(ValueError, match='LIVE_RESTART_FINALIZED_PIN'):
        restart_manifest(root, run_id='restart', prior_segments=inventory,
                         prior_segments_pin=seal(canonical(inventory)), started_utc='2026-12-09T00:00:00Z')


def test_mid_candle_disconnect_keeps_candle_only_indicator_scope(tmp_path):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    now = 0
    frames = iter([iter([('TEXT', json.dumps(kline(0))), ('ABNORMAL_CLOSE', None)]),
                   iter([('TEXT', json.dumps(kline(1))), ('NORMAL_CLOSE', None)])])

    class Socket:
        def __init__(self):
            self.frames = next(frames)
        def receive(self, *, timeout):
            return next(self.frames)
        def close(self):
            pass

    def sleep(seconds):
        nonlocal now
        now += seconds * 10**9

    def measure(session):
        return dict(source='fixture', synchronized=True, measurement=dict(
            session=session, utc_ns=now, monotonic_ns=now, offset_us=0, uncertainty_us=0))

    plan = dict(run_id='gap', run_duration_ns=10**12, segment_duration_ns=10**12)
    continuous.collect_stream(root, history_root=tmp_path / 'unopened',
                              prior_segments={}, prior_segments_pin=seal(canonical({})),
                              plan=plan, plan_pin=seal(canonical(plan)), measure=measure,
                              connect=lambda *_a, **_k: Socket(), utc_ns=lambda: now, monotonic_ns=lambda: now,
                              sleep=sleep, stop=lambda: False)
    segment = json.loads(next(root.glob('*.finalized.json')).read_bytes())
    effects = segment['transport_effects']
    assert effects['trade_activity_coverage'] == 'NOT_ATTESTED'
    assert effects['indicator_scope'] == dict(requires='SOURCE_CONFIRMED_FINAL_KLINES_ONLY',
                                              final_candle_opens_ms=[0, STEP], reset_ranges=[],
                                              trade_activity_used=False)
    assert {row['event'] for row in effects['transport_gap_records']} >= {
        'DISCONNECTED_GAP_OPEN', 'RECONNECTED_GAP_UNRESOLVED',
    }
    assert effects['log_sha256'] == seal(next(root.glob('*.transport.ndjson')).read_bytes())


def test_empty_segment_still_emits_terminal_record(tmp_path):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    inventory = run(root, [], {})
    manifest = json.loads(next(root.glob('*.terminal.json')).read_bytes())
    assert manifest['status'] == 'ENDED' and manifest['stop_reason'] == 'TRANSPORT_NORMAL_CLOSE'
    assert manifest['final_indicator_state'] is None
    assert set(manifest['segments']) == {key for key, entry in inventory.items()
                                         if 'terminal_sha256' not in entry}
    assert inventory[manifest['clock_session']]['terminal_sha256'] == seal(
        next(root.glob('*.terminal.json')).read_bytes())
    assert not next(iter(manifest['segments'].values()))['finalized']


def test_state_cap_stops_without_dropping_captured_evidence(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    from aql.observation import btc_live_segment

    root = tmp_path / 'live'
    root.mkdir()
    monkeypatch.setattr(btc_live_segment, 'MAX_CONTINUITY_CANDLES', 1)
    payloads = [json.dumps(kline(i)) for i in range(2)]
    with pytest.raises(ValueError, match='LIVE_CONTINUITY_STATE_LIMIT'):
        run(root, payloads, {})
    assert not list(root.glob('*.finalized.json'))
    lines = next(root.glob('*.capture.ndjson')).read_bytes().splitlines()
    assert [json.loads(line)['text'] for line in lines] == payloads
    terminal = json.loads(next(root.glob('*.terminal.json')).read_bytes())
    assert terminal['status'] == 'STOP' and terminal['stop_reason'] == 'LIVE_CONTINUITY_STATE_LIMIT'


def test_recomputation_cap_stops_before_publication(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    from aql.observation import btc_live_segment

    root = tmp_path / 'live'
    root.mkdir()
    monkeypatch.setattr(btc_live_segment, 'MAX_CONTINUITY_WORK', 1)
    with pytest.raises(ValueError, match='LIVE_CONTINUITY_WORK_LIMIT'):
        run(root, [json.dumps(kline(i)) for i in range(2)], {})
    assert len(next(root.glob('*.capture.ndjson')).read_bytes().splitlines()) == 2
    assert not list(root.glob('*.finalized.json'))


@pytest.mark.parametrize('scenario', ['intact', 'deleted', 'modified', 'extra', 'moved'])
def test_restart_verifies_pinned_terminal_manifest(tmp_path, scenario):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    inventory = run(root, [json.dumps(kline(0))], {}, overrides=dict(dated_layout=True))
    session, entry = next((key, value) for key, value in inventory.items() if 'terminal_sha256' in value)
    terminal = root / entry['location']
    pinned_bytes = terminal.read_bytes()
    assert entry['terminal_sha256'] == seal(pinned_bytes)
    if scenario == 'deleted':
        terminal.unlink()
    elif scenario == 'modified':
        terminal.write_bytes(pinned_bytes + b' ')
    elif scenario == 'extra':
        terminal.with_name(f"{'0' * 32}.terminal.json").write_bytes(pinned_bytes)
    elif scenario == 'moved':
        other_day = terminal.parent.with_name('02')
        other_day.mkdir()
        terminal.rename(other_day / terminal.name)

    if scenario == 'intact':
        resumed = run(root, [json.dumps(kline(1))], inventory, overrides=dict(dated_layout=True))
        assert resumed[session] == entry and terminal.read_bytes() == pinned_bytes
        assert sum('terminal_sha256' in value for value in resumed.values()) == 2
    else:
        expected = ('LIVE_RESTART_INVENTORY_SCOPE' if scenario in ('deleted', 'extra')
                    else 'LIVE_RESTART_TERMINAL_PIN')
        with pytest.raises(ValueError, match=expected):
            run(root, [json.dumps(kline(1))], inventory, overrides=dict(dated_layout=True))
