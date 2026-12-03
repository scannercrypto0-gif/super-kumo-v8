"""Freeze and evaluate one retrospective BASE/SHADOW pair without promotion."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys
from uuid import uuid4

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.warehouse.storage import canonical, need, safe, seal
from aql.warehouse.research_inventory import deny_socket, owner_path, scoped_inventory as inventory
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.btc_pipeline_proof import DAY, END, START, SYMBOL, HistoricalWarehouse, read_slice
from tools.btc_research_backtest import FEE_BPS, FRACTION, SLIPPAGE_BPS, simulate
from tools.pit_oos_readiness.qualification import paired_uncertainty
from tools.realtime_market_feed.close_io import exclusive, write_immutable

EPOCH = date(1970, 1, 1)
EVIDENCE = 'RETROSPECTIVE_NON_PIT'
OWNER_WAREHOUSE = r'E:\ATLAS\DataWarehouse'
OWNER_LEDGER = r'E:\ATLAS\reports\btc-pair-ledger'
OWNER_PREFLIGHT = r'E:\ATLAS\reports\btc-pair-preflight'


def utc_day(text):
    return (date.fromisoformat(text) - EPOCH).days * DAY


def freeze(*, ledger_path=OWNER_LEDGER, shadow_slow=26, development=('2023-04-01', '2023-05-01'),
           validation=('2023-05-04', '2023-06-01'),
           evaluation=('2023-06-04', '2023-10-01')):
    windows = {name: [utc_day(value) for value in pair] for name, pair in (
        ('development', development), ('validation', validation), ('evaluation', evaluation))}
    plan = dict(
        schema='aql.btc.frozen-paired-plan.v1',
        base=dict(version='btc-ema8-21-v1', fast=8, slow=21),
        shadow=dict(version=f'btc-shadow-slow-{shadow_slow}-v1', fast=8, slow=shadow_slow),
        universe=[SYMBOL], source='LEGACY_BTC_WAREHOUSE_1M', source_class=EVIDENCE,
        holdout_start_ms=HOLDOUT_START_MS, cutoff_ms=windows['evaluation'][1],
        windows=windows, minimum_embargo_days=3, trial_budget=1, ledger_path=str(ledger_path),
        execution=dict(fee_bps_per_side=FEE_BPS, slippage_bps_per_side=SLIPPAGE_BPS,
                       fraction_of_cash=FRACTION, fills='SIMULATED_NEXT_OPEN_AFTER_CLOSE',
                       positions='LONG_OR_FLAT', leverage=False,
                       window_initial_state='FLAT_WITH_LOCAL_EMA_WARMUP'),
        primary_metric='MEAN_PAIRED_DAILY_NET_RETURN_SHADOW_MINUS_BASE',
        minimum_coverage='1', max_drawdown='0.10',
        uncertainty=dict(min_slots=30, block_slots=3, resamples=2000,
                         seed=299, alpha='0.05', minimum_effect='0.0001'),
        scientific_qualification='NOT_ATTESTED', promotion=False, orders=0, trading_authority='NONE')
    validate_windows(plan)
    return plan


def validate_windows(plan):
    need(type(plan['shadow']['slow']) is int and 9 <= plan['shadow']['slow'] <= 40
         and plan['shadow']['slow'] != 21, 'FROZEN_SHADOW_SCOPE')
    previous = None
    for name in ('development', 'validation', 'evaluation'):
        start, end = plan['windows'][name]
        need(type(start) is int and type(end) is int and start % DAY == end % DAY == 0
             and START <= start < end <= min(END, HOLDOUT_START_MS), 'FROZEN_WINDOW_SCOPE')
        need(previous is None or start - previous >= 3 * DAY, 'FROZEN_EMBARGO_SCOPE')
        previous = end


def verify_plan(plan, digest):
    need(seal(canonical(plan)) == digest, 'FROZEN_PLAN_DIGEST_MISMATCH')
    validate_windows(plan)
    dates = {name: [date.fromordinal(EPOCH.toordinal() + day // DAY).isoformat() for day in pair]
             for name, pair in plan['windows'].items()}
    need(plan == freeze(ledger_path=plan['ledger_path'], shadow_slow=plan['shadow']['slow'], **dates), 'FROZEN_PLAN_POLICY_MISMATCH')


def compare(warehouse, plan):
    need(warehouse.symbol == SYMBOL and not warehouse.locked, 'FROZEN_READ_ONLY_BTC_REQUIRED')
    start, end = plan['windows']['evaluation']
    before = inventory(warehouse)
    try:
        bars, _ = read_slice(warehouse, start, end)
        models = [
            simulate(bars, FEE_BPS, SLIPPAGE_BPS, slow=plan[arm]['slow'], include_daily=True)
            for arm in ('base', 'shadow')
        ]
    finally:
        need(before == inventory(warehouse), 'PIPELINE_WAREHOUSE_CHANGED')

    slots = list(range(start + DAY, end + DAY, DAY))
    base, shadow = [model['daily_returns'] for model in models]
    need([x[0] for x in base] == [x[0] for x in shadow] == slots, 'FROZEN_PAIRED_SLOT_MISMATCH')
    paired = [[b[1], s[1]] for b, s in zip(base, shadow)]
    statistics = paired_uncertainty(paired, **plan['uncertainty'])
    risk_pass = all(model['max_drawdown'] <= float(plan['max_drawdown']) for model in models)
    verdict = statistics['verdict']
    if statistics['confidence_interval'] is not None and not risk_pass:
        verdict = 'FAIL'
    return dict(verdict=verdict, paired_statistics=statistics, risk_pass=risk_pass,
                slots=[[slot, *pair] for slot, pair in zip(slots, paired)], input_sha256=seal(canonical(bars)),
                bar_count=len(bars), warehouse_inventory_sha256=before, coverage='1',
                arms={arm: {field: model[field] for field in ('equity_curve_sha256', 'max_drawdown',
                                                             'trade_count', 'net_return')}
                      for arm, model in zip(('base', 'shadow'), models)})


def record_preflight(directory, reason):
    directory = safe(directory)
    directory.mkdir(parents=True, exist_ok=True)
    write_immutable(directory / f'rejected-{uuid4().hex}.json', canonical(dict(
        state='PREFLIGHT_REJECTED', error=reason, orders=0, trading_authority='NONE')))


def outside_warehouse(path, root):
    need(not path.is_relative_to(root), 'FROZEN_OUTPUT_INSIDE_WAREHOUSE')


def evaluate(root, plan, digest, out, *, preflight, test_root=False):
    # An immutable reservation spends budget before we open the warehouse.
    # A killed process leaves the reservation and cannot silently reuse it.
    root = safe(root)
    preflight = safe(preflight)
    outside_warehouse(preflight, root)
    reserved = False
    try:
        out = safe(out)
        outside_warehouse(out, root)
        verify_plan(plan, digest)
        need(out == safe(plan['ledger_path']), 'FROZEN_LEDGER_PATH_MISMATCH')
        out.mkdir(parents=True, exist_ok=True)
        with exclusive(out):
            raw_pin = out / 'frozen-plan.sha256'
            write_immutable(raw_pin, (digest + '\n').encode())
            reservation = safe(out / 'attempt-1.pending.json')
            need(not reservation.exists(), 'FROZEN_TRIAL_BUDGET_EXHAUSTED')
            write_immutable(reservation, canonical(dict(plan_sha256=digest, ordinal=1, state='PENDING')))
            reserved = True
            result = dict(schema='aql.btc.paired-evaluation.v1', plan_sha256=digest,
                          source_class=EVIDENCE, grade='HISTORICAL_DESCRIPTIVE_ONLY',
                          real_pit_oos='NOT_ATTESTED', promotion=False, orders=0, trading_authority='NONE')
            try:
                result.update(compare(HistoricalWarehouse(root, symbol=SYMBOL, test_root=test_root), plan))
            except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
                result.update(verdict='INCONCLUSIVE', failure=f'{type(exc).__name__}: {exc}')
            result['result_sha256'] = seal(canonical(result))
            write_immutable(out / 'attempt-1.result.json', canonical(result))
    except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
        if not reserved:
            record_preflight(preflight, f'{type(exc).__name__}: {exc}')
        raise
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    frozen = commands.add_parser('freeze')
    frozen.add_argument('--out', type=Path, required=True)
    frozen.add_argument('--shadow-slow', type=int, default=26)
    frozen.add_argument('--ledger', type=Path, default=OWNER_LEDGER)
    paired = commands.add_parser('evaluate')
    paired.add_argument('--plan', type=Path, required=True)
    paired.add_argument('--plan-sha256', required=True)
    paired.add_argument('--root', type=Path, required=True)
    paired.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()

    sys.addaudithook(deny_socket)
    warehouse = owner_path(OWNER_WAREHOUSE)
    preflight = owner_path(OWNER_PREFLIGHT)
    outside_warehouse(preflight, warehouse)
    try:
        out = owner_path(args.out)
        outside_warehouse(out, warehouse)
        if args.command == 'freeze':
            ledger = owner_path(args.ledger)
            outside_warehouse(ledger, warehouse)
            body = canonical(freeze(shadow_slow=args.shadow_slow, ledger_path=ledger))
            write_immutable(out, body)
            print(seal(body))
            return
        root = owner_path(args.root)
        need(root == warehouse, 'FROZEN_OWNER_WAREHOUSE_SCOPE')
        plan_path = owner_path(args.plan)
        outside_warehouse(plan_path, warehouse)
        with plan_path.open('rb') as stream:
            raw = stream.read(65537)
        need(len(raw) <= 65536 and seal(raw) == args.plan_sha256, 'FROZEN_PLAN_DIGEST_MISMATCH')
        plan = json.loads(raw)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        record_preflight(preflight, f'{type(exc).__name__}: {exc}')
        raise
    result = evaluate(root, plan, args.plan_sha256, out, preflight=preflight)
    print(canonical(result).decode())


if __name__ == '__main__':
    main()
