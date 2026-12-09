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
