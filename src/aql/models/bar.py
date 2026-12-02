"""
AQL MarketBar model — G1-WP01-MVP
Aligns with 09_DATA_SCHEMAS.md: symbol, interval, bar_close, bar_open, OHLCV,
is_final, ingested_at, source.
State labels per execution order:
  RECEIVED → LOCAL_COMMITTED → PERSISTED → RECOVERED → UNRESOLVED_DATA_GAP
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from enum import Enum
import re
from typing import Optional


class BarValidationError(ValueError):
    """Invalid candle prices, volume or timestamps."""


_INTERVAL_UNITS_MS = {"s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_BINANCE_REST_INTERVALS = frozenset((
    "1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h",
    "8h", "12h", "1d", "3d", "1w", "1M",
))
_PRICE_FIELDS = ("open", "high", "low", "close", "volume")
_TIME_FIELDS = ("bar_open", "bar_close", "interval")
_CHECKSUM_FIELDS = (*_PRICE_FIELDS, *_TIME_FIELDS, "symbol", "is_final", "source")


def binance_interval_ms(interval: str) -> int:
    if not isinstance(interval, str) or not re.fullmatch(r"[1-9][0-9]*[smhdw]", interval):
        raise BarValidationError(f"Unsupported interval: {interval}")
    return int(interval[:-1]) * _INTERVAL_UNITS_MS[interval[-1]]


def binance_grid_origin_ms(interval: str) -> int:
    return 4 * _INTERVAL_UNITS_MS["d"] if interval.endswith("w") else 0


def _validate_times(bar_open, bar_close, interval, *, scheduled=False):
    if type(bar_open) is not int or type(bar_close) is not int or not 0 <= bar_open <= bar_close:
        raise BarValidationError("Bar requires ordered nonnegative integer millisecond timestamps")
    if interval == "1M":
        try:
            epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
            opened = epoch + timedelta(milliseconds=bar_open)
            first = opened.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
            width = (next_month - first).days * _INTERVAL_UNITS_MS["d"]
        except (OverflowError, ValueError):
            raise BarValidationError("Bar timestamps exceed the monthly calendar") from None
        aligned = opened == first
    else:
        width = binance_interval_ms(interval)
        aligned = (bar_open - binance_grid_origin_ms(interval)) % width == 0
    if bar_close - bar_open != width - 1:
        raise BarValidationError("Bar close must equal the interval end minus one millisecond")
    if scheduled and not aligned:
        raise BarValidationError("Bar opening is off the Binance UTC interval grid")


def _validate_prices(open_price, high, low, close, volume):
    for name, value in zip(_PRICE_FIELDS, (open_price, high, low, close, volume)):
        try:
            finite = type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            finite = False
        if name == "volume":
            if not finite or value < 0:
                raise BarValidationError("Bar volume must be finite and nonnegative")
        elif not finite or value <= 0:
            raise BarValidationError(f"Bar {name} must be finite and positive")
    if high < max(open_price, close):
        raise BarValidationError("Bar high must be at least max(open, close)")
    if low > min(open_price, close):
        raise BarValidationError("Bar low must be at most min(open, close)")


class BarState(str, Enum):
    RECEIVED = "RECEIVED"
    LOCAL_COMMITTED = "LOCAL_COMMITTED"
    PERSISTED = "PERSISTED"
    RECOVERED = "RECOVERED"
    UNRESOLVED_DATA_GAP = "UNRESOLVED_DATA_GAP"


@dataclass
class MarketBar:
    """
    Canonical G1 MarketBar.
    Only bars with is_final=True and bar_close <= decision_cutoff are usable
    for decision-making (G0-TIME-01 / 09_DATA_SCHEMAS.md).
    Construction and candle field updates validate OHLCV and interval duration.
    """
    # Identity
    symbol: str          # e.g. "BTCUSDT"
    interval: str        # e.g. "1m"
    bar_open: int        # kline open time — ms epoch UTC (Binance: k.t)
    bar_close: int       # kline close time — ms epoch UTC (Binance: k.T)

    # OHLCV
    open: float
    high: float
    low: float
    close: float
    volume: float

    # Temporal integrity (TIME-01)
    is_final: bool       # Binance k.x — True only when the bar is complete
    source: str          # "binance_ws" | "binance_rest_recovery"
    ingested_at: int     # local wall-clock when message was received — ms epoch UTC
    committed_at: Optional[int] = None  # LEGACY pre-COMMIT attempt marker; not completion proof.
    # New completion evidence is a separate Core journal receipt; wire fields/checksum unchanged.

    # Pipeline state
    state: BarState = BarState.RECEIVED

    # Integrity
    checksum: Optional[str] = None  # SHA-256 of canonical fields

    def __post_init__(self) -> None:
        _validate_times(self.bar_open, self.bar_close, self.interval)
        _validate_prices(self.open, self.high, self.low, self.close, self.volume)

    def __setattr__(self, name, value):
        # Initialization validates the complete candle in __post_init__.
        # Mutations validate the candidate first so failures leave the old value.
        if name in self.__dict__:
            if name in _PRICE_FIELDS:
                _validate_prices(*(value if field == name else getattr(self, field)
                                   for field in _PRICE_FIELDS))
            elif name in _TIME_FIELDS:
                _validate_times(*(value if field == name else getattr(self, field)
                                  for field in _TIME_FIELDS))
        super().__setattr__(name, value)
        if name in _CHECKSUM_FIELDS and "checksum" in self.__dict__:
            super().__setattr__("checksum", None)

    def __delattr__(self, name):
        if name in _CHECKSUM_FIELDS:
            raise AttributeError(f"Cannot delete candle field {name}")
        super().__delattr__(name)

    def stable_key(self) -> str:
        """Stable idempotency key: symbol + interval + bar_open (unique per bar)."""
        return f"{self.symbol}:{self.interval}:{self.bar_open}"

    def compute_checksum(self) -> str:
        """SHA-256 over canonical payload fields (excluding state/timestamps)."""
        payload = {
            "symbol": self.symbol,
            "interval": self.interval,
            "bar_open": self.bar_open,
            "bar_close": self.bar_close,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "is_final": self.is_final,
            "source": self.source,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()

    def verified_checksum(self) -> str:
        """Recompute before writing, accepting missing legacy checksum values."""
        checksum = self.compute_checksum()
        if self.checksum not in (None, "", checksum):
            raise ValueError("Bar checksum mismatch")
        return checksum

    def with_checksum(self) -> "MarketBar":
        self.checksum = self.compute_checksum()
        return self

    def to_dict(self) -> dict:
        d = asdict(self)
        d["state"] = self.state.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "MarketBar":
        """Read legacy records with optional metadata omitted and validate candle facts.

        Historical opens need not align to the REST grid, but prices, volume,
        timestamp order and inclusive interval duration must be valid.
        """
        d = dict(d)
        d["state"] = BarState(d.get("state", "RECEIVED"))
        return cls(**d)

    @classmethod
    def from_binance_ws_kline(cls, k: dict) -> "MarketBar":
        """
        Parse from Binance WebSocket kline payload (the 'k' sub-object).
        Reference: https://developers.binance.com/docs/binance-spot-api-docs/web-socket-streams#klinecandlestick-streams
        """
        now_ms = int(time.time() * 1000)
        bar = cls(
            symbol=k["s"],
            interval=k["i"],
            bar_open=int(k["t"]),
            bar_close=int(k["T"]),
            open=float(k["o"]),
            high=float(k["h"]),
            low=float(k["l"]),
            close=float(k["c"]),
            volume=float(k["v"]),
            is_final=bool(k["x"]),
            source="binance_ws",
            ingested_at=now_ms,
            state=BarState.RECEIVED,
        )
        return bar.with_checksum()

    @classmethod
    def from_binance_rest_kline(
        cls, row: list, symbol: str, interval: str, *, request_started_ms: int,
    ) -> "MarketBar":
        """
        Parse from Binance REST /api/v3/klines row.
        Row format: [open_time, open, high, low, close, volume, close_time, ...]
        REST reports a scheduled close and requires a pre-request clock sample.
        An in-flight snapshot cannot age into finality while being processed.
        """
        if type(request_started_ms) is not int or request_started_ms < 0:
            raise BarValidationError("REST request_started_ms must be a nonnegative integer")
        if not isinstance(interval, str) or interval not in _BINANCE_REST_INTERVALS:
            raise BarValidationError(f"Unsupported Binance REST interval: {interval}")
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            raise BarValidationError("Malformed Binance REST kline row")
        if any(type(value) not in (str, int, float) for value in row[1:6]):
            raise BarValidationError("Malformed Binance REST OHLCV field")
        bar_open, bar_close = row[0], row[6]
        _validate_times(bar_open, bar_close, interval, scheduled=True)
        now_ms = int(time.time() * 1000)
        finality_cutoff_ms = min(now_ms, request_started_ms)
        is_final = bar_close < finality_cutoff_ms
        bar = cls(
            symbol=symbol,
            interval=interval,
            bar_open=bar_open,
            bar_close=bar_close,
            open=float(row[1]),
            high=float(row[2]),
            low=float(row[3]),
            close=float(row[4]),
            volume=float(row[5]),
            is_final=is_final,
            source="binance_rest_recovery",
            ingested_at=now_ms,
            state=BarState.RECOVERED if is_final else BarState.RECEIVED,
        )
        return bar.with_checksum()
