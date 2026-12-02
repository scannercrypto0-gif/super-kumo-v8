import pytest

from aql.models import bar as bar_model
from aql.models.bar import MarketBar
from aql.recovery import gap_recovery


@pytest.mark.parametrize(("now_seconds", "is_final"), [(120, False), (121, True)])
def test_rest_parser_requires_close_to_have_passed(monkeypatch, now_seconds, is_final):
    monkeypatch.setattr(bar_model.time, "time", lambda: now_seconds)
    row = [60_000, "10", "12", "9", "11", "0", 120_000]
    assert MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m").is_final is is_final


def test_gap_recovery_does_not_return_row_with_future_close(monkeypatch):
    monkeypatch.setattr(gap_recovery.time, "time", lambda: 125)
    closed = [0, "10", "12", "9", "11", "0", 59_999]
    running = [60_000, "10", "12", "9", "11", "0", 130_000]
    monkeypatch.setattr(gap_recovery, "_fetch_klines", lambda *_: ([closed, running], 2))

    bars, report = gap_recovery.recover_gap("BTCUSDT", "1m", 0, 120_000, set())

    assert [bar.bar_open for bar in bars] == [0]
    assert all(bar.is_final for bar in bars)
    assert report.status == "UNRESOLVED_DATA_GAP"
