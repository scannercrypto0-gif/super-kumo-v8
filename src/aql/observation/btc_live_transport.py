"""Pinned public transport lifecycle, driven by an injectable frame transport."""

from collections import deque

from aql.observation.btc_live_segment import ENDPOINT
from aql.warehouse.storage import need

HANDSHAKE_SECONDS = 10
PING_DEADLINE_SECONDS = 45
ROTATE_SECONDS = 23 * 3600 + 55 * 60
ATTEMPT_WINDOW_SECONDS = 300
ATTEMPT_LIMIT = 12
BACKOFF_SECONDS = (1, 2, 4)


class TransportInterrupted(OSError):
    """A disconnect or timeout with uncertain coverage."""


def capture_frames(connect, *, monotonic, sleep, stop, record, observe):
    """Run the pinned lifecycle and hand text frames to the capture sink.

    A transport implements receive(timeout), pong(payload), and close().
    Rate-limit and other terminal refusals propagate. Only explicit transport
    interruptions are retried. The recorder must persist lifecycle evidence.
    """
    for payload in iter_capture_frames(connect, monotonic=monotonic, sleep=sleep, stop=stop, record=record):
        observe(payload)


def iter_capture_frames(connect, *, monotonic, sleep, stop, record, attempt_history=None, tick=lambda: None):
    """Yield public messages with transport ownership scoped to iteration."""
    attempts = deque() if attempt_history is None else attempt_history
    failures = 0
    gap_start = None
    while not stop():
        now = monotonic()
        while attempts and now - attempts[0] >= ATTEMPT_WINDOW_SECONDS:
            attempts.popleft()
        need(len(attempts) < ATTEMPT_LIMIT, 'LIVE_CONNECTION_BUDGET')
        attempts.append(now)
        connection = None
        try:
            connection = connect(ENDPOINT, timeout=HANDSHAKE_SECONDS)
            started = last_ping = monotonic()
            record('CONNECTED', started)
            if gap_start is not None:
                record('RECONNECTED_GAP_UNRESOLVED', {'start': gap_start, 'end': started})
                gap_start = None
            while not stop():
                tick()
                now = monotonic()
                ping_remaining = PING_DEADLINE_SECONDS - (now - last_ping)
                remaining = ROTATE_SECONDS - (now - started)
                if ping_remaining <= 0:
                    raise TransportInterrupted('LIVE_PING_DEADLINE')
                if remaining <= 0:
                    record('ROTATION_COVERAGE_UNVERIFIED', now)
                    break
                frame, payload = connection.receive(timeout=min(ping_remaining, remaining, 1))
                if frame == 'PING':
                    connection.pong(payload)
                    last_ping = monotonic()
                elif frame == 'TEXT':
                    yield payload
                elif frame == 'SHUTDOWN':
                    record('SERVER_SHUTDOWN', payload)
                    record('ROTATION_COVERAGE_UNVERIFIED', monotonic())
                    break
                elif frame == 'NORMAL_CLOSE':
                    record('GRACEFUL_CLOSE_COVERAGE_UNVERIFIED', monotonic())
                    return
                elif frame == 'ABNORMAL_CLOSE':
                    raise TransportInterrupted('LIVE_ABNORMAL_CLOSE')
                else:
                    need(frame in ('PONG', 'IDLE'), 'LIVE_UNEXPECTED_FRAME')
                if frame in ('PING', 'TEXT'):
                    failures = 0
        except TransportInterrupted:
            disconnected = monotonic()
            if gap_start is None:
                gap_start = disconnected
            record('DISCONNECTED_GAP_OPEN', disconnected)
            if failures >= len(BACKOFF_SECONDS):
                raise
            delay = BACKOFF_SECONDS[failures]
            failures += 1
        else:
            delay = 0
        finally:
            if connection is not None:
                connection.close()
        if delay and not stop():
            record('RECONNECT_DELAY', delay)
            sleep(delay)


def connect_public_stream(endpoint, *, timeout):
    """Open the pinned public TLS endpoint with websocket-client.

    Transport errors are eligible for the bounded reconnect sequence. HTTP
    upgrade refusals propagate, including rate limits and bans.
    """
    import json

    import websocket

    need(endpoint == ENDPOINT and timeout == HANDSHAKE_SECONDS, 'LIVE_ENDPOINT_POLICY')
    try:
        socket = websocket.create_connection(ENDPOINT, timeout=HANDSHAKE_SECONDS,
                                             redirect_limit=0, http_proxy_host=None)
    except (websocket.WebSocketTimeoutException, websocket.WebSocketConnectionClosedException) as error:
        raise TransportInterrupted('LIVE_CONNECT_INTERRUPTED') from error

    class PublicConnection:
        def receive(self, *, timeout):
            socket.settimeout(timeout)
            try:
                opcode, frame = socket.recv_data_frame(control_frame=True)
            except websocket.WebSocketTimeoutException:
                return 'IDLE', None
            except (OSError, websocket.WebSocketConnectionClosedException) as error:
                raise TransportInterrupted('LIVE_RECEIVE_INTERRUPTED') from error
            if opcode == websocket.ABNF.OPCODE_PING:
                # recv_data_frame has already echoed the server payload.
                return 'PING', frame.data
            if opcode == websocket.ABNF.OPCODE_PONG:
                return 'PONG', None
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                normal = frame.data[:2] == b'\x03\xe8'
                return ('NORMAL_CLOSE' if normal else 'ABNORMAL_CLOSE'), None
            need(opcode == websocket.ABNF.OPCODE_TEXT, 'LIVE_UNEXPECTED_FRAME')
            text = frame.data.decode('utf-8')
            # Unknown envelopes still reach the raw capture and validation sink.
            try:
                obj = json.loads(text)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                data = obj.get('data', obj)
                if isinstance(data, dict) and data.get('e') == 'serverShutdown':
                    return 'SHUTDOWN', text
            return 'TEXT', text

        def pong(self, payload):
            # The library echoes pings as part of reading a control frame.
            return None

        def close(self):
            socket.close(timeout=1)

    return PublicConnection()
