import json

import pytest

from aql.observation import btc_live_continuous as continuous
from aql.observation.btc_live_indicators import STEP
from aql.warehouse.storage import canonical, seal


def test_one_connection_across_54_segments_preserves_ema_and_boundary_records(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    root = tmp_path / 'live'
    root.mkdir()
    backup = tmp_path / 'backup'
    backup.mkdir()
    monkeypatch.setattr(continuous, 'MAX_MESSAGES', 1)
    payloads = []
    for index in range(54):
        opened = index * STEP
        payloads.append(json.dumps(dict(stream='btcusdt@kline_15m', data=dict(
            e='kline', s='BTCUSDT', E=opened + STEP - 1, k=dict(
                s='BTCUSDT', i='15m', x=True, t=opened, T=opened + STEP - 1,
                o=str(101 + index), h=str(102 + index), l=str(100 + index), c=str(101 + index),
                f=0, L=0, n=1, v='1', q='1', V='0', Q='0', B='0')))))
    frames = iter([*(('TEXT', text) for text in payloads), ('NORMAL_CLOSE', None)])
    connections = []

    class Socket:
        def receive(self, *, timeout):
            return next(frames)

        def close(self):
            pass

    def connect(*_args, **_kwargs):
        connections.append(True)
        return Socket()

    def measure(session):
        return dict(source='fixture', synchronized=True, measurement=dict(
            session=session, utc_ns=0, monotonic_ns=0, offset_us=0, uncertainty_us=0))

    plan = dict(run_id='fixture', run_duration_ns=900_000_000_000, segment_duration_ns=60_000_000_000, backup_root=str(backup))
    inventory = continuous.collect_stream(
        root, history_root=tmp_path / 'original', prior_segments={}, prior_segments_pin=seal(canonical({})),
        plan=plan, plan_pin=seal(canonical(plan)), measure=measure, connect=connect,
        utc_ns=lambda: 0, monotonic_ns=lambda: 0, sleep=lambda _: None, stop=lambda: False)
    assert len(connections) == 1
    assert sum('manifest_sha256' in value for value in inventory.values()) == 54
    candles = []
    for identity in (key for key, value in inventory.items() if 'manifest_sha256' in value):
        raw = json.loads((root / f'{identity}.capture.ndjson').read_bytes())
        candles.append(raw['text'])
    assert candles == payloads
    last = json.loads((root / f'{identity}.finalized.json').read_bytes())
    assert last['indicators'][0]['ema50'] is not None
    assert last['indicators'][0]['regime'] == 'UPTREND'
    from aql.observation.btc_live_retention import restart_manifest
    pin = seal(canonical(inventory))
    restart_manifest(root, run_id='other', prior_segments=inventory, prior_segments_pin=pin,
                     started_utc='2026-12-09T00:00:00Z')
    assert (backup / f'{identity}.transport.ndjson').read_bytes() == (root / f'{identity}.transport.ndjson').read_bytes()
    assert (backup / f'{identity}.run.json').read_bytes() == (root / f'{identity}.run.json').read_bytes()
    (root / f'{identity}.transport.ndjson').write_bytes(b'substituted')
    with pytest.raises(ValueError, match='LIVE_RESTART_FINALIZED_PIN'):
        restart_manifest(root, run_id='other', prior_segments=inventory, prior_segments_pin=pin,
                         started_utc='2026-12-09T00:00:00Z')


def test_mid_connection_clock_refresh_refuses_drift_and_retains_evidence(tmp_path):
    pytest.importorskip('pyarrow')
    from aql.observation.btc_live_clock import InvalidClock

    root = tmp_path / 'live'
    root.mkdir()
    now = 0
    samples = []
    payload = json.dumps(dict(stream='btcusdt@aggTrade', data=dict(
        e='aggTrade', s='BTCUSDT', E=1, a=1, f=1, l=1, T=1, p='1', q='2', m=False, M=True)))

    class Connection:
        def receive(self, *, timeout):
            nonlocal now
            if now == 0:
                now = 1
                return 'TEXT', payload
            now += 10_000_000_000
            return 'PING', b'ping'

        def pong(self, payload):
            assert payload == b'ping'

        def close(self):
            pass

    def measure(session):
        samples.append(now)
        return dict(source='fixture', synchronized=True, measurement=dict(
            session=session, utc_ns=now, monotonic_ns=now, uncertainty_us=0,
            offset_us=0 if len(samples) == 1 else 200_000))

    plan = dict(run_id='clock-fixture', run_duration_ns=600_000_000_000,
                segment_duration_ns=400_000_000_000)
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        continuous.collect_stream(
            root, history_root=tmp_path / 'original', prior_segments={}, prior_segments_pin=seal(canonical({})),
            plan=plan, plan_pin=seal(canonical(plan)), measure=measure,
            connect=lambda *_a, **_k: Connection(), utc_ns=lambda: now, monotonic_ns=lambda: now,
            sleep=lambda _: None, stop=lambda: False)
    assert len(samples) == 2
    assert 'INVALID_CLOCK' in next(root.glob('*.transport.ndjson')).read_text()
    assert payload == json.loads(next(root.glob('*.capture.ndjson')).read_bytes())['text']
    assert not list(root.glob('*.finalized.json'))
