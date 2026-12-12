"""Bounded read-only Binance Spot market feed with durable SQLite state.

This is an engineering candidate. It never places orders and does not claim
provider-rights approval or production readiness.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import random
import sqlite3
import stat
import time
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import websocket

LOG = logging.getLogger("atlas.realtime_feed")
_WINDOWS = os.name == "nt"
WS_HOST = "data-stream.binance.vision"
MAX_SYMBOLS = 64
MAX_BACKOFF_SECONDS = 60
MIN_RECONNECT_INTERVAL_SECONDS = 15
MAX_SOCKET_AGE_SECONDS = 23 * 60 * 60 + 50 * 60
APP_MESSAGE_TIMEOUT_SECONDS = 45
FINAL_BAR_PROGRESS_TIMEOUT_SECONDS = 150
WATCHDOG_POLL_INTERVAL_SECONDS = 1
PING_INTERVAL_SECONDS = 20
PING_TIMEOUT_SECONDS = 10

# A code-pinned normalized producer attestation. It binds each newly inserted
# finalized bar to its event digest and exact normalized row. It is not a
# Binance signature or external origin proof; old rows are never backfilled.
LINEAGE_SCHEMA = "atlas.realtime-market-feed.normalized-bar-attestation.v1"
PRODUCER_ID = "atlas.realtime_market_feed.service.Store.ingest"
PRODUCER_CODE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def utc_ms() -> int:
    return time.time_ns() // 1_000_000


def normalize_symbols(value: str) -> list[str]:
    symbols = sorted({item.strip().lower() for item in value.split(",") if item.strip()})
    if not symbols or len(symbols) > MAX_SYMBOLS:
        raise ValueError("SYMBOL_COUNT_OUT_OF_RANGE")
    if any(not item.isalnum() or item != item.lower() for item in symbols):
        raise ValueError("INVALID_SYMBOL")
    return symbols


def make_url(symbols: list[str]) -> str:
    streams = []
    for symbol in symbols:
        streams.extend((f"{symbol}@trade", f"{symbol}@bookTicker", f"{symbol}@kline_1m"))
    return f"wss://{WS_HOST}/stream?streams=" + quote("/".join(streams), safe="@/")


class Store:
    def __init__(self, path: str | Path, *, bounded_report_root=None):
        self._bounded_reporter = None
        self._report_state = None
        self._report_blocked = False
        self._report_sequence = 0
        self._report_prior = None
        self._report_last_submitted_ms = None
        self._report_terminal_observed_ms = None
        self._report_terminal_sequence = None
        self._report_closed = False
        self._report_root = None if bounded_report_root is None else str(bounded_report_root)
        self._report_health = {"status":"DISABLED", "reason":"NOT_REQUESTED"}
        if bounded_report_root is not None:
            try:
                # A pinned historic consumer may have loaded another aql package.
                # Load our own fixed source helper without changing that module
                # cache or importing any monitoring publisher in the native process.
                import importlib.util
                helper_path = Path(__file__).resolve().parents[2]/"src"/"aql"/"optional_report.py"
                spec = importlib.util.spec_from_file_location("_atlas_native_optional_report", helper_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self._bounded_reporter = module.OptionalReportIsolation()
                self._report_health = {"status":"IDLE", "reason":None}
            except Exception:
                self._report_blocked = True
                self._report_health = {"status":"DEGRADED", "reason":"OPTIONAL_REPORT_HELPER_UNAVAILABLE"}
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS latest_quote(
          symbol TEXT PRIMARY KEY, bid TEXT NOT NULL, bid_qty TEXT NOT NULL,
          ask TEXT NOT NULL, ask_qty TEXT NOT NULL, update_id INTEGER NOT NULL,
          received_ms INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS latest_trade(
          symbol TEXT PRIMARY KEY, trade_id INTEGER NOT NULL, price TEXT NOT NULL,
          quantity TEXT NOT NULL, event_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL,
          buyer_is_maker INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS final_bar(
          symbol TEXT NOT NULL, interval TEXT NOT NULL, open_ms INTEGER NOT NULL,
          close_ms INTEGER NOT NULL, open TEXT NOT NULL, high TEXT NOT NULL,
          low TEXT NOT NULL, close TEXT NOT NULL, volume TEXT NOT NULL,
          trades INTEGER NOT NULL, received_ms INTEGER NOT NULL, payload_sha256 TEXT NOT NULL,
          PRIMARY KEY(symbol, interval, open_ms));
        CREATE TABLE IF NOT EXISTS open_gap(
          id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, interval TEXT NOT NULL,
          start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, reason TEXT NOT NULL,
          detected_ms INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
          UNIQUE(symbol, interval, start_ms, end_ms));
        CREATE TABLE IF NOT EXISTS service_event(
          id INTEGER PRIMARY KEY, run_id TEXT, at_ms INTEGER NOT NULL,
          monotonic_ms INTEGER, kind TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS final_bar_lineage(
          symbol TEXT NOT NULL, interval TEXT NOT NULL, open_ms INTEGER NOT NULL,
          receipt_json TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
          PRIMARY KEY(symbol, interval, open_ms));
        CREATE TABLE IF NOT EXISTS final_bar_commit_witness(
          symbol TEXT NOT NULL, interval TEXT NOT NULL, open_ms INTEGER NOT NULL,
          lineage_sha256 TEXT NOT NULL, run_id TEXT NOT NULL,
          commit_return_observed_at_ms INTEGER NOT NULL,
          PRIMARY KEY(symbol, interval, open_ms));
        CREATE TABLE IF NOT EXISTS service_run(
          run_id TEXT PRIMARY KEY, producer_code_sha256 TEXT NOT NULL,
          symbols_json TEXT NOT NULL, requested_observe_seconds INTEGER NOT NULL,
          started_ms INTEGER NOT NULL, stopped_ms INTEGER,
          config_sha256 TEXT, source_id TEXT,
          started_monotonic_ms INTEGER, stopped_monotonic_ms INTEGER);
        """)
        # In-place additive migration keeps prior observations readable while new
        # events are always tied to a run and a monotonic clock witness.
        event_columns = {r[1] for r in self.db.execute("PRAGMA table_info(service_event)")}
        if "run_id" not in event_columns:
            self.db.execute("ALTER TABLE service_event ADD COLUMN run_id TEXT")
        if "monotonic_ms" not in event_columns:
            self.db.execute("ALTER TABLE service_event ADD COLUMN monotonic_ms INTEGER")
        run_columns = {r[1] for r in self.db.execute("PRAGMA table_info(service_run)")}
        for name, kind in (("config_sha256","TEXT"),("source_id","TEXT"),
                           ("started_monotonic_ms","INTEGER"),("stopped_monotonic_ms","INTEGER")):
            if name not in run_columns:
                self.db.execute(f"ALTER TABLE service_run ADD COLUMN {name} {kind}")
        self.db.commit()
        self.active_run_id = None

    def event(self, kind: str, detail: str = "") -> None:
        with self.db:
            self.db.execute("""INSERT INTO service_event
                (run_id,at_ms,monotonic_ms,kind,detail) VALUES(?,?,?,?,?)""",
                (self.active_run_id,utc_ms(),time.monotonic_ns()//1_000_000,kind,detail[:300]))

    def begin_run(self, symbols: list[str], observe_seconds: int) -> str:
        run_id = uuid.uuid4().hex
        started = utc_ms()
        mono = time.monotonic_ns()//1_000_000
        source_id = "BINANCE_SPOT_PUBLIC_WEBSOCKET"
        config = {"schema":"atlas.realtime-market-feed.run-config.v1",
                  "source_id":source_id,"symbols":sorted(symbols),
                  "requested_observe_seconds":observe_seconds,
                  "interval":"1m","protocol":"atlas.realtime-market-feed.observation.v2"}
        config_sha = _sha256(_canonical(config))
        with self.db:
            self.db.execute("""INSERT INTO service_run
              (run_id,producer_code_sha256,symbols_json,requested_observe_seconds,
               started_ms,config_sha256,source_id,started_monotonic_ms)
              VALUES(?,?,?,?,?,?,?,?)""",
              (run_id,PRODUCER_CODE_SHA256,json.dumps(sorted(symbols),separators=(",",":")),
               observe_seconds,started,config_sha,source_id,mono))
        self.active_run_id = run_id
        if self._bounded_reporter is not None:
            self._report_state = dict(run_id=run_id, code_sha256=PRODUCER_CODE_SHA256,
                config_sha256=config_sha, committed_final_bars_this_run=0,
                gaps_detected_this_run=0, last_committed_ms=None,
                last_final_close_ms=None, last_receipt_sha256=None,
                last_source_event_sha256=None, hold_reason=None, run_stopped=False)
            self._publish_bounded(observed_ms=started)
        self.event("RUN_STARTED", "observation-v2")
        previous = self.db.execute("""SELECT run_id FROM service_run WHERE run_id<>?
            ORDER BY started_ms DESC LIMIT 1""",(run_id,)).fetchone()
        if previous:
            integrity = self.db.execute("PRAGMA quick_check").fetchone()[0]
            verified = 0
            for symbol in symbols:
                row = self.db.execute("""SELECT f.symbol,f.interval,f.open_ms,f.close_ms,
                    f.open,f.high,f.low,f.close,f.volume,f.trades,f.received_ms,
                    f.payload_sha256,l.receipt_json,l.receipt_sha256
                    FROM final_bar f JOIN final_bar_lineage l
                    ON l.symbol=f.symbol AND l.interval=f.interval AND l.open_ms=f.open_ms
                    WHERE f.symbol=? ORDER BY f.open_ms DESC LIMIT 1""",(symbol.upper(),)).fetchone()
                if not row:
                    break
                try:
                    body=json.loads(row[12])
                    source_digest=body.get("event_payload_sha256",body.get("response_row_sha256"))
                    canonical=_canonical(body)
                    valid=(row[12]==canonical.decode("utf-8") and _sha256(canonical)==row[13]
                        and body.get("provider")=="BINANCE" and body.get("market")=="SPOT"
                        and body.get("symbol")==row[0] and body.get("interval")==row[1]
                        and body.get("open_ms")==row[2] and body.get("close_ms")==row[3]
                        and body.get("available_at_ms")==row[10] and body.get("finality")=="FINAL"
                        and body.get("ohlcv")=={"o":row[4],"h":row[5],"l":row[6],"c":row[7],"v":row[8]}
                        and body.get("trades")==row[9] and source_digest==row[11])
                    if valid:
                        verified+=1
                except (TypeError,ValueError,json.JSONDecodeError):
                    break
            bars = self.db.execute("SELECT COUNT(*) FROM final_bar").fetchone()[0]
            if integrity == "ok" and bars > 0 and verified == len(symbols):
                self.event("RESTART_REPLAY_VERIFIED",
                    f"prior_run={previous[0]}:database_reopened:verified_symbol_rows={verified}")
        return run_id

    @property
    def reporting_health(self):
        if self._report_blocked and self._report_health.get("status") == "DEGRADED":
            return dict(self._report_health)
        if self._bounded_reporter is not None:
            try:
                return self._bounded_reporter.poll()
            except Exception:
                return {"status":"DEGRADED", "reason":"OPTIONAL_REPORT_HEALTH_UNAVAILABLE"}
        return dict(self._report_health)

    def close_reporting(self, timeout_seconds=1.5):
        reporter = self._bounded_reporter
        if reporter is None or self._report_closed:
            return
        self._report_closed = True
        deadline = time.monotonic() + max(0, min(float(timeout_seconds), 2))
        try:
            # Native stop is already committed. Give a healthy in-flight report
            # a bounded chance to finish before submitting the one terminal intent.
            # Do not queue routine snapshots, retry failed submissions, or reset
            # the publisher. Both publications share the original shutdown budget.
            while (self._report_terminal_observed_ms is not None
                   and self._report_terminal_sequence is None and not self._report_blocked):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if reporter.poll()["status"] != "IN_FLIGHT":
                    # The worker sets PUBLISHED shortly before its thread exits;
                    # a submit in that window is rejected as busy (dropped += 1)
                    # without publishing. Drain the single worker inside the same
                    # shutdown budget before the one terminal attempt. Joining is
                    # read-only on reporter state and never revives a dead worker.
                    worker = getattr(reporter, "_thread", None)
                    if worker is not None and worker.is_alive():
                        worker.join(timeout=remaining)
                        if worker.is_alive():
                            break
                    # The drain may have consumed the rest of the budget: never
                    # start a new worker after the shutdown deadline has passed.
                    if deadline - time.monotonic() <= 0:
                        break
                    sequence = self._publish_bounded(observed_ms=self._report_terminal_observed_ms, force=True)
                    if sequence is not None:
                        self._report_terminal_sequence = sequence
                        break
                time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        except Exception:
            self._report_blocked = True
            self._report_health = {"status":"DEGRADED", "reason":"OPTIONAL_REPORT_CLEANUP_UNCONFIRMED"}
        finally:
            try:
                readback_reserve = 0.05 if self._report_terminal_sequence is not None else 0
                reporter.close(max(0, deadline - time.monotonic() - readback_reserve))
                if self._report_terminal_observed_ms is not None and not self._report_blocked:
                    health = reporter.poll()
                    if not self._terminal_report_readback(health, deadline):
                        self._report_blocked = True
                        self._report_health = health if health.get("status") == "DEGRADED" else {
                            "status":"DEGRADED", "reason":"OPTIONAL_TERMINAL_REPORT_UNCONFIRMED"}
            except Exception:
                self._report_blocked = True
                self._report_health = {"status":"DEGRADED", "reason":"OPTIONAL_REPORT_CLEANUP_UNCONFIRMED"}
            if self._report_terminal_observed_ms is not None and self._report_blocked:
                LOG.warning("OPTIONAL_TERMINAL_REPORT_UNCONFIRMED reason=%s",
                            self._report_health.get("reason", "UNKNOWN"))

    def _terminal_report_readback(self, health, deadline):
        # Even a tiny read can block on filesystem I/O. Keep it off the native
        # shutdown path, with no retry, writes, or later health-state mutation.
        result = []
        def check():
            result.append(self._terminal_report_verified(health, deadline))
        if (self._report_terminal_sequence is None or health.get("status") != "PUBLISHED"
                or time.monotonic() >= deadline):
            return False
        thread = threading.Thread(target=check, name="atlas-terminal-readback", daemon=True)
        thread.start()
        thread.join(max(0, deadline - time.monotonic()))
        return (not thread.is_alive() and result == [True] and time.monotonic() < deadline)

    def _terminal_report_verified(self, health, deadline):
        sequence = self._report_terminal_sequence
        if sequence is None or health.get("status") != "PUBLISHED" or time.monotonic() >= deadline:
            return False
        result = health.get("result", {})
        run_id = self._report_state["run_id"]  # internally generated UUID
        name = f"realtime-{run_id}-{sequence:06d}.json"
        if result.get("sequence") != sequence or result.get("name") != name:
            return False
        try:
            target = Path(self._report_root).absolute() / name
            if ".." in target.parts:
                return False
            for parent in target.parents:
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                    return False
            def identity(st):
                return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            def windows_identity(st):
                # On Windows CPython, path ctime is birthtime, but handle
                # ctime is change time. Compare birthtime across APIs only.
                born = getattr(st, "st_birthtime_ns", None)
                if type(born) is not int:
                    raise ValueError("WINDOWS_BIRTHTIME_UNAVAILABLE")
                return (*identity(st)[:-1], born)
            def valid(st):
                return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
                        and 0 < st.st_size <= 8192 and not getattr(st, "st_file_attributes", 0) & 1024)
            expected = target.lstat()
            if not valid(expected) or time.monotonic() >= deadline:
                return False
            flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(os.open(target, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                cross_identity = windows_identity if _WINDOWS else identity
                if not valid(opened) or cross_identity(opened) != cross_identity(expected):
                    return False
                raw = stream.read(8193)
                if _WINDOWS:
                    handle_after = os.fstat(stream.fileno())
                    if (not valid(handle_after) or identity(opened) != identity(handle_after)
                            or windows_identity(opened) != windows_identity(handle_after)):
                        return False
            path_after = target.lstat()
            if (_WINDOWS and (not valid(path_after)
                    or windows_identity(expected) != windows_identity(path_after)
                    or windows_identity(handle_after) != windows_identity(path_after))):
                return False
            if (identity(expected) != identity(path_after) or len(raw) != expected.st_size
                    or _sha256(raw) != result.get("sha256")):
                return False
            doc = json.loads(raw)
            if type(doc) is not dict or raw != _canonical(doc):
                return False
            seal = doc.pop("report_sha256", None)
            return (seal == _sha256(_canonical(doc))
                    and doc.get("schema") == "aql.realtime.producer-bounded-report.v1"
                    and doc.get("run_id") == run_id and type(doc.get("sequence")) is int
                    and doc["sequence"] == sequence and doc.get("status") == "STOPPED"
                    and doc.get("run_stopped") is True
                    and doc.get("observation_ms") == self._report_terminal_observed_ms
                    and type(doc.get("orders")) is int and doc["orders"] == 0
                    and doc.get("trading_authority") == "NONE"
                    and doc.get("operational_24h_accepted") is False
                    and time.monotonic() < deadline)
        except (OSError, TypeError, ValueError, RecursionError):
            return False

    def _publish_bounded(self, *, observed_ms, force=False):
        if self._bounded_reporter is None or self._report_state is None or self._report_blocked:
            return
        try:
            health = self._bounded_reporter.poll()
            if health["status"] == "DEGRADED":
                self._report_health = dict(health)
                self._report_blocked = True
                LOG.warning("OPTIONAL_REPORT_STOPPED reason=%s", health.get("reason", "UNKNOWN"))
                return
            if (not force and self._report_last_submitted_ms is not None and
                    observed_ms-self._report_last_submitted_ms < 300_000):
                return
            snapshot = dict(self._report_state)
            kwargs = dict(report_root=self._report_root, protected_root=str(self.path.parent),
                state=snapshot, observed_ms=observed_ms,
                published_ms=max(observed_ms, utc_ms()), sequence=self._report_sequence,
                prior=self._report_prior)
            if self._bounded_reporter.submit("realtime", kwargs):
                sequence = self._report_sequence
                self._report_sequence += 1
                self._report_last_submitted_ms = observed_ms
                self._report_prior = {"state":snapshot, "observed_ms":observed_ms}
                return sequence
        except Exception:
            # Only this optional boundary is caught. Native DB/source/custody
            # validation above remains unchanged and is never reclassified.
            self._report_blocked = True
            self._report_health = {"status":"DEGRADED", "reason":"OPTIONAL_REPORT_SUBMISSION_FAILED"}

    def end_run(self, run_id: str) -> None:
        stopped = utc_ms()
        mono = time.monotonic_ns()//1_000_000
        with self.db:
            self.db.execute("""UPDATE service_run SET stopped_ms=?,stopped_monotonic_ms=?
                WHERE run_id=? AND stopped_ms IS NULL""",(stopped,mono,run_id))
        if (self._report_state is not None and self._report_state["run_id"] == run_id
                and self._report_terminal_observed_ms is None):
            self._report_state["run_stopped"] = True
            self._report_terminal_observed_ms = stopped
            self._report_terminal_sequence = self._publish_bounded(observed_ms=stopped, force=True)
        if self.active_run_id == run_id:
            self.active_run_id = None

    def ingest(self, raw: str, received_ms: int | None = None) -> str:
        received_ms = received_ms or utc_ms()
        envelope = json.loads(raw)
        data = envelope.get("data", envelope)
        kind = data.get("e")
        if kind is None and {"u", "b", "B", "a", "A"}.issubset(data):
            kind = "bookTicker"
        symbol = str(data.get("s", "")).upper()
        if not symbol:
            raise ValueError("MISSING_SYMBOL")
        if kind == "trade":
            trade_id, event_ms = int(data["t"]), int(data["T"])
            with self.db:
                self.db.execute("""INSERT INTO latest_trade VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(symbol) DO UPDATE SET trade_id=excluded.trade_id,
                    price=excluded.price,quantity=excluded.quantity,event_ms=excluded.event_ms,
                    received_ms=excluded.received_ms,buyer_is_maker=excluded.buyer_is_maker
                    WHERE excluded.trade_id > latest_trade.trade_id""",
                    (symbol,trade_id,str(data["p"]),str(data["q"]),event_ms,received_ms,int(bool(data["m"]))))
            return "trade"
        if kind == "bookTicker":
            bid, ask = data.get("b"), data.get("a")
            bid_qty, ask_qty = data.get("B"), data.get("A")
            update_id = int(data["u"])
            if not all(isinstance(v, str) and v for v in (bid, ask, bid_qty, ask_qty)):
                raise ValueError("INVALID_BOOK_TICKER")
            with self.db:
                self.db.execute("""INSERT INTO latest_quote VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(symbol) DO UPDATE SET bid=excluded.bid,bid_qty=excluded.bid_qty,
                    ask=excluded.ask,ask_qty=excluded.ask_qty,update_id=excluded.update_id,
                    received_ms=excluded.received_ms
                    WHERE excluded.update_id >= latest_quote.update_id""",
                    (symbol,bid,bid_qty,ask,ask_qty,update_id,received_ms))
            return "bookTicker"
        if kind == "kline":
            k = data.get("k") or {}
            if k.get("i") != "1m":
                raise ValueError("UNSUPPORTED_KLINE_INTERVAL")
            if not k.get("x"):
                return "provisional_ignored"
            opened, closed = int(k["t"]), int(k["T"])
            event_digest = _sha256(_canonical(data))
            ohlcv = {"o":str(k["o"]), "h":str(k["h"]), "l":str(k["l"]),
                     "c":str(k["c"]), "v":str(k["v"])}
            normalized = {
                "provider":"BINANCE", "market":"SPOT", "symbol":symbol,
                "interval":"1m", "open_ms":opened, "close_ms":closed,
                "available_at_ms":received_ms, "finality":"FINAL",
                "ohlcv":ohlcv, "trades":int(k["n"]),
                "event_payload_sha256":event_digest,
            }
            replay_identity = _sha256(_canonical({
                "provider":"BINANCE", "market":"SPOT", "symbol":symbol,
                "interval":"1m", "open_ms":opened, "close_ms":closed,
                "event_payload_sha256":event_digest,
            }))
            body = {
                "schema":LINEAGE_SCHEMA, "producer_id":PRODUCER_ID,
                "producer_code_sha256":PRODUCER_CODE_SHA256,
                **normalized, "replay_identity_sha256":replay_identity,
                "normalized_row_sha256":_sha256(_canonical(normalized)),
            }
            receipt_json = _canonical(body).decode("utf-8")
            receipt_sha = _sha256(_canonical(body))
            gap_inserted = False
            conflicted = False
            with self.db:
                previous = self.db.execute(
                    "SELECT open_ms FROM final_bar WHERE symbol=? AND interval='1m' ORDER BY open_ms DESC LIMIT 1",
                    (symbol,)).fetchone()
                if previous and opened > previous[0] + 60_000:
                    gap_cursor = self.db.execute("""INSERT OR IGNORE INTO open_gap
                      (symbol,interval,start_ms,end_ms,reason,detected_ms)
                      VALUES(?,'1m',?,?,?,?)""",
                      (symbol, previous[0]+60_000, opened, "MISSING_FINALIZED_MINUTES", received_ms))
                    gap_inserted = gap_cursor.rowcount == 1
                cur = self.db.execute("""INSERT OR IGNORE INTO final_bar VALUES
                  (?,'1m',?,?,?,?,?,?,?,?,?,?)""",
                  (symbol,opened,closed,ohlcv["o"],ohlcv["h"],ohlcv["l"],ohlcv["c"],
                   ohlcv["v"],normalized["trades"],received_ms,event_digest))
                existing = self.db.execute(
                    """SELECT close_ms,open,high,low,close,volume,trades
                       FROM final_bar WHERE symbol=? AND interval='1m' AND open_ms=?""",
                    (symbol,opened)).fetchone()
                candidate = (closed,ohlcv["o"],ohlcv["h"],ohlcv["l"],ohlcv["c"],
                             ohlcv["v"],normalized["trades"])
                lineage_verified = False
                if existing and tuple(existing) != candidate:
                    conflicted = True
                    self.db.execute("""INSERT INTO service_event
                        (run_id,at_ms,monotonic_ms,kind,detail) VALUES(?,?,?,?,?)""",
                        (self.active_run_id,received_ms,time.monotonic_ns()//1_000_000,
                         "FINAL_BAR_CONFLICT",symbol+":"+str(opened)))
                elif cur.rowcount == 1:
                    # Forward-only: legacy rows are never retrofitted on replay.
                    self.db.execute("""INSERT INTO final_bar_lineage
                      (symbol,interval,open_ms,receipt_json,receipt_sha256)
                      VALUES(?,'1m',?,?,?)""",
                      (symbol,opened,receipt_json,receipt_sha))
                    lineage_verified = True
                elif existing:
                    existing_state=self.db.execute("""SELECT received_ms,payload_sha256 FROM final_bar
                        WHERE symbol=? AND interval='1m' AND open_ms=?""",(symbol,opened)).fetchone()
                    prior = self.db.execute("""SELECT receipt_json,receipt_sha256
                        FROM final_bar_lineage WHERE symbol=? AND interval='1m' AND open_ms=?""",
                        (symbol,opened)).fetchone()
                    if prior and existing_state:
                        existing_received,existing_payload=existing_state
                        try:
                            body=json.loads(prior[0])
                            lineage_verified=(prior[0]==_canonical(body).decode("utf-8")
                                and prior[1]==_sha256(_canonical(body))
                                and body.get("symbol")==symbol and body.get("interval")=="1m"
                                and body.get("open_ms")==opened and body.get("close_ms")==closed
                                and body.get("available_at_ms")==existing_received
                                and body.get("ohlcv")=={"o":existing[1],"h":existing[2],"l":existing[3],"c":existing[4],"v":existing[5]} and body.get("trades")==existing[6]
                                and body.get("event_payload_sha256",body.get("response_row_sha256"))==existing_payload)
                        except (TypeError,ValueError,json.JSONDecodeError):
                            lineage_verified=False
                if lineage_verified:
                    self.db.execute("""INSERT INTO service_event
                        (run_id,at_ms,monotonic_ms,kind,detail) VALUES(?,?,?,?,?)""",
                        (self.active_run_id,received_ms,time.monotonic_ns()//1_000_000,
                         "FINAL_BAR_RECEIVED",symbol+":"+str(opened)))
            if cur.rowcount == 1 and lineage_verified and self.active_run_id is not None:
                # This clock is read after the bar/lineage transaction returns.
                # A crash before the separate witness commit leaves the bar
                # available for retrospective reads, but ineligible for research.
                observed = utc_ms()
                if observed >= received_ms and observed > closed:
                    try:
                        with self.db:
                            self.db.execute("""INSERT INTO final_bar_commit_witness
                              (symbol,interval,open_ms,lineage_sha256,run_id,commit_return_observed_at_ms)
                              VALUES(?,'1m',?,?,?,?)""",
                              (symbol, opened, receipt_sha, self.active_run_id, observed))
                    except sqlite3.Error:
                        LOG.exception("FINAL_BAR_COMMIT_WITNESS_WRITE_FAILED")
            if self._report_state is not None:
                if gap_inserted:
                    self._report_state["gaps_detected_this_run"] += 1
                if conflicted:
                    self._report_state["hold_reason"] = "FINAL_BAR_CONFLICT"
                if cur.rowcount == 1 and lineage_verified:
                    self._report_state["committed_final_bars_this_run"] += 1
                    self._report_state.update(last_committed_ms=received_ms,
                        last_final_close_ms=closed, last_receipt_sha256=receipt_sha,
                        last_source_event_sha256=event_digest)
                self._publish_bounded(observed_ms=received_ms, force=conflicted)
            # Only a committed, verified new row beyond the durable watermark
            # is progress. Duplicate/conflicting/out-of-order finals are traffic.
            if cur.rowcount == 1 and lineage_verified and (not previous or opened > previous[0]):
                return "final_bar"
            return "final_bar_no_progress"
        return "ignored"


class LiveService:
    def __init__(self, symbols: list[str], store: Store, stop_after_seconds: int = 0,
                 *, websocket_only: bool = False):
        self.symbols, self.store = symbols, store
        self.websocket_only = websocket_only
        self.stop_after_seconds = stop_after_seconds
        self.started = time.monotonic()
        self.last_attempt = 0.0
        self.attempts = 0
        self.stop = False
        self._recovery_lock = threading.Lock()
        self._recovering_symbols = set()
        self._recovery_threads = {}
        self._recovery_stopping = False
        self._recovery_last_attempt = {}
        self._progress_lock = threading.Lock()
        self._last_application_message = self.started
        self._last_final_bar = {symbol.upper(): self.started for symbol in symbols}

    def _reset_receive_progress(self, opened: float) -> None:
        with self._progress_lock:
            self._last_application_message = opened
            self._last_final_bar = {symbol.upper(): opened for symbol in self.symbols}

    def _note_application_message(self) -> None:
        with self._progress_lock:
            self._last_application_message = time.monotonic()

    def _note_final_bar(self, symbol: str) -> None:
        with self._progress_lock:
            if symbol in self._last_final_bar:
                self._last_final_bar[symbol] = time.monotonic()

    def _receive_stall_reason(self, now: float | None = None) -> str | None:
        now = time.monotonic() if now is None else now
        with self._progress_lock:
            if now - self._last_application_message >= APP_MESSAGE_TIMEOUT_SECONDS:
                return "APPLICATION_MESSAGE_SILENCE"
            stale = sorted(symbol for symbol, last in self._last_final_bar.items()
                           if now - last >= FINAL_BAR_PROGRESS_TIMEOUT_SECONDS)
        if stale:
            return "FINAL_BAR_PROGRESS_TIMEOUT:" + ",".join(stale[:8])
        return None

    def _watch_receive_progress(self, app, stop_event, result) -> None:
        while not stop_event.wait(WATCHDOG_POLL_INTERVAL_SECONDS):
            reason = self._receive_stall_reason()
            if reason is not None:
                result["reason"] = reason
                app.close()
                return

    def run(self) -> None:
        delay = 2.0
        while not self.stop:
            if self.stop_after_seconds and time.monotonic()-self.started >= self.stop_after_seconds:
                break
            wait = MIN_RECONNECT_INTERVAL_SECONDS - (time.monotonic()-self.last_attempt)
            if wait > 0:
                time.sleep(min(wait, 5))
                continue
            self.last_attempt = time.monotonic()
            self.attempts += 1
            opened = time.monotonic()
            self.store.event("CONNECTING", f"attempt={self.attempts}")
            close_events = []
            close_events_lock = threading.Lock()
            def record_close(_app, code, message):
                # app.close() may invoke this callback on the watchdog thread;
                # defer SQLite journaling until run_forever returns to owner.
                with close_events_lock:
                    close_events.append((code, str(message or "")[:40]))
            app = websocket.WebSocketApp(make_url(self.symbols),
                on_open=lambda _app: (self._reset_receive_progress(time.monotonic()),
                    self.store.event("CONNECTED", f"symbols={len(self.symbols)}")),
                on_message=lambda _app,msg: self._on_message(msg),
                on_error=lambda _app,err: self.store.event("SOCKET_ERROR", type(err).__name__),
                on_close=record_close)
            elapsed = time.monotonic()-self.started
            lifetime = MAX_SOCKET_AGE_SECONDS
            if self.stop_after_seconds:
                lifetime = min(lifetime, max(0.1, self.stop_after_seconds-elapsed))
            timer = threading.Timer(lifetime, app.close)
            timer.daemon = True
            timer.start()
            watchdog_stop = threading.Event()
            watchdog_result = {}
            watchdog = threading.Thread(target=self._watch_receive_progress,
                args=(app,watchdog_stop,watchdog_result),daemon=True)
            watchdog.start()
            try:
                app.run_forever(ping_interval=PING_INTERVAL_SECONDS,
                    ping_timeout=PING_TIMEOUT_SECONDS,
                    sslopt={"cert_reqs": 2, "check_hostname": True},
                    reconnect=0, skip_utf8_validation=False)
            except Exception as exc:
                self.store.event("SOCKET_EXCEPTION", type(exc).__name__)
            finally:
                watchdog_stop.set()
                watchdog.join(timeout=max(1.0, WATCHDOG_POLL_INTERVAL_SECONDS + 0.5))
                timer.cancel()
            with close_events_lock:
                pending_close_events = list(close_events)
            for code, message in pending_close_events:
                self.store.event("DISCONNECTED", str(code or "")[:40] + (":" + message if message else ""))
            if watchdog_result.get("reason"):
                self.store.event("RECEIVE_WATCHDOG_CLOSED", watchdog_result["reason"])
            lived = time.monotonic()-opened
            if lived >= MAX_SOCKET_AGE_SECONDS-1:
                self.store.event("PLANNED_ROTATION")
            if lived >= 300:
                delay = 2.0
            self.store.event("RECONNECT_WAIT", f"seconds={delay:.1f}")
            pause = delay + random.uniform(0, min(1.0, delay/4))
            if self.stop_after_seconds:
                pause = min(pause, max(0, self.stop_after_seconds-(time.monotonic()-self.started)))
            time.sleep(pause)
            delay = min(MAX_BACKOFF_SECONDS, delay*2)

    def _on_message(self, raw: str) -> None:
        self._note_application_message()
        try:
            outcome = self.store.ingest(raw)
            if outcome == "final_bar":
                envelope = json.loads(raw)
                data = envelope.get("data", envelope)
                symbol = str(data.get("s", "")).upper()
                if symbol:
                    self._note_final_bar(symbol)
                    self._queue_gap_recovery(symbol)
        except Exception as exc:
            self.store.event("MESSAGE_REJECTED", type(exc).__name__)
            LOG.exception("Rejected feed message")

    def _queue_gap_recovery(self, symbol: str) -> None:
        if self.websocket_only:
            return
        now = time.monotonic()
        with self._recovery_lock:
            if self._recovery_stopping or symbol in self._recovering_symbols:
                return
            last_attempt = self._recovery_last_attempt.get(symbol)
            if last_attempt is not None and now - last_attempt < 60:
                return
            self._recovery_last_attempt[symbol] = now
            self._recovering_symbols.add(symbol)
            worker = threading.Thread(target=self._recover_gaps, args=(symbol,), daemon=True)
            self._recovery_threads[symbol] = worker
            worker.start()

    def drain_recovery(self, timeout_seconds=30):
        """Stop admission and wait for already-owned REST workers to close SQLite."""
        deadline = time.monotonic() + timeout_seconds
        with self._recovery_lock:
            self._recovery_stopping = True
            workers = list(self._recovery_threads.values())
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        return not any(worker.is_alive() for worker in workers)

    def _recover_gaps(self, symbol: str) -> None:
        try:
            from tools.realtime_market_feed.backfill import recover_open_gaps
            recover_open_gaps(self.store.path, symbol, run_id=self.store.active_run_id)
        except Exception as exc:
            db = sqlite3.connect(self.store.path, timeout=10)
            try:
                with db:
                    db.execute("""INSERT INTO service_event
                        (run_id,at_ms,monotonic_ms,kind,detail) VALUES(?,?,?,?,?)""",
                        (self.store.active_run_id,utc_ms(),time.monotonic_ns()//1_000_000,
                         "GAP_BACKFILL_WORKER_ERROR",type(exc).__name__))
            finally:
                db.close()
            LOG.exception("Gap recovery worker failed")
        finally:
            with self._recovery_lock:
                self._recovering_symbols.discard(symbol)
                self._recovery_threads.pop(symbol, None)


def build_report(path: str | Path) -> dict:
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        trade = db.execute("SELECT * FROM latest_trade ORDER BY symbol").fetchall()
        quotes = db.execute("SELECT * FROM latest_quote ORDER BY symbol").fetchall()
        bars = db.execute("""SELECT symbol,open_ms,close_ms,close,received_ms FROM final_bar
                             WHERE (symbol,open_ms) IN
                             (SELECT symbol,MAX(open_ms) FROM final_bar GROUP BY symbol)
                             ORDER BY symbol""").fetchall()
        gaps = db.execute("""SELECT symbol,interval,start_ms,end_ms,reason,detected_ms
                             FROM open_gap WHERE status='OPEN' ORDER BY symbol,start_ms""").fetchall()
        events = db.execute("""SELECT at_ms,kind,detail FROM service_event
                               ORDER BY id DESC LIMIT 20""").fetchall()
        has_run_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_run'").fetchone()
        run = None
        if has_run_table:
            row = db.execute("""SELECT run_id,producer_code_sha256,symbols_json,
                requested_observe_seconds,started_ms,stopped_ms FROM service_run
                ORDER BY started_ms DESC LIMIT 1""").fetchone()
            if row:
                run = {"schema":"aql.realtime-market-feed.observation-run.v1",
                       "run_id":row["run_id"],"producer_code_sha256":row["producer_code_sha256"],
                       "symbols":json.loads(row["symbols_json"]),
                       "requested_observe_seconds":row["requested_observe_seconds"],
                       "started_ms":row["started_ms"],"stopped_ms":row["stopped_ms"]}
        return {"schema":"atlas.realtime-market-feed.report.v1","as_of_ms":utc_ms(),
                "trades":[dict(row) for row in trade],"quotes":[dict(row) for row in quotes],
                "latest_final_bars":[dict(row) for row in bars],
                "open_gaps":[dict(row) for row in gaps],"recent_events":[dict(row) for row in events],
                "observation":run,
                "readiness":"OBSERVED_ONLY" if trade and quotes and bars and not gaps else "NOT_READY",
                "orders":0,"trading_authority":"NONE"}
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="Persistent data directory on E:")
    parser.add_argument("--symbols", default="BTCUSDT", help="Comma-separated Spot symbols")
    parser.add_argument("--observe-seconds", type=int, default=0,
                        help="Optional bounded live check; zero means continuous")
    parser.add_argument("--websocket-only", action="store_true",
                        help="Keep missing minutes open; never attempt REST recovery")
    parser.add_argument("--report", action="store_true", help="Read-only local status report")
    parser.add_argument("--bounded-report-root",
                        help="Opt-in preexisting separate approved producer-report root")
    args = parser.parse_args()
    root = Path(args.root)
    if os.name == "nt" and root.drive.upper() != "E:":
        raise SystemExit("DATA_ROOT_MUST_BE_ON_E")
    if args.observe_seconds < 0 or args.observe_seconds > 86_400:
        raise SystemExit("OBSERVE_DURATION_OUT_OF_RANGE")
    symbols = normalize_symbols(args.symbols)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db_path = root / "market-feed.sqlite"
    if args.report:
        print(json.dumps(build_report(db_path),sort_keys=True))
        return
    store = Store(db_path, bounded_report_root=args.bounded_report_root)
    run_id = store.begin_run(symbols, args.observe_seconds)
    detail = f"symbols={len(symbols)}"
    if args.websocket_only:
        detail += ":rest_recovery=disabled"
    store.event("SERVICE_START", detail)
    live = LiveService(symbols, store, args.observe_seconds,
                       websocket_only=args.websocket_only)
    try:
        live.run()
    finally:
        recovery_drained = live.drain_recovery()
        if not recovery_drained:
            store.event("RECOVERY_DRAIN_TIMEOUT")
        store.event("SERVICE_STOP")
        try:
            store.end_run(run_id)
        finally:
            store.close_reporting()
            store.db.close()
        if not recovery_drained:
            raise RuntimeError("RECOVERY_DRAIN_TIMEOUT")


if __name__ == "__main__":
    main()
