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
