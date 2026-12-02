"""Characterize parser behavior without changing Collector admission."""
import pytest

from aql.models.bar import MarketBar


@pytest.mark.parametrize(("observation_ms", "is_final"), [
    (59_998, False), (59_999, False), (60_000, True),
])
def test_rest_parser_finality_depends_on_observation(monkeypatch, observation_ms, is_final):
    monkeypatch.setattr("aql.models.bar.time.time", lambda: observation_ms / 1000)
    bar = MarketBar.from_binance_rest_kline(
        [0, "10", "12", "9", "11", "0", 59_999], "BTCUSDT", "1m"
    )
    assert bar.ingested_at == observation_ms
    assert bar.is_final is is_final
    assert bar.stable_key() == "BTCUSDT:1m:0"
    assert bar.checksum == bar.compute_checksum()


@pytest.mark.parametrize(("row", "message"), [
    ([0, "-10", "12", "9", "11", "0", 59_999], "open must be finite and positive"),
    ([0, "10", "8", "9", "11", "-1", 59_999], "volume must be finite and nonnegative"),
])
def test_rest_parser_rejects_invalid_ohlcv(row, message):
    with pytest.raises(ValueError, match=message):
        MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m")


@pytest.mark.parametrize("row", [
    [60_000, "10", "12", "9", "11", "0", 59_999],
    [0, "10", "12", "9", "11", "0", 60_001],
])
def test_rest_parser_preserves_raw_timestamps_in_fingerprint(row):
    bar = MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m")
    assert (bar.bar_open, bar.bar_close) == (row[0], row[6])
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == tuple(map(float, row[1:6]))
    assert bar.checksum == bar.compute_checksum()


def test_malformed_market_source_fields_fail_in_parser():
    with pytest.raises(IndexError):
        MarketBar.from_binance_rest_kline([0, "10"], "BTCUSDT", "1m")
    with pytest.raises(ValueError):
        MarketBar.from_binance_rest_kline([0, "bad", "12", "9", "11", "0", 59_999], "BTCUSDT", "1m")
    with pytest.raises(KeyError):
        MarketBar.from_binance_ws_kline({"s": "BTCUSDT", "i": "1m"})
