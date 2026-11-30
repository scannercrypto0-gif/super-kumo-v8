"""Publish a bounded, detached snapshot for a witnessed 15-minute close."""
from __future__ import annotations

from contextlib import closing
from hashlib import file_digest
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from tools.realtime_market_feed.atlas_integration import project_feed_window
from tools.realtime_market_feed.native_consumers import _safe_generated_path
from tools.realtime_market_feed.service import Store


STEP = 900_000
MINUTE = 60_000
MAX_BARS = 96


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def publish_close_snapshot(source, target, *, symbol, start_ms, close_ms, cutoff_ms,
                           producer_code_sha256):
    """Copy only one authorized window, without running a collector or changing source."""
    _need(symbol == "BTCUSDT" and all(type(v) is int for v in (start_ms, close_ms, cutoff_ms))
          and 0 <= start_ms < close_ms <= cutoff_ms
          and start_ms % STEP == close_ms % STEP == 0
          and 8 <= (close_ms - start_ms) // STEP <= MAX_BARS, "CLOSE_SNAPSHOT_WINDOW")
    source = _safe_generated_path(source, generated=False)
    target = _safe_generated_path(target, generated=False)
    _need(source.is_file() and source != target and source.parent != target.parent
          and target.parent.is_dir(), "CLOSE_SNAPSHOT_PATH")
    deadline = monotonic() + 8
    with TemporaryDirectory(prefix=".close-snapshot-", dir=target.parent) as temp:
        stage = Path(temp) / "feed.sqlite"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as upstream:
            upstream.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
            upstream.execute("BEGIN")
            args = (symbol, start_ms, close_ms)
            expected = (close_ms - start_ms) // MINUTE
            bars = upstream.execute(
                "SELECT * FROM final_bar WHERE symbol=? AND interval='1m' AND open_ms>=? AND open_ms<? ORDER BY open_ms",
                args).fetchall()
            lineage = upstream.execute(
                "SELECT * FROM final_bar_lineage WHERE symbol=? AND interval='1m' AND open_ms>=? AND open_ms<?",
                args).fetchall()
            witnesses = upstream.execute(
                """SELECT * FROM final_bar_commit_witness WHERE symbol=? AND interval='1m'
                   AND open_ms>=? AND open_ms<? AND commit_return_observed_at_ms<=?""",
                (*args, cutoff_ms)).fetchall()
            _need(len(bars) == len(lineage) == len(witnesses) == expected,
                  "CLOSE_SNAPSHOT_WAIT_MISSING_OR_LATE_MINUTE")
            gaps = upstream.execute(
                """SELECT 1 FROM open_gap WHERE symbol=? AND interval='1m'
                   AND status='OPEN' AND end_ms>? AND start_ms<? LIMIT 1""", args).fetchone()
            _need(gaps is None, "CLOSE_SNAPSHOT_OPEN_GAP")
            conflicts = upstream.execute(
                "SELECT detail FROM service_event WHERE kind='FINAL_BAR_CONFLICT' AND detail LIKE ?",
                (symbol + ":%",))
            for (detail,) in conflicts:
                part = detail.split(":", 1)[1]
                _need(part.isdecimal() and not start_ms <= int(part) < close_ms,
                      "CLOSE_SNAPSHOT_CONFLICT")
            runs = [upstream.execute("""SELECT run_id,producer_code_sha256,symbols_json,
                        requested_observe_seconds,started_ms,stopped_ms,config_sha256,
                        source_id,started_monotonic_ms,stopped_monotonic_ms
                        FROM service_run WHERE run_id=?""", (run_id,)).fetchone()
                    for run_id in sorted({row[4] for row in witnesses})]
            _need(runs and all(row and row[1] == producer_code_sha256 for row in runs)
                  and monotonic() < deadline, "CLOSE_SNAPSHOT_PRODUCER_OR_BUDGET")
        store = Store(stage)
        with closing(store.db) as db:
            with db:
                db.executemany("INSERT INTO final_bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", bars)
                db.executemany("INSERT INTO final_bar_lineage VALUES(?,?,?,?,?)", lineage)
                db.executemany("INSERT INTO final_bar_commit_witness VALUES(?,?,?,?,?,?)", witnesses)
                db.executemany("INSERT INTO service_run VALUES(?,?,?,?,?,?,?,?,?,?)", runs)
            _need(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
                  "CLOSE_SNAPSHOT_JOURNAL")
        # Reuse the production proof reader to validate the detached bytes.
        project_feed_window(stage, symbol=symbol, start_ms=start_ms, end_ms=close_ms,
                            now_ms=cutoff_ms, expected_producer_code_sha256=producer_code_sha256,
                            max_bars=expected, require_commit_witness=True)
        with stage.open("rb") as stream:
            pin = file_digest(stream, "sha256").hexdigest()
        try:
            os.link(stage, target)
        except FileExistsError:
            _safe_generated_path(target, generated=False)
            with target.open("rb") as stream:
                _need(file_digest(stream, "sha256").hexdigest() == pin,
                      "CLOSE_SNAPSHOT_IMMUTABLE_CONFLICT")
    return {"status": "CLOSE_SNAPSHOT_READY", "sha256": pin,
            "minute_count": expected, "close_exclusive_ms": close_ms, "orders": 0}
