import json

import pytest

from aql.observation.btc_live_clock import Measurement, ObservationClock
from aql.observation.btc_live_segment import inspect_segment, write_segment
from aql.warehouse.storage import canonical, seal


def messages():
    for index, aggregate in enumerate((0, 2, 0)):
        text = json.dumps(dict(stream='btcusdt@aggTrade',
                               data=dict(e='aggTrade', s='BTCUSDT', E=10,
                                         a=aggregate, f=aggregate, l=aggregate, T=10)))
        yield dict(text=text, session='fixture', local_receive_utc=index,
                   local_receive_monotonic=index, processing_time_utc=index)


def clock():
    checked = ObservationClock()
    checked.check_measurement(Measurement('fixture', 0, 0, 0, 0))
    return checked


def test_readback_and_nonadjacent_duplicate(tmp_path):
    pa = pytest.importorskip('pyarrow')
    pq = pytest.importorskip('pyarrow.parquet')
    history = tmp_path / 'untouched'
    live = tmp_path / 'live'
    live.mkdir()
    manifest = write_segment(live, '0' * 32, messages(), clock(), history_root=history)
    raw = next(live.glob('*.zst')).read_bytes()
    decoded = pa.Codec('zstd').decompress(raw, manifest['raw_bytes']).to_pybytes()
    assert [json.loads(line) for line in decoded.splitlines()] == list(messages())
    assert pq.read_table(next(live.glob('*.parquet')))['aggregate_id'].to_pylist() == [0, 2]
    assert manifest['state'] == 'FINALIZED'
    assert manifest['completion_status'] == 'NOT_ATTESTED'
    assert manifest['aggregate_id_discontinuities'] == [[0, 2]]
    assert not history.exists()
    assert inspect_segment(live, '0' * 32, manifest_sha256=seal(canonical(manifest))) == 'FINALIZED'
    next(live.glob('*.zst')).write_bytes(b'changed')
    assert inspect_segment(live, '0' * 32, manifest_sha256=seal(canonical(manifest))) == 'CORRUPTED'
    with pytest.raises(FileExistsError):
        write_segment(live, '0' * 32, messages(), clock(), history_root=history)


def test_invalid_event_retains_capture_without_finalizing(tmp_path):
    pytest.importorskip('pyarrow')
    live = tmp_path / 'live'
    live.mkdir()
    bad = dict(next(messages()), text='[]')
    with pytest.raises(ValueError, match='LIVE_UNKNOWN_ENVELOPE'):
        write_segment(live, '1' * 32, [bad], clock(), history_root=tmp_path / 'history')
    assert json.loads(next(live.glob('*.capture.ndjson')).read_bytes()) == bad
    assert not list(live.glob('*.finalized.json'))
    assert inspect_segment(live, '1' * 32) == 'INTERRUPTED'


def test_backup_verify_and_restart(tmp_path):
    pytest.importorskip('pyarrow')
    from aql.observation.btc_live_retention import backup_segment, restart_manifest

    live, backup, history = (tmp_path / key for key in ('live', 'backup', 'history'))
    live.mkdir()
    backup.mkdir()
    segment = '2' * 32
    manifest = write_segment(live, segment, messages(), clock(), history_root=history)
    pin = seal(canonical(manifest))
    backup_segment(live, backup, segment, manifest_pin=pin)
    scope = {segment: pin}
    args = dict(run_id='new-run', prior_segments=scope, prior_segments_pin=seal(canonical(scope)),
                started_utc='2026-12-09T00:00:00Z')
    restart = restart_manifest(backup, **args)
    assert restart['evidence']['prior_segments'][0]['state'] == 'FINALIZED'
    assert 'NEW_TRUSTED_CLOCK_SAMPLE_REQUIRED' in restart['limitations']
    next(backup.glob('*.parquet')).write_bytes(b'corrupted')
    with pytest.raises(ValueError, match='LIVE_RESTART_SEGMENT_INTEGRITY'):
        restart_manifest(backup, **args)
    assert not history.exists()


def test_fixture_transport_writes_and_resumes_without_changing_old_files(tmp_path):
    pytest.importorskip('pyarrow')
    from aql.observation.btc_live_capture_session import capture_session

    root = tmp_path / 'capture'
    root.mkdir()
    history = tmp_path / 'unopened'
    clock_record = {'source': 'fixture-clock', 'synchronized': True,
                    'measurement': dict(session='fixture', utc_ns=0, monotonic_ns=0,
                                        offset_us=0, uncertainty_us=0)}
    class Connection:
        def __init__(self):
            self.frames = iter([('TEXT', next(messages())['text']), ('NORMAL_CLOSE', None)])
        def receive(self, *, timeout):
            return next(self.frames)
        def close(self):
            pass

    args = dict(history_root=history, run_id='initial', clock_record=clock_record,
                clock_record_pin=seal(canonical(clock_record)), approved_clock_source='fixture-clock',
                started_utc='2026-12-09T00:00:00Z', connect=lambda *a, **k: Connection(),
                utc_ns=lambda: 0, monotonic_ns=lambda: 0, sleep=lambda _: None, stop=lambda: False)
    old_id = '3' * 32
    retained = capture_session(root, segment_id=old_id, prior_segments={},
                               prior_segments_pin=seal(canonical({})), **args)
    snapshot = {path: path.read_bytes() for path in root.iterdir()}
    previous = {old_id: retained['segment_sha256']}
    next_clock = {**clock_record, 'measurement': {**clock_record['measurement'], 'session': 'resume'}}
    args.update(run_id='resume', clock_record=next_clock, clock_record_pin=seal(canonical(next_clock)))
    restarted = capture_session(root, segment_id='4' * 32, prior_segments=previous,
                                 prior_segments_pin=seal(canonical(previous)), **args)
    assert restarted['evidence']['prior_segments'][0]['state'] == 'FINALIZED'
    assert all(path.read_bytes() == expected for path, expected in snapshot.items())
    assert not history.exists()


def test_supervisor_rotates_with_fresh_samples_and_stops_on_clock_drift(tmp_path, monkeypatch):
    from aql.observation import btc_live_supervisor
    from aql.observation.btc_live_clock import InvalidClock

    captures, measurements = [], []

    def measure(session):
        measurements.append(session)
        index = len(measurements) - 1
        return {'source': 'fixture', 'synchronized': True,
                'measurement': dict(session=session, utc_ns=index * 1_000_000_000,
                                    monotonic_ns=index * 1_000_000_000,
                                    offset_us=0 if index < 2 else 200_000, uncertainty_us=0)}

    def capture(root, **kwargs):
        captures.append(kwargs)
        return {'segment_sha256': seal(kwargs['segment_id'].encode())}

    monkeypatch.setattr(btc_live_supervisor, 'capture_session', capture)
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        btc_live_supervisor._rotate(tmp_path, history_root=tmp_path / 'unused', prior_segments={},
                                   prior_segments_pin=seal(canonical({})), measure=measure,
                                   connect=None, utc_ns=None, monotonic_ns=None, sleep=None, stop=lambda: False)
    assert len(captures) == 2 and len(measurements) == 3 and len(set(measurements)) == 1
    assert captures[0]['attempt_history'] is captures[1]['attempt_history']
    failure = json.loads(next(tmp_path.glob('*.clock-failure.json')).read_bytes())
    assert failure['status'] == 'INVALID_CLOCK'
    assert failure['unverified_since_utc_ns'] == 1_000_000_000
    assert captures[1]['prior_segments_pin'] == seal(canonical(
        {captures[0]['segment_id']: seal(captures[0]['segment_id'].encode())}))


def test_low_disk_refuses_before_creating_segment(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from aql.observation import btc_live_retention

    root = tmp_path / 'live'
    root.mkdir()
    monkeypatch.setattr(btc_live_retention.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match='LIVE_DISK_RESERVE'):
        write_segment(root, '5' * 32, messages(), clock(), history_root=tmp_path / 'history')
    assert not list(root.iterdir())


def test_write_failure_keeps_raw_spool_and_withholds_finalization(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    from aql.observation import btc_live_segment

    root = tmp_path / 'live'
    root.mkdir()
    create = btc_live_segment._create

    def fail_parquet(path, raw):
        if path.suffix == '.parquet':
            raise OSError('fixture disk failure')
        create(path, raw)

    monkeypatch.setattr(btc_live_segment, '_create', fail_parquet)
    with pytest.raises(OSError, match='fixture disk failure'):
        write_segment(root, '6' * 32, messages(), clock(), history_root=tmp_path / 'history')
    assert next(root.glob('*.capture.ndjson')).is_file()
    assert not list(root.glob('*.finalized.json'))


def test_nonfinal_and_out_of_order_kline_retained(tmp_path):
    pytest.importorskip('pyarrow')
    import pyarrow.parquet as pq

    root = tmp_path / 'live'
    root.mkdir()
    events = []
    for received, (opened, event_time, final) in enumerate(((900_000, 1_799_999, False),
                                                           (0, 899_999, True))):
        text = json.dumps(dict(stream='btcusdt@kline_15m', data=dict(
            e='kline', s='BTCUSDT', E=event_time, k=dict(s='BTCUSDT', i='15m', x=final,
                t=opened, T=opened + 899_999, h='2', l='1', c='1'))))
        events.append(dict(text=text, session='fixture', local_receive_utc=received,
                           local_receive_monotonic=received, processing_time_utc=received))
    manifest = write_segment(root, '7' * 32, events, clock(), history_root=tmp_path / 'history')
    normalized = pq.read_table(next(root.glob('*.parquet')))
    assert normalized['open_ms'].to_pylist() == [900_000, 0]
    assert normalized['source_confirmed_close'].to_pylist() == [False, True]
    assert [row['open_ms'] for row in manifest['indicators']] == [0]


def test_process_death_resume_requires_pinned_interrupted_bytes(tmp_path):
    import subprocess
    import sys

    pytest.importorskip('pyarrow')
    from aql.observation.btc_live_capture_session import capture_session

    root = tmp_path / 'capture'
    root.mkdir()
    identity = '8' * 32
    marker = root / f'{identity}.open.json'
    spool = root / f'{identity}.capture.ndjson'
    helper = """
import os
from pathlib import Path
import sys
for name, content in zip(sys.argv[1:], (b'{"state":"OPEN"}', b'{"partial":')):
    with Path(name).open('xb') as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
os._exit(19)
"""
    result = subprocess.run([sys.executable, '-I', '-B', '-c', helper, str(marker), str(spool)])
    assert result.returncode == 19
    scope = {identity: {'interrupted_files': {
        '.open.json': seal(marker.read_bytes()), '.capture.ndjson': seal(spool.read_bytes()),
    }}}
    history = tmp_path / 'unopened'
    measurement = dict(source='fixture', synchronized=True, measurement=dict(
        session='new-process', utc_ns=0, monotonic_ns=0, offset_us=0, uncertainty_us=0))

    class Connection:
        def __init__(self):
            self.frames = iter([('TEXT', next(messages())['text']), ('NORMAL_CLOSE', None)])
        def receive(self, *, timeout):
            return next(self.frames)
        def close(self):
            pass

    args = dict(history_root=history, run_id='resume', segment_id='9' * 32,
                clock_record=measurement, clock_record_pin=seal(canonical(measurement)),
                approved_clock_source='fixture', started_utc='2026-12-09T00:00:00Z',
                connect=lambda *args, **kwargs: Connection(), utc_ns=lambda: 0, monotonic_ns=lambda: 0,
                sleep=lambda _: None, stop=lambda: False)
    with pytest.raises(ValueError, match='LIVE_RESTART_INVENTORY_SCOPE'):
        capture_session(root, prior_segments={}, prior_segments_pin=seal(canonical({})), **args)
    previous = spool.read_bytes()
    spool.write_bytes(b'substitution')
    with pytest.raises(ValueError, match='LIVE_RESTART_INTERRUPTED_PIN'):
        capture_session(root, prior_segments=scope, prior_segments_pin=seal(canonical(scope)), **args)
    spool.write_bytes(previous)
    manifest = capture_session(root, prior_segments=scope, prior_segments_pin=seal(canonical(scope)), **args)
    assert manifest['evidence']['prior_segments'][0]['state'] == 'INTERRUPTED'
    assert spool.read_bytes() == previous
    assert not (root / f'{identity}.finalized.json').exists()
    assert not history.exists()


def test_finalized_indicators_recompute_from_retained_raw(tmp_path):
    pa = pytest.importorskip('pyarrow')
    from aql.observation.btc_live_indicators import STEP, indicators
    from aql.observation.btc_live_segment import _decode

    root = tmp_path / 'capture'
    root.mkdir()
    events = []
    for index in [*range(54), 55]:
        opened = index * STEP
        text = json.dumps(dict(stream='btcusdt@kline_15m', data=dict(
            e='kline', s='BTCUSDT', E=opened + STEP - 1, k=dict(s='BTCUSDT', i='15m', x=True,
                t=opened, T=opened + STEP - 1, h=str(102 + index), l=str(100 + index), c=str(101 + index)))))
        events.append(dict(text=text, session='fixture', local_receive_utc=index,
                           local_receive_monotonic=index, processing_time_utc=index))
    segment = write_segment(root, 'a' * 32, events, clock(), history_root=tmp_path / 'unopened')
    retained = pa.Codec('zstd').decompress(next(root.glob('*.zst')).read_bytes(),
                                          segment['raw_bytes']).to_pybytes()
    reproduced = indicators(_decode(json.loads(line)['text'])[1] for line in retained.splitlines())
    assert reproduced == segment['indicators']
    assert segment['gaps'] == [[54 * STEP, 55 * STEP]]
    assert reproduced[-1]['regime'] == 'UNKNOWN'
