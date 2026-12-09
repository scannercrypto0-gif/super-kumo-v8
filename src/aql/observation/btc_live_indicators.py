"""Versioned indicator computation over source-confirmed BTC spot candles."""

from collections import deque
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext

from aql.warehouse.storage import canonical, need, seal

STEP = 900_000
POLICY = (
    ('version', 'BTC_LIVE_INDICATORS_V1'),
    ('ema_fast', 20), ('ema_slow', 50), ('rsi', 14), ('atr', 14),
    ('regime_min_ema_spread_pct', '0.50'), ('regime_min_slow_change_pct', '0.20'),
    ('regime_slow_lookback', 4), ('warmup', 54), ('decimal_precision', 34),
)
POLICY_SHA256 = seal(canonical(POLICY))


def _number(value):
    need(type(value) is str and 0 < len(value) <= 48, 'LIVE_PRICE_FORMAT')
    number = Decimal(value)
    need(number.is_finite() and 0 < number <= 10**9, 'LIVE_PRICE_VALUE')
    return number


def indicators(candles):
    """Return one row per finalized candle. A missing interval resets all state.

    EMAs seed at the first close. Wilder averages seed at the arithmetic
    mean of the first fourteen deltas or true ranges. Flat RSI is 50.
    Regime combines the fast/slow spread with one hour of slow EMA change.
    """
    return _compute(candles)


def _compute(candles):
    previous_open = None
    results = []
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        for row in candles:
            opened = row['open_ms']
            need(type(opened) is int and opened >= 0 and opened % STEP == 0
                 and (previous_open is None or opened > previous_open)
                 and row['source_confirmed_close'] is True, 'LIVE_FINAL_CANDLE_REQUIRED')
            if previous_open is None or opened != previous_open + STEP:
                closes = deque(maxlen=5)
                gains, losses, ranges = [], [], []
                previous_close = fast = slow = atr = gain = loss = None
                count = 0
            high, low, close = (_number(row[key]) for key in ('high', 'low', 'close'))
            need(low <= close <= high, 'LIVE_CANDLE_RANGE')
            count += 1
            fast = close if fast is None else fast + (close - fast) * 2 / 21
            slow = close if slow is None else slow + (close - slow) * 2 / 51
            tr = high - low if previous_close is None else max(
                high - low, abs(high - previous_close), abs(low - previous_close))
            if atr is not None:
                atr = (13 * atr + tr) / 14
            else:
                ranges.append(tr)
                if len(ranges) == 14:
                    atr = sum(ranges) / 14
            if previous_close is not None:
                up, down = max(close - previous_close, 0), max(previous_close - close, 0)
                if gain is not None:
                    gain, loss = (13 * gain + up) / 14, (13 * loss + down) / 14
                else:
                    gains.append(up)
                    losses.append(down)
                    if len(gains) == 14:
                        gain, loss = sum(gains, Decimal(0)) / 14, sum(losses, Decimal(0)) / 14
            rsi = None if gain is None else 100 * gain / (gain + loss) if gain + loss else Decimal(50)
            closes.append(slow)
            regime = 'UNKNOWN'
            if count >= 54:
                spread = 100 * (fast / slow - 1)
                slope = 100 * (slow / closes[0] - 1)
                regime = 'SIDEWAYS'
                if spread >= Decimal('0.50') and slope >= Decimal('0.20'):
                    regime = 'UPTREND'
                elif spread <= Decimal('-0.50') and slope <= Decimal('-0.20'):
                    regime = 'DOWNTREND'
            previous_open, previous_close = opened, close
            results.append(dict(open_ms=opened, ema20=str(fast) if count >= 20 else None,
                       ema50=str(slow) if count >= 50 else None,
                       rsi14=str(rsi) if rsi is not None else None,
                       atr14=str(atr) if atr is not None else None, regime=regime,
                       indicator_policy_sha256=POLICY_SHA256))
    return results
