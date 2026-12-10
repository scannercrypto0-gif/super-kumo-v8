"""
AQL Gap Recovery — G1-WP01-MVP

Uses Binance REST /api/v3/klines to recover final bars missed during
WebSocket disconnection.

Rules (execution order §D):
- Recovery is idempotent: re-fetching an already-stored bar is a no-op.
- RECOVERED bars are distinguished from RECEIVED bars via source + state fields.
- A bar retrieved via recovery is NOT treated as having been available to the
  system at an earlier time (TIME-01 / no retroactive backdating).
- UNRESOLVED_DATA_GAP: a gap that cannot be filled (e.g. gap pre-dates
  available REST history, or REST returns fewer bars than expected).

Weight accounting:
  X-MBX-USED-WEIGHT-1M is the CUMULATIVE rolling 1-minute window weight
  across ALL requests from this IP — it is NOT the cost of a single request.
  Per Binance docs, GET /api/v3/klines costs KLINES_WEIGHT_PER_REQUEST=2 per
  call.  We track cost as (requests_made * KLINES_WEIGHT_PER_REQUEST) and
  separately record last_seen_window_weight for observability.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import List, Optional

import urllib.request
import urllib.parse
import json
import urllib.error
from .rest_budget import SHARED_REST_BUDGET

from ..g1_integrity import ContentConflictError, content, fingerprint
from ..models.bar import MarketBar, binance_grid_origin_ms, binance_interval_ms

logger = logging.getLogger(__name__)

# Binance REST base (public, no API key required for market data)
BINANCE_REST_BASE = "https://api.binance.com"

# REST weight per Binance docs (2024-12):
# GET /api/v3/klines  weight = 2 per request (IP weight)
# IP rate limit:      6000 weight/min (X-MBX-USED-WEIGHT-1M header shows cumulative)
KLINES_WEIGHT_PER_REQUEST = 2
MAX_KLINES_PER_REQUEST = 1000
MAX_RECOVERY_REQUESTS = 8
HTTP_REQUEST_TIMEOUT_S = 5

# Headroom: stop fetching if we calculate we'd exceed this threshold.
# This is per-session cost, not the window total shown in the header.
MAX_SESSION_WEIGHT = 1200  # 20% of 6000 limit; conservative


@dataclass
class RecoveryReport:
    symbol: str
    interval: str
    gap_start_ms: int
    gap_end_ms: int
    expected_bars: int
    recovered_bars: int
    already_stored: int
    unresolved: int
    missing_opens: list        # exact bar_open timestamps that were expected but not received
    status: str  # "NONE" | "FULL" | "PARTIAL" | "UNRESOLVED_DATA_GAP" | "HTTP_ERROR"
    weight_cost: int           # cost = requests_made * KLINES_WEIGHT_PER_REQUEST
    last_seen_window_weight: int  # last X-MBX-USED-WEIGHT-1M value (cumulative, for observation)
    http_error: Optional[str]  # set when REST fetch failed entirely
    remaining_start_ms: Optional[int] = None  # clipped continuation
    remaining_end_ms: Optional[int] = None


# Kept as an alias for existing archive, collector and journal callers.
_binance_interval_ms = binance_interval_ms


def _align_to_grid(ts_ms: int, interval_ms: int, direction: str, origin: int) -> int:
    offset = ts_ms - origin
    if direction == "ceil":
        offset += interval_ms - 1
    return origin + (offset // interval_ms) * interval_ms


def _fetch_klines(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    limit: int = MAX_KLINES_PER_REQUEST,
) -> tuple[list, int]:
    """
    Fetch klines from Binance REST.

    Returns (rows, window_weight) where:
      rows          — raw Binance kline rows
      window_weight — value of X-MBX-USED-WEIGHT-1M header (cumulative window,
                      NOT the cost of this individual request)
    """
    params = {
        "symbol": symbol,
        "interval": interval,
        "startTime": str(start_ms),
        "endTime": str(end_ms),
        "limit": str(limit),
    }
    url = f"{BINANCE_REST_BASE}/api/v3/klines?" + urllib.parse.urlencode(params)
    logger.debug("REST klines fetch: %s", url)

    req = urllib.request.Request(url, headers={"User-Agent": "AQL-G1-MVP/0.1"})
    SHARED_REST_BUDGET.acquire(KLINES_WEIGHT_PER_REQUEST)
    try:
        response = urllib.request.urlopen(req, timeout=HTTP_REQUEST_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        if exc.code in (418, 429):
            try:
                retry = float(exc.headers.get("Retry-After", 60))
            except (TypeError, ValueError):
                retry = 60
            if not math.isfinite(retry) or retry < 0:
                retry = 60
            SHARED_REST_BUDGET.cooldown(retry)
        raise RuntimeError(f"Binance public REST HTTP {exc.code}") from None
    with response as resp:
        # This is the CUMULATIVE rolling-window weight, not the request cost.
        window_weight = int(resp.headers.get("X-MBX-USED-WEIGHT-1M", 0))
        data = json.loads(resp.read())

    SHARED_REST_BUDGET.observe(window_weight)
    if not isinstance(data, list):
        raise ValueError("Unexpected kline response")
    return data, window_weight


def _keep_recovered_bar(recovered: dict[int, MarketBar], bar: MarketBar) -> None:
    prior = recovered.get(bar.bar_open)
    if prior is None:
        recovered[bar.bar_open] = bar
        return
    original, incoming = content(prior), content(bar)
    if original != incoming:
        raise ContentConflictError({
            "stable_key": bar.stable_key(),
            "original_content_digest": fingerprint(original),
            "incoming_content_digest": fingerprint(incoming),
        }, message=f"Conflicting REST bar content: {bar.stable_key()}")


def recover_gap(
    symbol: str,
    interval: str,
    gap_start_ms: int,
    gap_end_ms: int,
    existing_keys: set,
    *, include_existing: bool = False,
) -> tuple[List[MarketBar], RecoveryReport]:
    """
    Fetch all final bars in [gap_start_ms, gap_end_ms] from Binance REST.

    existing_keys: set of bar_open timestamps already in the journal/store
                   (used to count already_stored; not used to skip fetch,
                   because we still need to verify the full set).

    Returns (bars_to_insert, report).
    bars_to_insert excludes bars already in existing_keys (idempotent).
    include_existing=True returns fetched existing bars too for content validation;
    report coverage/new-versus-existing accounting remains unchanged.

    Weight accounting: cost tracked as requests_made * KLINES_WEIGHT_PER_REQUEST.
    The header X-MBX-USED-WEIGHT-1M (cumulative window weight) is recorded
    separately for observability only.
    """
    interval_ms = _binance_interval_ms(interval)
    origin = binance_grid_origin_ms(interval)
    gap_end_ms = min(gap_end_ms, int(time.time() * 1000))

    # Align gap boundaries to bar grid for accurate expected-count calculation.
    # Gap start: first bar boundary at or after gap_start_ms
    # Gap end:   last fully-closed bar boundary at or before gap_end_ms
    aligned_start = _align_to_grid(gap_start_ms, interval_ms, "ceil", origin)
    original_end = gap_end_ms
    # A bounded job never materializes an unbounded missing-opportunity list.
    # A clipped range is explicitly unresolved; next restart rediscovers it.
    gap_end_ms = min(gap_end_ms, aligned_start + 8000 * interval_ms)
    aligned_end = _align_to_grid(gap_end_ms, interval_ms, "floor", origin)

    # Expected number of bars on the aligned grid.
    # A bar at boundary T is fully closed if T + interval_ms <= gap_end_ms.
    expected = max(0, (aligned_end - aligned_start) // interval_ms)
    if aligned_end <= aligned_start:
        expected = 0

    recovered: dict[int, MarketBar] = {}
    conflicted_opens: set[int] = set()
    requests_made = 0
    last_seen_window_weight = 0
    http_error: Optional[str] = None
    cursor = aligned_start

    while cursor < aligned_end and expected > 0 and requests_made < MAX_RECOVERY_REQUESTS:
        # Safety: stop if we've used too much of our self-imposed budget.
        session_cost = requests_made * KLINES_WEIGHT_PER_REQUEST
        if session_cost >= MAX_SESSION_WEIGHT:
            logger.warning(
                "Gap recovery: reached session weight budget (%d >= %d), stopping.",
                session_cost, MAX_SESSION_WEIGHT,
            )
            break

        request_started_ms = int(time.time() * 1000)
        try:
            rows, window_weight = _fetch_klines(
                symbol, interval, cursor, aligned_end
            )
            requests_made += 1
            last_seen_window_weight = window_weight
        except Exception as exc:
            http_error = str(exc)
            logger.warning("REST fetch failed (traceable): %s", http_error)
            break

        if not rows:
            break

        last_open = None
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 7 or type(row[0]) is not int:
                logger.debug("Skipping malformed REST kline shape or opening timestamp")
                continue
            opened = row[0]
            if not aligned_start <= opened < aligned_end or (opened - origin) % interval_ms:
                continue
            if opened >= cursor:
                last_open = opened if last_open is None else max(last_open, opened)
            elif opened not in recovered:
                continue
            if opened in conflicted_opens:
                continue
            scheduled_close = opened + interval_ms - 1
            if type(row[6]) is not int or row[6] != scheduled_close:
                logger.debug("Skipping invalid REST close timestamp for open=%d", opened)
                continue
            if scheduled_close >= request_started_ms:
                continue
            try:
                bar = MarketBar.from_binance_rest_kline(
                    row, symbol, interval, request_started_ms=request_started_ms,
                )
            except (ValueError, TypeError, OverflowError):
                logger.debug("Skipping invalid REST kline for open=%d", opened)
                continue
            if not bar.is_final:
                continue
            try:
                _keep_recovered_bar(recovered, bar)
            except ContentConflictError as exc:
                del recovered[opened]
                conflicted_opens.add(opened)
                logger.warning("%s; treating this open as an unresolved gap", exc)

        if len(rows) < MAX_KLINES_PER_REQUEST or last_open is None:
            break
        cursor = last_open + interval_ms

    all_bars = list(recovered.values())

    # Build the exact set of bar_open timestamps we EXPECTED to receive.
    # Comparing this to what we actually collected catches interior gaps and
    # off-grid extras that a simple row-count comparison misses.
    expected_opens: set = set()
    if expected > 0:
        for i in range(expected):
            expected_opens.add(aligned_start + i * interval_ms)

    fetched_opens: set = {b.bar_open for b in all_bars}
    missing_opens: set = expected_opens - fetched_opens          # bars we should have but don't
    unresolved = len(missing_opens)

    # Separate new bars from already-stored ones
    recovered_new = [b for b in all_bars if b.bar_open not in existing_keys]
    already_stored = len(all_bars) - len(recovered_new)

    if expected == 0 and unresolved == 0:
        # A recovery window with no eligible closed bars is a no-op, not a
        # partial recovery. Keep genuine missing bars and request failures
        # distinguishable below.
        status = "NONE"
    elif unresolved > 0:
        status = "UNRESOLVED_DATA_GAP"
    elif expected > 0 and not missing_opens:
        status = "FULL"
    else:
        status = "PARTIAL"

    # Keep the clipped remainder explicit without materializing >8000 timestamps.
    # The caller may schedule bounded continuation; this slice is never FULL.
    if original_end > gap_end_ms:
        remaining_start_ms = gap_end_ms
        remaining_end_ms = original_end
        remaining_count = max(0, (_align_to_grid(remaining_end_ms, interval_ms, "floor")
                                  - _align_to_grid(remaining_start_ms, interval_ms, "ceil")) // interval_ms)
        status = "UNRESOLVED_DATA_GAP"
        unresolved += remaining_count
        expected += remaining_count
    else:
        remaining_start_ms = None
        remaining_end_ms = None
    weight_cost = requests_made * KLINES_WEIGHT_PER_REQUEST

    # If REST fetch errored and we have unresolved bars, force status to HTTP_ERROR
    if http_error and unresolved > 0:
        status = "HTTP_ERROR"

    report = RecoveryReport(
        symbol=symbol,
        interval=interval,
        gap_start_ms=gap_start_ms,
        gap_end_ms=gap_end_ms,
        expected_bars=expected,
        recovered_bars=len(all_bars),
        already_stored=already_stored,
        unresolved=unresolved,
        missing_opens=sorted(missing_opens),
        status=status,
        weight_cost=weight_cost,
        last_seen_window_weight=last_seen_window_weight,
        http_error=http_error,
        remaining_start_ms=remaining_start_ms,
        remaining_end_ms=remaining_end_ms,
    )

    logger.info(
        "Gap recovery: symbol=%s interval=%s expected=%d recovered=%d "
        "already_stored=%d unresolved=%d missing=%s status=%s "
        "weight_cost=%d window_weight=%d http_error=%s",
        symbol, interval, expected, len(all_bars),
        already_stored, unresolved, sorted(missing_opens), status,
        weight_cost, last_seen_window_weight, http_error,
    )

    return (all_bars if include_existing else recovered_new), report
