"""Closed-bucket regime tests only use synthetic prices."""

from decimal import Decimal

import pytest

from tools.btc_pipeline_proof import START
from tools.btc_price_regime import FOUR_HOURS, MINUTE, REGIMES, UNKNOWN, classify, closed_labels, entry_regime


def prices(count, price, *, start=START):
    for bucket in range(count):
        for minute in range(240):
            opened = start + bucket * FOUR_HOURS + minute * MINUTE
            value = price(bucket)
            yield (opened, opened + MINUTE - 1, value, value, value, value, 1)


@pytest.mark.parametrize(('distance', 'slope', 'regime'), [
    ('0.4999', '0.20', REGIMES[2]), ('0.50', '0.20', REGIMES[0]),
    ('0.5001', '0.20', REGIMES[0]), ('0.50', '0.1999', REGIMES[2]),
    ('0.50', '0.2001', REGIMES[0]), ('-0.4999', '-0.20', REGIMES[2]),
    ('-0.50', '-0.20', REGIMES[1]), ('-0.5001', '-0.20', REGIMES[1]),
    ('-0.50', '-0.1999', REGIMES[2]), ('-0.50', '-0.2001', REGIMES[1]),
    ('1', '-1', REGIMES[2]), ('0', '0', REGIMES[2]),
])
def test_inclusive_directional_thresholds(distance, slope, regime):
    assert classify(Decimal(distance), Decimal(slope)) == regime


@pytest.mark.parametrize(('slope', 'regime'), [(1, REGIMES[0]), (-1, REGIMES[1]), (0, REGIMES[2])])
def test_first_label_uses_only_56_complete_bars(slope, regime):
    bars = list(prices(57, lambda i: 100 + slope * i))
    boundary = START + 56 * FOUR_HOURS
    labels = closed_labels(bars, START, START + 57 * FOUR_HOURS)
    assert entry_regime(labels, tuple(labels), boundary - 2) == UNKNOWN
    assert entry_regime(labels, tuple(labels), boundary - 1) == regime
    earlier = closed_labels(bars[:56*240], START, boundary)
    changed = list(prices(1, lambda _: 1000000, start=boundary))
    later = closed_labels(bars[:56*240] + changed, START, boundary + FOUR_HOURS)
    assert {key: later[key] for key in earlier} == earlier


@pytest.mark.parametrize('gap', ['minute', 'entire_bucket', 'invalid_price'])
def test_gap_resets_warmup_without_filling(gap):
    bars = list(prices(113, lambda _: 100))
    first, last = 56 * 240, 57 * 240
    if gap == 'minute':
        del bars[first + 200]
    elif gap == 'entire_bucket':
        del bars[first:last]
    else:
        bars[first] = (*bars[first][:5], None, 1)
    labels = list(closed_labels(bars, START, START + 113 * FOUR_HOURS).values())
    assert labels[55] == REGIMES[2]
    assert labels[56:112] == [UNKNOWN] * 56
    assert labels[112] == REGIMES[2]


def test_holdout_refused_before_iterating():
    from aql.holdout import HOLDOUT_START_MS

    def never():
        pytest.fail('opened input beyond Holdout')
        yield

    with pytest.raises(ValueError, match='HOLDOUT'):
        closed_labels(never(), START, HOLDOUT_START_MS + MINUTE)
