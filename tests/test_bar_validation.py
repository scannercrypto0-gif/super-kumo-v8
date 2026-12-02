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


@pytest.mark.parametrize(("field", "invalid"), [
    ("open", 0), ("high", 8), ("low", 12), ("volume", -1),
    ("bar_open", -1), ("bar_close", 60_000), ("interval", "5m"),
])
def test_invalid_mutation_leaves_candle_unchanged(field, invalid):
    bar = MarketBar("BTCUSDT", "1m", 0, 59_999, 10, 12, 9, 11, 0,
                    is_final=True, source="synthetic", ingested_at=60_000)
    before = bar.to_dict()
    with pytest.raises(ValueError):
        setattr(bar, field, invalid)
    assert bar.to_dict() == before


def test_legacy_record_without_optional_metadata_accepts_off_grid_open():
    bar = MarketBar.from_dict({
        "symbol": "BTCUSDT", "interval": "1m", "bar_open": 1,
        "bar_close": 60_000, "open": 10, "high": 12, "low": 9, "close": 11,
        "volume": 0, "is_final": True, "source": "synthetic", "ingested_at": 61_000,
    })
    assert bar.bar_open == 1
    assert bar.state.value == "RECEIVED"
    assert bar.checksum is bar.committed_at is None


@pytest.mark.parametrize("changes", [{"bar_close": -1}, {"bar_close": 60_000},
                                      {"bar_open": False}, {"interval": "5m"}, {"high": 1}])
def test_legacy_record_rejects_invalid_candle(changes):
    record = {
        "symbol": "BTCUSDT", "interval": "1m", "bar_open": 0,
        "bar_close": 59_999, "open": 10, "high": 12, "low": 9, "close": 11,
        "volume": 0, "is_final": True, "source": "synthetic", "ingested_at": 60_000,
    }
    with pytest.raises(ValueError):
        MarketBar.from_dict(record | changes)
