import pytest

from aql.models.bar import MarketBar


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"high": 10}, "high must be at least max"),
        ({"low": 11}, "low must be at most min"),
        ({"open": 0}, "open must be finite and positive"),
        ({"high": float("inf")}, "high must be finite and positive"),
        ({"low": -1}, "low must be finite and positive"),
        ({"close": float("nan")}, "close must be finite and positive"),
        ({"volume": -1}, "volume must be finite and nonnegative"),
        ({"volume": float("nan")}, "volume must be finite and nonnegative"),
    ],
)
def test_market_bar_rejects_invalid_ohlcv(changes, message):
    prices = {"open": 10, "high": 12, "low": 9, "close": 11, "volume": 0}
    with pytest.raises(ValueError, match=message):
        MarketBar("BTCUSDT", "1m", 0, 59_999, **(prices | changes),
                  is_final=True, source="synthetic", ingested_at=60_000)


def test_market_bar_accepts_flat_bar_with_zero_volume():
    bar = MarketBar("BTCUSDT", "1m", 0, 59_999, 10, 10, 10, 10, 0,
                    is_final=True, source="synthetic", ingested_at=60_000)
    assert bar.open == bar.high == bar.low == bar.close == 10
    assert bar.volume == 0
