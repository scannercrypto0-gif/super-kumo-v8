"""Static warehouse sections and known publisher incidents. No ranking feeds."""

SECTION_COINS = {
    'btc': ('BTCUSDT',),
    'top_alts': ('ETHUSDT', 'BNBUSDT', 'XRPUSDT', 'SOLUSDT', 'TRXUSDT',
                 'DOGEUSDT', 'ADAUSDT', 'LINKUSDT', 'XLMUSDT'),
    'ai': ('FETUSDT', 'RENDERUSDT', 'TAOUSDT'),
    'meme': ('DOGEUSDT', 'PEPEUSDT', 'SHIBUSDT'),
    'defi': ('AAVEUSDT', 'UNIUSDT', 'CRVUSDT'),
    'oracles': ('LINKUSDT', 'PYTHUSDT'),
}

# The same coin can be referenced by multiple sections. It has one raw store.
# Only SPOT_SYMBOLS has operational admission.
KNOWN_PROBLEMS = (
    dict(coin='BTCUSDT', source='binance_vision_spot_1m',
         archive='BTCUSDT-1m-2017-09.zip', start_ms=1504713600000,
         end_ms=1504738800000, missing_candles=420, native_csv_line=8160,
         observed_close_ms=1504713600000, expected_close_ms=1504713599999,
         repair_status=None, fill_source=None),
    dict(coin='ETHUSDT', source='binance_vision_spot_1m',
         archive='ETHUSDT-1m-2017-09.zip', start_ms=1504713600000,
         end_ms=1504738800000, missing_candles=420, native_csv_line=8160,
         observed_close_ms=1504713600000, expected_close_ms=1504713599999,
         repair_status=None, fill_source=None),
)

KNOWN_STORE_NOTES = (
    dict(coin='BTCUSDT', source='owner-reported Binance warehouse inventory, 2026-12-03',
         reported_internal_gap_count=35, ranges='REQUIRES_LOCAL_WAREHOUSE_CENSUS',
         repair_status=None, fill_source=None),
)


def known_gaps(coin, start, end):
    """Return pinned publisher incidents overlapping a half-open research window."""
    return tuple(problem for problem in KNOWN_PROBLEMS if problem['coin'] == coin
                 and problem['start_ms'] < end and start < problem['end_ms'])
