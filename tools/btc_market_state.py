"""Build market-state research reports from local captures only."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    _ROOT = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(_ROOT / 'src'), str(_ROOT)]

from aql.observation.contracts import canonical, digest
from aql.observation.market_state import FIELDS, SERIES, UNAVAILABLE, snapshot
from aql.warehouse.storage import canonical as backtest_canonical, seal
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.btc_market_chunks import owner_path, publish_json, read_points

REPORT_SCHEMA = 'aql.market-state.performance.v1'


def performance(backtest, points, *, minimum_trades=20):
    if (type(minimum_trades) is not int or minimum_trades < 1
            or not isinstance(backtest, dict) or backtest.get('orders') != 0
            or backtest.get('trading_authority') != 'NONE' or backtest.get('status') != 'RESEARCH_ONLY'):
        raise ValueError('MARKET_RESEARCH_REPORT_REQUIRED')
    body = {key: value for key, value in backtest.items() if key != 'report_sha256'}
    if backtest.get('report_sha256') != seal(backtest_canonical(body)):
        raise ValueError('MARKET_BACKTEST_CHECKSUM')
    if (backtest.get('holdout_start_ms') != HOLDOUT_START_MS
            or type(backtest.get('end_exclusive_ms')) is not int
            or not 0 < backtest['end_exclusive_ms'] <= HOLDOUT_START_MS):
        raise ValueError('MARKET_TRADE_HOLDOUT')
    if backtest.get('trade_count') != len(backtest['trades']):
        raise ValueError('MARKET_TRADE_CENSUS')
    points = list(points)
    groups, snapshots, previous_exit = {}, [], -1
    unavailable = {}
    for trade in backtest['trades']:
        decision, entry, exit_ = (trade[key] for key in (
            'entry_signal_close_ms', 'entry_open_ms', 'exit_open_ms'))
        if (not all(type(value) is int for value in (decision, entry, exit_))
                or not 0 <= decision < entry < exit_ < backtest['end_exclusive_ms']
                or entry <= previous_exit):
            raise ValueError('MARKET_TRADE_WINDOW_OR_ORDER')
        previous_exit = exit_
        current = snapshot(points, decision)
        snapshots.append(dict(entry_open_ms=entry, snapshot=current))
        for field, item in current['fields'].items():
            if item['state'] == 'UNAVAILABLE':
                unavailable.setdefault(field, set()).add(item['reason'])
        net = Decimal(str(trade['net_return']))
        if not net.is_finite() or net <= -1:
            raise ValueError('MARKET_TRADE_RETURN')
        group = groups.setdefault(current['state'], [0, Decimal(1), Decimal(1), Decimal(0)])
        count, equity, peak, drawdown = group
        equity *= 1 + net
        peak = max(peak, equity)
        group[:] = [count + 1, equity, peak, max(drawdown, 1 - equity / peak)]
    breakdown = {state: dict(trade_count=count, net_return=str(equity - 1),
                             max_drawdown=str(drawdown), minimum_sample_met=count >= minimum_trades)
                 for state, (count, equity, _, drawdown) in groups.items()}
    report = dict(schema=REPORT_SCHEMA, status='RESEARCH_ONLY', orders=0, trading_authority='NONE',
                  label='descriptive, in-sample, no promotion', promotion=False,
                  method='compound in-state closed-trade returns; drawdown at state trade closes',
                  minimum_trades=minimum_trades, by_state=breakdown, entry_snapshots=snapshots,
                  source_report_sha256=backtest['report_sha256'],
                  unsupported_fields={field: UNAVAILABLE for field in FIELDS if field not in SERIES},
                  unavailable={field: sorted(reasons) for field, reasons in unavailable.items()})
    return dict(report, report_sha256=digest(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True, type=Path)
    parser.add_argument('--trades', required=True, type=Path, help='Local BTC research backtest report')
    parser.add_argument('--out', required=True, type=Path, help='Local market-state report path')
    parser.add_argument('--snapshot-out', type=Path, help='Standalone batch of entry snapshots')
    args = parser.parse_args()
    store = owner_path(args.store, store=True)
    trades = owner_path(args.trades)
    out = owner_path(args.out)
    batch = owner_path(args.snapshot_out) if args.snapshot_out is not None else None
    paths = {path for path in (trades, out, batch) if path is not None}
    if len(paths) != (3 if batch is not None else 2):
        parser.error('trade input and both report outputs must be distinct')
    report = performance(json.loads(trades.read_text(encoding='utf-8')), read_points(store))
    publish_json(out, report)
    if batch is not None:
        publish_json(batch, [entry['snapshot'] for entry in report['entry_snapshots']])
    print(canonical(dict(orders=0, trading_authority='NONE', offline=True,
                         report_sha256=report['report_sha256'])))


if __name__ == '__main__':
    main()
