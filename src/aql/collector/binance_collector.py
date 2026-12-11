"""
AQL Binance Collector — G1-WP01-MVP

WebSocket kline stream for Binance Spot public market data.
No API keys required (public endpoint).

Pipeline:
  Binance WebSocket → DurableJournal.commit() → OperationalStore.upsert()

Telemetry tracked per execution order §A:
  - source timestamps (Binance k.t / k.T)
  - local ingested_at (wall-clock on message receipt)
  - committed_at (after journal fsync)
  - ws_message_count, final_bar_count, duplicate_count, error_count
"""
from __future__ import annotations

import json
import logging
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

import websocket  # websocket-client

from ..journal.durable_journal import DurableJournal
from ..models.bar import BarState, MarketBar
from ..storage.operational_store import OperationalStore
from ..g1_integrity import ContentConflictError, propagate_conflict

logger = logging.getLogger(__name__)

# Binance WebSocket stream URL (public, no auth)
WS_BASE = "wss://stream.binance.com:9443/ws"

# Reconnect config
MAX_RECONNECT_ATTEMPTS = 10
RECONNECT_BACKOFF_S = [1, 2, 4, 8, 16, 30, 30, 30, 30, 30]


@dataclass
class CollectorMetrics:
    ws_message_count: int = 0
    final_bar_count: int = 0
    non_final_bar_count: int = 0
    duplicate_count: int = 0
    journal_commit_count: int = 0
    store_insert_count: int = 0
    error_count: int = 0
    reconnect_count: int = 0
    last_bar_open: Optional[int] = None
    last_ingested_at: Optional[int] = None
    last_committed_at: Optional[int] = None  # legacy pre-COMMIT marker
    last_commit_return_observed_at: Optional[int] = None
    latency_ws_to_commit_return_samples: list = field(default_factory=list)
    source_clock_skew_ms: Optional[int] = None
    first_connect_at: Optional[int] = None
    disconnect_at: Optional[int] = None
    # Latency tracking (ms)
    latency_ws_to_commit_samples: list = field(default_factory=list)

    def avg_latency_ws_to_commit_ms(self) -> Optional[float]:
        if not self.latency_ws_to_commit_samples:
            return None
        return sum(self.latency_ws_to_commit_samples) / len(self.latency_ws_to_commit_samples)


class BinanceCollector:
    """
    Streams BTCUSDT 1m klines from Binance WebSocket.
    - Distinguishes final vs non-final bars (k.x field).
    - Commits final bars to DurableJournal (fsync boundary).
    - Upserts from journal to OperationalStore (idempotent).
    - Records all temporal fields per TIME-01.
    - Tracks gap window on disconnect for gap recovery.
    """

    def __init__(
        self,
        symbol: str,
        interval: str,
        journal: DurableJournal,
        store: OperationalStore,
        max_bars: Optional[int] = None,
        *, on_persisted=None, public_market_only=False,
    ):
        # The finite v2 source has no live/legacy collector activation contract.
        # Reject configuration before any network or operational-store effect.
        from ..delivery.authority import register_legacy_writer
        register_legacy_writer(journal, 'collector')
        self.symbol = symbol.upper()
        self.interval = interval
        self.journal = journal
        self.store = store
        self.max_bars = max_bars
        self.on_persisted = on_persisted
        self.public_market_only = public_market_only
        self.background_persistence = False
        self.health_state = "CONNECTING"
        self.clock_tolerance_ms = 5000
        self.clock_uncertain = False
        self.metrics = CollectorMetrics()
        self._stop_event = threading.Event()
        self._ws: Optional[websocket.WebSocketApp] = None
        # Track disconnect window for gap recovery
        self.gap_start_ms: Optional[int] = None
        self.gap_end_ms: Optional[int] = None
        # Keep the committed-bar watermark across connections so a replay
        # or a newly committed older bar cannot restore the retry budget.
        self._latest_committed_open: Optional[int] = None
        self._session_made_progress = False

    def _stream_name(self) -> str:
        return f"{self.symbol.lower()}@kline_{self.interval}"

    def _on_message(self, ws, message: str) -> None:
        try:
            self.metrics.ws_message_count += 1
            data = json.loads(message)

            if "k" not in data:
                return

            if "E" in data and not self.public_market_only:
                skew = int(data["E"]) - int(time.time() * 1000)
                self.metrics.source_clock_skew_ms = skew
                if skew > self.clock_tolerance_ms:
                    self.health_state = "CLOCK_UNCERTAIN"
                    self.clock_uncertain = True
                    raise ValueError("Source event is ahead of local clock; temporal eligibility denied")
            k = data["k"]
            if type(k.get("x")) is not bool:
                raise ValueError("Invalid candle finality flag")
            bar = MarketBar.from_binance_ws_kline(k)
            if bar.symbol != self.symbol or bar.interval != self.interval:
                raise ValueError("Unexpected stream identity")

            if not bar.is_final:
                self.metrics.non_final_bar_count += 1
                return

            if self.public_market_only:
                event_ms = data.get("E")
                if type(event_ms) is not int:
                    raise ValueError("Public finalized candle is missing an integer event time")
                skew = event_ms - bar.ingested_at
                self.metrics.source_clock_skew_ms = skew
                if event_ms < bar.bar_close or abs(skew) > self.clock_tolerance_ms:
                    self.clock_uncertain = True
                    raise ValueError("Public finalized candle clock or event time outside tolerance")
                if bar.ingested_at <= bar.bar_close:
                    # Exchange has already finalized the candle, but local UTC
                    # has not crossed the close. Accept only after real time
                    # advances; the original arrival skew remains in metrics.
                    delay_ms = bar.bar_close - bar.ingested_at + 2
                    time.sleep(delay_ms / 1000)
                    bar.ingested_at = int(time.time() * 1000)

            if bar.bar_close >= bar.ingested_at:
                self.clock_uncertain = True
                raise ValueError("Closed candle claims future close time")
            self.metrics.final_bar_count += 1
            self.metrics.last_ingested_at = bar.ingested_at

            # Commit to journal (fsync boundary)
            committed = self.journal.commit(bar)
            previous = self.metrics.last_bar_open
            if previous is not None:
                from ..recovery.gap_recovery import _binance_interval_ms
                next_open = previous + _binance_interval_ms(self.interval)
                if bar.bar_open > next_open:
                    self.gap_start_ms = min(self.gap_start_ms if self.gap_start_ms is not None else next_open, next_open)
                    self.gap_end_ms = max(self.gap_end_ms or 0, bar.bar_open)
            self.metrics.last_bar_open = max(previous if previous is not None else bar.bar_open, bar.bar_open)
            advances_watermark = committed and (
                self._latest_committed_open is None
                or bar.bar_open > self._latest_committed_open
            )
            if advances_watermark:
                self._latest_committed_open = bar.bar_open
            if committed:
                self.metrics.journal_commit_count += 1
                committed_at = bar.committed_at
                self.metrics.last_committed_at = committed_at
                proof = self.journal.commit_receipt(bar.stable_key())
                if type(proof) is dict and proof.get("version") == 1:
                    observed = proof["commit_return_observed_at_ms"]
                    self.metrics.last_commit_return_observed_at = observed
                    self.metrics.latency_ws_to_commit_return_samples.append(observed-bar.ingested_at)
                    self.metrics.latency_ws_to_commit_return_samples[:] = self.metrics.latency_ws_to_commit_return_samples[-1000:]

                # Latency: ingested_at → committed_at
                if committed_at and bar.ingested_at:
                    lat = committed_at - bar.ingested_at
                    self.metrics.latency_ws_to_commit_samples.append(lat)
                    if len(self.metrics.latency_ws_to_commit_samples) > 1000:
                        self.metrics.latency_ws_to_commit_samples = \
                            self.metrics.latency_ws_to_commit_samples[-500:]
            else:
                self.metrics.duplicate_count += 1

            # Upsert to operational store (idempotent)
            if not self.background_persistence:
                if self.store.upsert(bar):
                    self.metrics.store_insert_count += 1
                self.journal.mark_persisted(bar.stable_key())
                if self.on_persisted is not None:
                    self.on_persisted()
            self.health_state = "STREAMING"
            if advances_watermark:
                self._session_made_progress = True

            if self.max_bars and self.metrics.journal_commit_count >= self.max_bars:
                logger.info("Reached max_bars=%d, stopping.", self.max_bars)
                self._stop_event.set()
                ws.close()

        except ContentConflictError as exc:
            self.metrics.error_count += 1
            self.health_state = "CONTENT_CONFLICT"
            try:
                propagate_conflict(exc,self.journal,self.store)
            except Exception:
                logger.exception("Conflict mirror failed; journal/stream remains ineligible")
            logger.error("Conflicting candle quarantined: %s",exc.stable_key)
        except Exception as exc:
            self.metrics.error_count += 1
            logger.error("on_message error: %s", exc, exc_info=True)

    def _on_error(self, ws, error) -> None:
        self.metrics.error_count += 1
        self.health_state = "DEGRADED"
        logger.warning("WebSocket error: %s", error)

    def _on_close(self, ws, close_status_code, close_msg) -> None:
        self.health_state = "DISCONNECTED"
        self.metrics.disconnect_at = int(time.time() * 1000)
        if self.metrics.last_bar_open is not None:
            self.gap_start_ms = min(self.gap_start_ms if self.gap_start_ms is not None else self.metrics.last_bar_open, self.metrics.last_bar_open)
        logger.info(
            "WebSocket closed: code=%s msg=%s gap_start=%s",
            close_status_code, close_msg, self.gap_start_ms,
        )

    def _on_open(self, ws) -> None:
        self.health_state = "CONNECTED"
        if self.metrics.first_connect_at is None:
            self.metrics.first_connect_at = int(time.time() * 1000)
        # Record gap end when we reconnect (gap window now closed)
        if self.gap_start_ms is not None:
            self.gap_end_ms = int(time.time() * 1000)
            logger.info(
                "Reconnected. Gap window: %d → %d (%d ms)",
                self.gap_start_ms,
                self.gap_end_ms,
                self.gap_end_ms - self.gap_start_ms,
            )
        logger.info("WebSocket connected: %s", self._stream_name())

    def run(self, timeout_s: Optional[float] = None) -> CollectorMetrics:
        """
        Run the collector synchronously.  Returns metrics on completion.
        timeout_s: stop after this many seconds (useful for tests / 10-min run).
        """
        from ..delivery.authority import register_legacy_writer
        register_legacy_writer(self.journal, 'collector-run')
        base = "wss://data-stream.binance.vision:443/ws" if self.public_market_only else WS_BASE
        url = f"{base}/{self._stream_name()}"
        self._stop_event.clear()
        _, self._latest_committed_open = self.journal.get_committed_range(
            self.symbol, self.interval
        )

        def _run_ws():
            attempt = 0
            while not self._stop_event.is_set():
                self._session_made_progress = False
                try:
                    ws = websocket.WebSocketApp(
                        url,
                        on_message=self._on_message,
                        on_error=self._on_error,
                        on_close=self._on_close,
                        on_open=self._on_open,
                    )
                    self._ws = ws
                    ws.run_forever(
                        sslopt={"cert_reqs": ssl.CERT_REQUIRED},
                        ping_interval=20,
                        ping_timeout=10,
                    )
                except Exception as exc:
                    logger.error("WS run_forever raised: %s", exc)

                if self._stop_event.is_set():
                    break

                if self._session_made_progress:
                    attempt = 0

                attempt += 1
                if attempt >= MAX_RECONNECT_ATTEMPTS:
                    logger.error("Max reconnect attempts reached.")
                    break

                backoff = RECONNECT_BACKOFF_S[min(attempt - 1, len(RECONNECT_BACKOFF_S) - 1)]
                logger.info("Reconnecting in %ds (attempt %d)...", backoff, attempt)
                self.metrics.reconnect_count += 1
                self._stop_event.wait(backoff)

        t = threading.Thread(target=_run_ws, daemon=True)
        t.start()

        deadline = time.monotonic() + timeout_s if timeout_s is not None else None
        try:
            while t.is_alive():
                if self._stop_event.is_set():
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    logger.info("Timeout reached, stopping collector.")
                    self._stop_event.set()
                    if self._ws:
                        self._ws.close()
                    break
                time.sleep(0.5)
        except KeyboardInterrupt:
            logger.info("KeyboardInterrupt, stopping.")
            self._stop_event.set()
            if self._ws:
                self._ws.close()

        t.join(timeout=5)
        return self.metrics

    def stop(self) -> None:
        self._stop_event.set()
        if self._ws:
            self._ws.close()
