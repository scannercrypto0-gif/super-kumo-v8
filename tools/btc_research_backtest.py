"""Offline BTCUSDT EMA research on the accepted April–September 2023 slice."""

import argparse
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.warehouse.storage import canonical, need, seal
from aql.warehouse.research_inventory import (
    INVENTORY_SCOPE, deny_socket, owner_path, refuse_pending_commit, scoped_inventory as inventory,
)
from research_wp_r0.ema_first_backtest import ema_crossover_decisions
from tools.btc_pipeline_proof import (
    END, FEE_BPS, MINUTE, SLIPPAGE_BPS, START, SYMBOL, HistoricalWarehouse, read_slice,
)
from tools.atlas_holdout import HOLDOUT_START_MS

FRACTION = 0.10


def simulate(bars, fee_bps, slippage_bps, *, slow=21, include_daily=False):
    decisions = ema_crossover_decisions(bars, slow=slow, interval_ms=MINUTE)
    signals = {d.decision_cutoff_ms: d.signal for d in decisions}
    fee, slip = fee_bps / 10000, slippage_bps / 10000
    cash = gross_cash = peak = 1.0
    units = gross_units = exposure_bars = 0
    drawdown = 0.0
    trades, curve, months = [], [], {}
    position = None
    previous_net = previous_gross = 1.0
    for opened, closed, price, _, _, close, _ in bars:
        month = datetime.fromtimestamp(opened / 1000, timezone.utc).strftime('%Y-%m')
        if month not in months:
            months[month] = dict(start_net=previous_net, start_gross=previous_gross,
                                 bar_count=0, exposed_bars=0, closed_trades=0)
        stats = months[month]
        signal = signals.get(opened)
        if signal == 'ENTER_LONG' and position is None:
            debit, gross_debit = cash * FRACTION, gross_cash * FRACTION
            execution = price * (1 + slip)
            units = debit / (execution * (1 + fee))
            gross_units = gross_debit / price
            cash -= debit
            gross_cash -= gross_debit
            position = dict(entry_open_ms=opened, entry_signal_close_ms=opened - 1,
                            entry_price=price, entry_execution_price=execution,
                            quantity=units, entry_notional_including_fee=debit,
                            entry_fee=units * execution * fee)
        elif signal == 'EXIT_LONG' and position is not None:
            execution = price * (1 - slip)
            proceeds = units * execution * (1 - fee)
            gross_cash += gross_units * price
            cash += proceeds
            trades.append(dict(position, exit_open_ms=opened, exit_signal_close_ms=opened - 1,
                               exit_price=price, exit_execution_price=execution,
                               exit_fee=units * execution * fee,
                               net_return=proceeds / position['entry_notional_including_fee'] - 1,
                               gross_return=price / position['entry_price'] - 1))
            position = None
            units = gross_units = 0
            stats['closed_trades'] += 1

        exposed = position is not None
        exposure_bars += exposed
        stats['bar_count'] += 1
        stats['exposed_bars'] += exposed
        previous_net = cash + units * close
        previous_gross = gross_cash + gross_units * close
        stats['end_net'], stats['end_gross'] = previous_net, previous_gross
        peak = max(peak, previous_net)
        drawdown = max(drawdown, 1 - previous_net / peak)
        curve.append([closed, previous_net, previous_gross])

    monthly = [dict(month=month, bar_count=m['bar_count'], trade_count=m['closed_trades'],
                    net_return=m['end_net'] / m['start_net'] - 1,
                    gross_return=m['end_gross'] / m['start_gross'] - 1,
                    exposure=m['exposed_bars'] / m['bar_count']) for month, m in months.items()]
    result = dict(trades=trades, trade_count=len(trades), equity_curve_sha256=seal(canonical(curve)),
                net_return=previous_net - 1, gross_return=previous_gross - 1, max_drawdown=drawdown,
                exposure=exposure_bars / len(bars), per_month=monthly, open_position=position)

    if include_daily:
        previous_equity = 1.0
        daily_returns = []
        for closed, net, _ in curve:
            if (closed + 1) % (1440 * MINUTE) == 0:
                daily_returns.append([closed + 1, format(net / previous_equity - 1, '.17g')])
                previous_equity = net
        result['daily_returns'] = daily_returns
    return result


def run(warehouse, *, start=START, end=END, fee_bps=FEE_BPS, slippage_bps=SLIPPAGE_BPS):
    need(type(start) is int and type(end) is int and 0 <= start < end <= HOLDOUT_START_MS,
         'PIPELINE_HOLDOUT_REFUSED')
    need(warehouse.symbol == SYMBOL and not warehouse.locked, 'PIPELINE_READ_ONLY_BTC_REQUIRED')
    need(all(math.isfinite(cost) and 0 <= cost < 10000 for cost in (fee_bps, slippage_bps)),
         'BACKTEST_INVALID_COSTS')
    refuse_pending_commit(warehouse)
    before = inventory(warehouse)
    try:
        refuse_pending_commit(warehouse)
        bars, _ = read_slice(warehouse, start, end)
        refuse_pending_commit(warehouse)
        metrics = simulate(bars, fee_bps, slippage_bps)
    finally:
        refuse_pending_commit(warehouse)
        after = inventory(warehouse)
        need(before == after, 'PIPELINE_WAREHOUSE_CHANGED')
    refuse_pending_commit(warehouse)
    report = dict(metrics, inventory_scope=INVENTORY_SCOPE, status='RESEARCH_ONLY', orders=0, trading_authority='NONE',
                  label='NOT evidence for live trading; in-sample only; no promotion',
                  source_class='RETROSPECTIVE_NON_PIT', symbol=SYMBOL, interval='1m',
                  bar_count=len(bars), first_open_ms=bars[0][0], last_open_ms=bars[-1][0],
                  last_close_ms=bars[-1][1], end_exclusive_ms=end, holdout_start_ms=HOLDOUT_START_MS,
                  warehouse_inventory_before=before, warehouse_inventory_after=after,
                  assumptions=dict(strategy='EMA_8_21_CROSS', decision='CLOSED_CANDLE',
                                   fill='SIMULATED_NEXT_OPEN', position='LONG_OR_FLAT',
                                   notional_fraction_of_cash=FRACTION, leverage=False,
                                   initial_equity=1.0, fee_bps_per_side=fee_bps,
                                   slippage_bps_per_side=slippage_bps,
                                   cost_basis='PLACEHOLDERS', returns='FRACTIONS',
                                   terminal_position='MARK_AT_LAST_CLOSE_NO_FORCED_EXIT'))
    return dict(report, report_sha256=seal(canonical(report)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--start-ms', type=int, default=START)
    parser.add_argument('--end-ms', type=int, default=END, help='Exclusive end')
    parser.add_argument('--fee-bps', type=float, default=FEE_BPS, help='Per side, default 10')
    parser.add_argument('--slippage-bps', type=float, default=SLIPPAGE_BPS, help='Per side, default 5')
    args = parser.parse_args()

    root, out = owner_path(args.root), owner_path(args.out)
    sys.addaudithook(deny_socket)
    warehouse = HistoricalWarehouse(root, symbol=SYMBOL)
    need(not out.is_relative_to(root), 'BACKTEST_OUTPUT_INSIDE_WAREHOUSE')
    report = run(warehouse, start=args.start_ms, end=args.end_ms,
                 fee_bps=args.fee_bps, slippage_bps=args.slippage_bps)
    out = owner_path(args.out)
    need(not out.is_relative_to(owner_path(args.root)), 'BACKTEST_OUTPUT_INSIDE_WAREHOUSE')
    target = owner_path(out / 'btc-research-backtest.json')
    out.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=out, prefix='.btc-backtest-', delete=False) as temporary:
        temporary.write(canonical(report) + b'\n')
    try:
        os.replace(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
    print(report['report_sha256'])


if __name__ == '__main__':
    main()
