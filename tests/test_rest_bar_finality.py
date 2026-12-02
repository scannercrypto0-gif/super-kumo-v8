import pytest

from aql.models import bar as bar_model
from aql.models.bar import MarketBar
from aql.recovery import gap_recovery


@pytest.mark.parametrize(("request_start", "is_final"), [(119_999, False), (120_000, True)])
def test_rest_parser_uses_request_clock_even_when_processing_is_later(monkeypatch, request_start, is_final):
    monkeypatch.setattr(bar_model.time, "time", lambda: 130)
    row = [60_000, "10", "12", "9", "11", "0", 119_999]
    assert MarketBar.from_binance_rest_kline(
        row, "BTCUSDT", "1m", request_started_ms=request_start,
    ).is_final is is_final


def test_rest_parser_requires_explicit_request_clock():
    row = [0, "10", "12", "9", "11", "0", 59_999]
    with pytest.raises(TypeError, match="request_started_ms"):
        MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m")
    with pytest.raises(ValueError, match="request_started_ms"):
        MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m", request_started_ms=None)


@pytest.mark.parametrize(("opened", "closed", "interval"), [
    (1, 60_000, "1m"), ("0", 59_999, "1m"), (0, 59_999.0, "1m"),
    (0, 60_000, "1m"), (0, 60_000 - 1, "2m"),
])
def test_rest_parser_rejects_unscheduled_klines(opened, closed, interval):
    row = [opened, "10", "12", "9", "11", "0", closed]
    with pytest.raises(ValueError):
        MarketBar.from_binance_rest_kline(row, "BTCUSDT", interval, request_started_ms=120_000)


def test_rest_parser_rejects_boolean_ohlcv_even_when_numeric_coercion_would_pass():
    row = [0, "10", "12", "9", "11", False, 59_999]
    with pytest.raises(ValueError, match="Malformed Binance REST OHLCV field"):
        MarketBar.from_binance_rest_kline(row, "BTCUSDT", "1m", request_started_ms=60_000)


def test_rest_parser_accepts_monday_and_calendar_month_boundaries():
    monday = 345_600_000
    january_end = 31 * 86_400_000
    for interval, opened, end in (
        ("1w", monday, monday + 604_800_000), ("1M", 0, january_end),
    ):
        row = [opened, "10", "12", "9", "11", "0", end - 1]
        assert MarketBar.from_binance_rest_kline(
            row, "BTCUSDT", interval, request_started_ms=end,
        ).is_final


def test_gap_recovery_filters_before_parsing_and_reports_corrupt_rows(monkeypatch):
    monkeypatch.setattr(gap_recovery.time, "time", lambda: 310)
    outside = [240_000, "no", "parse", "outside", "scope", "0", 299_999]
    wrong_close = [60_000, "10", "12", "9", "11", "0", 120_000]
    invalid_price = [120_000, "bad", "12", "9", "11", "0", 179_999]
    malformed_tail = [None]
    closed = [180_000, "10", "12", "9", "11", "0", 239_999]
    never_completed = [0, "10", "12", "9", "11", "0", 59_999]
    parse = MarketBar.from_binance_rest_kline
    calls = []

    def parse_spy(row, *args, **kwargs):
        calls.append(row)
        return parse(row, *args, **kwargs)

    monkeypatch.setattr(MarketBar, "from_binance_rest_kline", parse_spy)
    monkeypatch.setattr(gap_recovery, "_fetch_klines",
                        lambda *_: ([never_completed, wrong_close, invalid_price, closed, outside,
                                     malformed_tail], 2))

    bars, report = gap_recovery.recover_gap("BTCUSDT", "1m", 60_000, 240_000, set())

    assert calls == [invalid_price, closed]
    assert [bar.bar_open for bar in bars] == [180_000]
    assert report.missing_opens == [60_000, 120_000]
    assert report.status == "UNRESOLVED_DATA_GAP"


def test_full_page_with_malformed_tail_can_recover_later_slots(monkeypatch):
    monkeypatch.setattr(gap_recovery.time, "time", lambda: 300)
    monkeypatch.setattr(gap_recovery, "MAX_KLINES_PER_REQUEST", 2)

    def row(opened):
        return [opened, "10", "12", "9", "11", "0", opened + 59_999]

    def fetch(_symbol, _interval, cursor, _end):
        return ({0: [row(0), {}], 60_000: [row(120_000)]}[cursor], 2)

    monkeypatch.setattr(gap_recovery, "_fetch_klines", fetch)
    bars, report = gap_recovery.recover_gap("BTCUSDT", "1m", 0, 180_000, set())

    assert [bar.bar_open for bar in bars] == [0, 120_000]
    assert report.missing_opens == [60_000]
    assert report.status == "UNRESOLVED_DATA_GAP"


@pytest.mark.parametrize("conflict", [False, True])
def test_gap_recovery_duplicate_rows_across_pages(monkeypatch, caplog, conflict):
    monkeypatch.setattr(gap_recovery.time, "time", lambda: 300)
    monkeypatch.setattr(gap_recovery, "MAX_KLINES_PER_REQUEST", 2)

    def row(opened, close="11"):
        return [opened, "10", "12", "9", close, "0", opened + 59_999]

    pages = {
        0: [row(0), row(60_000)],
        120_000: [row(60_000, "12" if conflict else "11.0"), row(120_000),
                  row(60_000), row(180_000)],
    }
    monkeypatch.setattr(gap_recovery, "_fetch_klines",
                        lambda _symbol, _interval, cursor, _end: (pages[cursor], 2))
    bars, report = gap_recovery.recover_gap(
        "BTCUSDT", "1m", 0, 240_000, {60_000}, include_existing=True,
    )
    assert [bar.bar_open for bar in bars] == (
        [0, 120_000, 180_000] if conflict else [0, 60_000, 120_000, 180_000]
    )
    assert report.status == ("UNRESOLVED_DATA_GAP" if conflict else "FULL")
    assert report.missing_opens == ([60_000] if conflict else [])
    assert report.already_stored == (0 if conflict else 1)
    assert ("Conflicting REST bar content: BTCUSDT:1m:60000" in caplog.text) is conflict
