"""Synthetic symbol-scoped warehouse regressions with no network access."""
from urllib.parse import parse_qs, urlsplit

import pytest

from aql.warehouse.daily import import_retained
from aql.warehouse.engine import DAY, parse_archive
from aql.warehouse.registry import DATASET
from aql.warehouse.runner import period_covered, run
from aql.warehouse.source import KEY as BTC_PATTERN
from aql.warehouse.source import VisionHTTP, archive_key_pattern, archive_window
from aql.warehouse.symbols import SPOT_SYMBOLS
from tests.test_warehouse import AUTH, KEY, START, fixture, warehouse

ETH_KEY = KEY.replace("BTCUSDT", "ETHUSDT")


@pytest.mark.parametrize("symbol", ["FOOUSDT", "ETHBTC", "ethusdt", "../ETHUSDT", "BTCUSDT|ETHUSDT", None])
def test_rejects_unsupported_symbol_before_paths_or_http(tmp_path, symbol):
    root = tmp_path / "warehouse"
    for initialize in (
        lambda: warehouse(root, symbol=symbol),
        lambda: VisionHTTP(authority=AUTH, symbol=symbol),
        lambda: archive_key_pattern(symbol),
    ):
        with pytest.raises(ValueError, match="WAREHOUSE_SYMBOL_UNSUPPORTED"):
            initialize()
    assert not root.exists()


@pytest.mark.parametrize("symbol", sorted(SPOT_SYMBOLS))
def test_key_accepts_only_its_symbol_in_prefix_and_filename(symbol):
    pattern = archive_key_pattern(symbol)
    own = KEY.replace("BTCUSDT", symbol)
    other = "ETHUSDT" if symbol == "BTCUSDT" else "BTCUSDT"
    assert pattern.fullmatch(own)
    assert archive_window(own, symbol=symbol) == (START, START + DAY)
    assert not pattern.fullmatch(own.replace(symbol, other, 1))
    assert not pattern.fullmatch(own.replace(f"/{symbol}-", f"/{other}-"))
    assert not pattern.fullmatch(own.replace(symbol, other))
    assert BTC_PATTERN.pattern == archive_key_pattern("BTCUSDT").pattern


def test_default_btc_and_explicit_btc_share_legacy_bytes_and_root(tmp_path):
    raw, check = fixture()
    default = warehouse(tmp_path)
    explicit = warehouse(tmp_path, symbol="BTCUSDT")
    assert default.root == explicit.root == tmp_path
    assert DATASET == "BINANCE_VISION:SPOT:BTCUSDT:1m:RETROSPECTIVE_NON_PIT"
    assert parse_archive(raw, check, KEY, START + DAY) == parse_archive(
        raw, check, KEY, START + DAY, symbol="BTCUSDT",
    )
    with default.writer():
        default.import_archive(raw, check, KEY, observed_ms=START + DAY)
    before = default.query("5m", START, START + 300_000, cutoff_ms=START + DAY, include_registry=True)
    assert explicit.query("5m", START, START + 300_000, cutoff_ms=START + DAY,
                          include_registry=True) == before
    assert not (tmp_path / "by-symbol").exists()


def test_other_symbol_keeps_files_and_failures_isolated(tmp_path):
    root = tmp_path / "warehouse"
    btc = warehouse(root)
    eth = warehouse(root, symbol="ETHUSDT")
    btc_raw, btc_check = fixture(count=5)
    eth_raw, eth_check = fixture(key=ETH_KEY, count=5, missing=(1,))
    with btc.writer():
        btc.import_archive(btc_raw, btc_check, KEY, observed_ms=START + DAY)
    btc_report = btc.report()
    before = {path.relative_to(btc.root): path.read_bytes()
              for path in btc.root.rglob("*") if path.is_file()}
    retained = tmp_path / "retained"
    retained.mkdir()
    name = ETH_KEY.rsplit("/", 1)[1]
    (retained / name).write_bytes(eth_raw)
    (retained / (name + ".CHECKSUM")).write_bytes(eth_check)
    report = import_retained(eth, retained, observed_ms=START + DAY)
    assert eth.root == root / "by-symbol" / "ETHUSDT"
    assert report["registry"]["dataset_id"] == "BINANCE_VISION:SPOT:ETHUSDT:1m:RETROSPECTIVE_NON_PIT"
    assert not period_covered(eth, START, START + 300_000)
    from aql.warehouse.gap_registry import publish
    with pytest.raises(ValueError, match="GAP_REGISTRY_REQUIRED"):
        eth.query("1m", START, START + 60_000, cutoff_ms=START + DAY)
    with eth.writer():
        publish(eth, eth.report(), complete=False)
    with pytest.raises(ValueError, match="SOURCE_GAP"):
        eth.query("5m", START, START + 300_000, cutoff_ms=START + DAY)
    assert eth.query("1m", START, START + 60_000, cutoff_ms=START + DAY)[0]["symbol"] == "ETHUSDT"
    with eth.writer():
        with pytest.raises(ValueError, match="CHECKSUM"):
            eth.import_archive(eth_raw + b"corrupt", eth_check, ETH_KEY, observed_ms=START + DAY)
        with pytest.raises(ValueError, match="ARCHIVE_BOUND_OR_KEY"):
            eth.import_archive(btc_raw, btc_check, KEY, observed_ms=START + DAY)
    assert btc.report() == btc_report
    assert {path: (btc.root / path).read_bytes() for path in before} == before


def test_http_uses_selected_prefix_and_rejects_wrong_warehouse(tmp_path, monkeypatch):
    source = VisionHTTP(authority=AUTH, symbol="ETHUSDT")
    prefixes = []

    def listing(url, maximum):
        del maximum
        prefix = parse_qs(urlsplit(url).query)["prefix"][0]
        prefixes.append(prefix)
        keys = [KEY, ETH_KEY] if "/daily/" in prefix else []
        contents = "".join(f"<Contents><Key>{k}</Key><Size>123</Size></Contents>" for k in keys)
        return f"<ListBucketResult><IsTruncated>false</IsTruncated>{contents}</ListBucketResult>".encode()

    monkeypatch.setattr(source, "small", listing)
    assert [item["key"] for item in source.discover(now_ms=START + DAY)] == [ETH_KEY]
    assert prefixes == ["data/spot/monthly/klines/ETHUSDT/1m/", "data/spot/daily/klines/ETHUSDT/1m/"]
    wrong = warehouse(tmp_path / "btc")
    with pytest.raises(ValueError, match="WAREHOUSE_SOURCE_SYMBOL_MISMATCH"):
        run(wrong, source, now_ms=START + DAY)
    with pytest.raises(ValueError, match="WAREHOUSE_SOURCE_SYMBOL_MISMATCH"):
        source.acquire(wrong, ETH_KEY)
    assert len(prefixes) == 2
    assert not wrong.root.exists()
