"""Identity of the supported spot 1m warehouses."""

DEFAULT_SYMBOL = "BTCUSDT"
SPOT_SYMBOLS = frozenset((
    DEFAULT_SYMBOL, "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT",
    "TRXUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT", "XLMUSDT",
))


def require_symbol(symbol):
    if type(symbol) is not str or symbol not in SPOT_SYMBOLS:
        raise ValueError("WAREHOUSE_SYMBOL_UNSUPPORTED")
    return symbol
