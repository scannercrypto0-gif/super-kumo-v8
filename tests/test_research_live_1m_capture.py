import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import patch

from aql.research_live_1m_capture import (
    ENDPOINT, capture_live, main,
)

from tests.capture_authorization_fixture import CaptureAuthorizationTestCase


def frame(i):
    t = i * 60000
    return json.dumps({"e": "kline", "E": t + 60000, "s": "BTCUSDT",
        "k": {"t": t, "T": t + 59999, "s": "BTCUSDT", "i": "1m",
              "x": True, "o": "10", "h": "12", "l": "9",
              "c": "11", "v": "2"}}).encode()


class FakeConnection:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.closed = False
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)

    def recv_data(self, control_frame=False):
        assert control_frame
        return 1, next(self.frames)

    def close(self):
        self.closed = True


class LiveAdapterTest(CaptureAuthorizationTestCase):
    def test_no_network_without_explicit_authority(self):
        os.environ.pop("AQL_CAPTURE_AUTHORIZATION")
        with self.assertRaisesRegex(ValueError, "ORIGINAL_CAPTURE_AUTHORIZATION_REQUIRED"):
            capture_live(spool_dir="unused",
                         connection_factory=lambda *a, **kw: self.fail("network opened"))

    def test_cli_intent_does_not_authorize_capture(self):
        args = ["--spool-dir", "unused", "--authorize-original-1m-research-capture"]
        with patch("websocket.create_connection", side_effect=AssertionError("network opened")):
            for value in (None, "", "   "):
                with self.subTest(value=value):
                    if value is None:
                        os.environ.pop("AQL_CAPTURE_AUTHORIZATION")
                    else:
                        os.environ["AQL_CAPTURE_AUTHORIZATION"] = value
                    with self.assertRaisesRegex(ValueError, "ORIGINAL_CAPTURE_AUTHORIZATION_REQUIRED"):
                        main(args)

    def test_rejects_malformed_expired_wrong_scope_and_wrong_release(self):
        cases = (
            ("synthetic bare string", "FORMAT_INVALID"),
            (json.dumps(self.authorization | {"owner_decision": " "}), "FORMAT_INVALID"),
            (json.dumps(self.authorization | {"expires_at": "2020-01-01T00:00:00Z"}), "EXPIRED"),
            (json.dumps(self.authorization | {"scope": "other-capture"}), "SCOPE_MISMATCH"),
            (json.dumps(self.authorization | {"release_sha": "2" * 40}), "RELEASE_MISMATCH"),
        )
        for value, error in cases:
            with self.subTest(error=error), patch.dict(os.environ, {"AQL_CAPTURE_AUTHORIZATION": value}):
                with self.assertRaisesRegex(ValueError, f"ORIGINAL_CAPTURE_AUTHORIZATION_{error}"):
                    capture_live(spool_dir="unused",
                                 connection_factory=lambda *a, **kw: self.fail("network opened"))

    def test_injected_transport_seals_source_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = FakeConnection([frame(i) for i in range(5)])
            def connect(endpoint, **kwargs):
                self.assertEqual(endpoint, ENDPOINT)
                self.assertEqual(kwargs["timeout"], 5)
                return conn
            with patch("websocket.ABNF.OPCODE_TEXT", 1):
                result = capture_live(
                    spool_dir=Path(tmp),
                    frame_limit=5, connection_factory=connect,
                    monotonic=lambda: 0.0, clock_ms=lambda: 300001)
            self.assertEqual(result["frames"], 5)
            self.assertTrue(conn.closed)
            self.assertEqual(len(conn.timeouts), 5)
            self.assertTrue(Path(result["path"]).is_file())

    def test_failed_receive_closes_connection_without_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = FakeConnection([])
            with self.assertRaises(StopIteration):
                capture_live(spool_dir=Path(tmp),
                    frame_limit=1, connection_factory=lambda *a, **kw: conn,
                    monotonic=lambda: 0.0, clock_ms=lambda: 60001)
            self.assertTrue(conn.closed)
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
