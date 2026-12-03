"""Read the legacy BTCUSDT April–September slice and run the existing research replay."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path[:0] = [str(REPO / 'src'), str(REPO)]

from aql.warehouse.engine import DAY, HistoricalWarehouse
from aql.warehouse.gap_catalog import known_gaps
from aql.warehouse.storage import canonical, need, seal
from research_wp_r0.ema_development_replay import replay_ema_development
from tools.atlas_holdout import HOLDOUT_START_MS

SYMBOL = 'BTCUSDT'
START = 1680307200000  # 2023-04-01 00:00 UTC
END = 1696118400000    # 2023-10-01 00:00 UTC, exclusive
MINUTE = 60_000
COUNT = 263_520
FEE_BPS = 10
SLIPPAGE_BPS = 5


def inventory(warehouse):
    """Hash BTC-owned paths and bytes, without decoding any later shards."""
    need(warehouse.root.is_dir(), 'PIPELINE_BTC_WAREHOUSE_REQUIRED')
    digest = hashlib.sha256()
    for path in sorted(warehouse._owned_paths()):
        relative = path.relative_to(warehouse.root).as_posix()
        if path.is_dir():
            item = [relative, 'directory']
        else:
            need(path.is_file() and path.stat().st_nlink == 1, 'PIPELINE_INVENTORY_FILE')
            with path.open('rb') as stream:
                size = os.fstat(stream.fileno()).st_size
                contents = hashlib.file_digest(stream, 'sha256').hexdigest()
            item = [relative, size, contents]
        digest.update(canonical(item) + b'\n')
    return digest.hexdigest()


def read_slice(warehouse, start, end):
    need(type(start) is int and type(end) is int and 0 <= start < end <= HOLDOUT_START_MS,
         'PIPELINE_HOLDOUT_REFUSED')
    need(warehouse.symbol == SYMBOL and START <= start < end <= END
         and start % MINUTE == end % MINUTE == 0, 'PIPELINE_BTC_WINDOW_SCOPE')
    registered = known_gaps(SYMBOL, start, end)
    need(not registered, f'SOURCE_GAP_REGISTERED {registered}')
    bars, gaps = [], []
    cursor = start
    for day in range(start // DAY * DAY, end, DAY):
        for row in warehouse._existing(day):
            opened = row['open_ms']
            if start <= opened < end:
                need(opened >= cursor and opened % MINUTE == 0, 'PIPELINE_INVALID_MINUTE_GRID')
                if opened > cursor:
                    gaps.append([cursor, opened])
                bars.append((opened, opened + MINUTE - 1,
                             *(float(row[key]) for key in ('o', 'h', 'l', 'c', 'v'))))
                cursor = opened + MINUTE
    if cursor < end:
        gaps.append([cursor, end])
    need(not gaps and len(bars) == (end - start) // MINUTE,
         f'PIPELINE_MINUTE_CENSUS_OR_GAP count={len(bars)} internal_gaps_intersection={gaps}')
    return bars, gaps


def replay(bars, end):
    return replay_ema_development(bars, split_cutoff_ms=end, fee_bps=FEE_BPS,
                                  slippage_bps=SLIPPAGE_BPS, interval_ms=MINUTE)


def run(warehouse):
    need(warehouse.symbol == SYMBOL and not warehouse.locked, 'PIPELINE_READ_ONLY_BTC_REQUIRED')
    before = inventory(warehouse)
    try:
        hashes = []
        for _ in range(2):
            bars, gaps = read_slice(warehouse, START, END)
            need(len(bars) == COUNT and bars[0][0] == START and bars[-1][0] == END - MINUTE,
                 'PIPELINE_MINUTE_CENSUS_OR_GAP')
            result = replay(bars, END)
            hashes.append(seal(canonical({k: result[k] for k in ('trades', 'equity_curve')})))
            del result
        need(hashes[0] == hashes[1], 'PIPELINE_NONDETERMINISTIC')
    finally:
        after = inventory(warehouse)
        need(before == after, 'PIPELINE_WAREHOUSE_CHANGED')
    return dict(status='PIPELINE_PROOF_ONLY', symbol=SYMBOL, interval='1m',
                bar_count=len(bars), internal_gaps_intersection=gaps, first_open_ms=bars[0][0], last_open_ms=bars[-1][0],
                last_close_ms=bars[-1][1], end_exclusive_ms=END,
                holdout_start_ms=HOLDOUT_START_MS, trade_equity_sha256=hashes[0],
                repeat_trade_equity_sha256=hashes[1], warehouse_inventory_before=before,
                warehouse_inventory_after=after,
                strategy='EMA_8_21_CROSS_LONG_ONLY', execution='SIMULATED_NEXT_OPEN',
                fee_bps_per_side=FEE_BPS, slippage_bps_per_side=SLIPPAGE_BPS,
                execution_cost_basis='PLACEHOLDERS', orders=0, trading_authority='NONE',
                source_class='RETROSPECTIVE_NON_PIT', provisional_pending_final_g0=True,
                pnl_claim=False, pit_claim=False, oos_claim=False,
                data_limit='183 days, six months, April–September 2023')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True,
                        help='Legacy BTCUSDT warehouse root')
    args = parser.parse_args()
    os.environ['BINANCE_LIVE_TEST'] = '0'

    def deny_socket(event, _args):
        if event.startswith('socket.'):
            raise RuntimeError('PIPELINE_SOCKET_DENIED')

    sys.addaudithook(deny_socket)
    report = run(HistoricalWarehouse(args.root, symbol=SYMBOL, test_root=True))
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
