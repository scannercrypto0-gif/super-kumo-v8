"""Causal BTC price regimes from complete four-hour UTC buckets."""

from bisect import bisect_right
from decimal import Context, Decimal, InvalidOperation, localcontext
from types import MappingProxyType

from aql.warehouse.gap_census import request_window
from aql.warehouse.storage import canonical, need, seal

MINUTE = 60_000
FOUR_HOURS = 240 * MINUTE
UNKNOWN = 'UNKNOWN'
REGIMES = ('R1_UPTREND', 'R2_DOWNTREND', 'R3_SIDEWAYS', UNKNOWN)
REGIME_V1 = MappingProxyType(dict(
    version='BTC_PRICE_REGIME_V1', bucket_ms=FOUR_HOURS, minute_census=240,
    fast_period=20, slow_period=50, slope_lag=6, warmup_bars=56,
    d_min_percent='0.50', s_min_percent='0.20', ema_alpha='2/(period+1)',
    seed='FIRST_CONTIGUOUS_VALID_CLOSE', decimal_precision=34,
    rounding='ROUND_HALF_EVEN', incomplete_bucket='RESET_TO_UNKNOWN',
))
REGIME_V1_SHA256 = seal(canonical(dict(REGIME_V1)))


def classify(distance, slope):
    d_min = Decimal(REGIME_V1['d_min_percent'])
    s_min = Decimal(REGIME_V1['s_min_percent'])
    if distance >= d_min and slope >= s_min:
        return REGIMES[0]
    if distance <= -d_min and slope <= -s_min:
        return REGIMES[1]
    return REGIMES[2]


def closed_labels(bars, start, end):
    """One label per four-hour boundary, with the boundary exclusive."""
    request_window(start, end)
    need(start % MINUTE == end % MINUTE == 0, 'BTC_REGIME_MINUTE_GRID')
    previous = start - MINUTE
    buckets = {}
    for opened, closed, _, _, _, close, _ in bars:
        need(type(opened) is int and type(closed) is int
             and start <= opened < end and opened > previous
             and opened % MINUTE == 0 and closed == opened + MINUTE - 1,
             'BTC_REGIME_MINUTE_IDENTITY')
        previous = opened
        boundary = (opened // FOUR_HOURS + 1) * FOUR_HOURS
        count, valid, _ = buckets.get(boundary, (0, True, None))
        try:
            price = Decimal(str(close))
        except InvalidOperation:
            price = Decimal('NaN')
        buckets[boundary] = count + 1, valid and price.is_finite() and price > 0, price

    labels, slow_history = {}, []
    fast = slow = None
    with localcontext(Context(prec=REGIME_V1['decimal_precision'],
                              rounding=REGIME_V1['rounding'])):
        fast_alpha, slow_alpha = (Decimal(2) / (REGIME_V1[field] + 1)
                                 for field in ('fast_period', 'slow_period'))
        for boundary in range((start // FOUR_HOURS + 1) * FOUR_HOURS, end + 1, FOUR_HOURS):
            count, valid, close = buckets.get(boundary, (0, False, None))
            label = UNKNOWN
            if valid and count == REGIME_V1['minute_census']:
                fast = close if fast is None else fast + fast_alpha * (close - fast)
                slow = close if slow is None else slow + slow_alpha * (close - slow)
                slow_history.append(slow)
                if len(slow_history) >= REGIME_V1['warmup_bars']:
                    lag = REGIME_V1['slope_lag']
                    label = classify(100 * (fast / slow - 1), 100 * (slow / slow_history[-lag-1] - 1))
            else:
                fast = slow = None
                slow_history.clear()
            labels[boundary] = label
    return labels


def entry_regime(labels, boundaries, signal_close_ms):
    index = bisect_right(boundaries, signal_close_ms + 1) - 1
    return labels[boundaries[index]] if index >= 0 else UNKNOWN
