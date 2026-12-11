import pytest

from aql.observation.btc_live_segment import ENDPOINT
from aql.observation.btc_live_transport import TransportInterrupted, capture_frames


def test_retries_then_fails_with_bounded_backoff():
    calls, sleeps, events = [], [], []

    def connect(url, *, timeout):
        calls.append((url, timeout))
        raise TransportInterrupted('fixture')

    with pytest.raises(TransportInterrupted):
        capture_frames(connect, monotonic=lambda: sum(sleeps), sleep=sleeps.append,
                       stop=lambda: False, record=lambda *row: events.append(row),
                       observe=lambda _: pytest.fail('unexpected text'))
    assert sleeps == [1, 2, 4]
    assert calls == [(ENDPOINT, 10)] * 4
    assert sum(row[0] == 'DISCONNECTED_GAP_OPEN' for row in events) == 4


def test_echoes_ping_and_closes_single_transport():
    frames = iter([('PING', b'payload'), ('TEXT', '{}'), ('NORMAL_CLOSE', None)])
    pongs, received, closes = [], [], []

    class Socket:
        def receive(self, *, timeout):
            assert 0 < timeout <= 1
            return next(frames)

        def pong(self, raw):
            pongs.append(raw)

        def close(self):
            closes.append(True)

    capture_frames(lambda *_args, **_kwargs: Socket(), monotonic=lambda: 0,
                   sleep=lambda _: pytest.fail('unexpected retry'), stop=lambda: False,
                   record=lambda *_: None, observe=received.append)
    assert pongs == [b'payload'] and received == ['{}'] and closes == [True]


def test_public_connector_pins_endpoint_and_disables_redirects(monkeypatch):
    import websocket

    from aql.observation.btc_live_transport import connect_public_stream

    calls = []

    class Socket:
        def close(self, *, timeout):
            assert timeout == 1

    monkeypatch.setattr(websocket, 'create_connection',
                        lambda url, **options: calls.append((url, options)) or Socket())
    with pytest.raises(ValueError, match='LIVE_ENDPOINT_POLICY'):
        connect_public_stream('wss://unexpected.invalid', timeout=10)
    connection = connect_public_stream(ENDPOINT, timeout=10)
    connection.close()
    assert calls == [(ENDPOINT, dict(timeout=10, redirect_limit=0, http_proxy_host=None))]


def test_reconnect_records_bounds_without_claiming_gap_recovery():
    events, sleeps, messages = [], [], []
    scripts = iter([[('TEXT', 'first'), ('ABNORMAL_CLOSE', None)],
                    [('TEXT', 'second'), ('NORMAL_CLOSE', None)]])

    class Connection:
        def __init__(self, script):
            self.script = iter(script)
        def receive(self, *, timeout):
            return next(self.script)
        def close(self):
            pass

    capture_frames(lambda *_a, **_k: Connection(next(scripts)), monotonic=lambda: sum(sleeps),
                   sleep=sleeps.append, stop=lambda: False,
                   record=lambda *row: events.append(row), observe=messages.append)
    assert messages == ['first', 'second']
    assert ('DISCONNECTED_GAP_OPEN', 0) in events
    assert ('RECONNECTED_GAP_UNRESOLVED', {'start': 0, 'end': 1}) in events
