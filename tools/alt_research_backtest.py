"""Offline, gap-segmented EMA backtests for acquired altcoins."""

import argparse
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.warehouse.engine import HistoricalWarehouse
from aql.warehouse.gap_census import MINUTE, request_window
from aql.warehouse.gap_research import research_sections
from aql.warehouse.research_inventory import deny_socket, owner_path, owner_windows_path
from aql.warehouse.storage import canonical, need, seal
from aql.warehouse.symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS
from tools.btc_research_backtest import FEE_BPS, FRACTION, SLIPPAGE_BPS, simulate
from tools.realtime_market_feed.close_io import write_immutable

ALTS = SPOT_SYMBOLS - {DEFAULT_SYMBOL}
SLOW = 21
REPORT_ROOT = r"E:\ATLAS\reports"


def validate_output(value):
    destination = owner_windows_path(value)
    allowed = owner_windows_path(REPORT_ROOT)
    need(allowed in destination.parents, "ALT_OUTPUT_REQUIRES_REPORT_NAMESPACE")


def run(warehouse, start, end, *, cutoff_ms, allow_gaps=False):
    request_window(start, end)
    need(warehouse.symbol in ALTS and not warehouse.locked, 'ALT_READ_ONLY_WAREHOUSE_REQUIRED')
    native = research_sections(warehouse, start, end, cutoff_ms=cutoff_ms)
    coverage = native['coverage']
    need(allow_gaps or not coverage['gaps'], 'ALT_RESEARCH_GAP_OVERLAP')
    sections = []
    for section in native['sections']:
        rows = section['bars']
        count = len(rows)
        result = dict(start_ms=section['start_ms'], end_ms=section['end_ms'], rows=count,
                      warmup_candles=min(count, SLOW), status='INSUFFICIENT_WARMUP')
        if count > SLOW:
            bars = [(row['open_ms'], row['open_ms'] + MINUTE - 1,
                     *(float(row[field]) for field in ('o', 'h', 'l', 'c', 'v'))) for row in rows]
            result.update(status='SIMULATED', metrics=simulate(bars, FEE_BPS, SLIPPAGE_BPS, slow=SLOW))
        sections.append(result)
    report = dict(schema='aql.alt-ema-research.v1', status='RESEARCH_ONLY', symbol=warehouse.symbol,
                  source_class='RETROSPECTIVE_NON_PIT', cutoff_ms=cutoff_ms, coverage=coverage,
                  gap_overlap=bool(coverage['gaps']), sections=sections, orders=0, trading_authority='NONE',
                  assumptions=dict(ema=[8, SLOW], fee_bps_per_side=FEE_BPS, slippage_bps_per_side=SLIPPAGE_BPS,
                                   initial_equity_per_section=1, fraction_of_cash=FRACTION,
                                   cost_basis='PLACEHOLDERS', fill='SIMULATED_NEXT_OPEN',
                                   terminal_position='MARK_AT_LAST_CLOSE', section_carry=False))
    return dict(report, report_sha256=seal(canonical(report)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--out', required=True, help='New or byte-identical JSON report outside the warehouse')
    parser.add_argument('--symbol', required=True, choices=sorted(ALTS))
    parser.add_argument('--start-ms', required=True, type=int)
    parser.add_argument('--end-ms', required=True, type=int)
    parser.add_argument('--cutoff-ms', required=True, type=int)
    parser.add_argument('--allow-gaps', action='store_true', help='Report overlap and simulate sections independently')
    args = parser.parse_args(argv)
    request_window(args.start_ms, args.end_ms)
    need(args.cutoff_ms >= args.end_ms, 'GAP_RESEARCH_WINDOW_BOUND')
    validate_output(args.out)
    sys.addaudithook(deny_socket)
    root, out = owner_path(args.root), owner_path(args.out)
    need(not out.is_relative_to(root), 'ALT_OUTPUT_INSIDE_WAREHOUSE')
    store = HistoricalWarehouse(root, symbol=args.symbol)
    result = run(store, args.start_ms, args.end_ms, cutoff_ms=args.cutoff_ms, allow_gaps=args.allow_gaps)
    out, root = owner_path(args.out), owner_path(args.root)
    validate_output(out)
    need(not out.is_relative_to(root), 'ALT_OUTPUT_INSIDE_WAREHOUSE')
    out.parent.mkdir(parents=True, exist_ok=True)
    write_immutable(out, canonical(result) + b'\n')
    print(result['report_sha256'])


if __name__ == '__main__':
    main()
