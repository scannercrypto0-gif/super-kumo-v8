"""Produce a descriptive BTC regime EDGE report from a sealed research artifact."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
import re
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.gap_census import request_window
from aql.warehouse.research_inventory import (
    INVENTORY_SCOPE, deny_socket, owner_path, refuse_pending_commit, scoped_inventory,
)
from aql.warehouse.storage import canonical, need, safe, seal
from tools.btc_pipeline_proof import DAY, END, MINUTE, START, SYMBOL, HistoricalWarehouse, read_slice
from tools.btc_price_regime import FOUR_HOURS, REGIMES, REGIME_V1, REGIME_V1_SHA256, UNKNOWN, closed_labels, entry_regime
from tools.realtime_market_feed.close_io import write_immutable

EVIDENCE = 'RETROSPECTIVE_NON_PIT'
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
WILSON_Z = 1.959963984540054


def load_artifact(path):
    info = path.stat()
    need(path.is_file() and info.st_nlink == 1 and 0 < info.st_size <= MAX_ARTIFACT_BYTES,
         'BTC_EDGE_ARTIFACT_BOUND')
    with path.open('rb') as stream:
        raw = stream.read(MAX_ARTIFACT_BYTES + 1)
    need(len(raw) <= MAX_ARTIFACT_BYTES, 'BTC_EDGE_ARTIFACT_BOUND')
    return json.loads(raw)


def verify_seal(artifact, field):
    need(type(artifact) is dict and field in artifact, 'BTC_EDGE_ARTIFACT_UNSEALED')
    body = {key: value for key, value in artifact.items() if key != field}
    try:
        intact = artifact[field] == seal(canonical(body))
    except (TypeError, ValueError):
        intact = False
    need(intact, 'BTC_EDGE_ARTIFACT_DIGEST')


def check_entry(trade, start, end):
    need(type(trade) is dict, 'BTC_EDGE_TRADE_ENTRY')
    opened = trade.get('entry_open_ms')
    decision = trade.get('entry_signal_close_ms')
    need(type(opened) is int and type(decision) is int and start < opened < end
         and opened % MINUTE == 0 and decision == opened - 1, 'BTC_EDGE_TRADE_ENTRY')
    return opened


def check_arm(arm, start, end):
    trades = arm.get('trades')
    need(type(trades) is list and type(arm.get('trade_count')) is int
         and len(trades) == arm['trade_count'], 'BTC_EDGE_TRADE_COUNT')
    previous_exit = start
    for trade in trades:
        entered = check_entry(trade, start, end)
        exited = trade.get('exit_open_ms')
        decision = trade.get('exit_signal_close_ms')
        result = trade.get('net_return')
        need(type(exited) is int and type(decision) is int and exited % MINUTE == 0
             and previous_exit < entered < exited < end and decision == exited - 1,
             'BTC_EDGE_TRADE_ORDER')
        need(type(result) in (float, int) and math.isfinite(result) and result > -1,
             'BTC_EDGE_TRADE_RETURN')
        previous_exit = exited
    need('open_position' in arm, 'BTC_EDGE_OPEN_POSITION')
    position = arm['open_position']
    if position is not None:
        need(type(position) is dict and check_entry(position, start, end) > previous_exit
             and 'exit_open_ms' not in position, 'BTC_EDGE_OPEN_POSITION')
    months = arm.get('per_month')
    need(type(months) is list, 'BTC_EDGE_PORTFOLIO_MONTHS')
    expected = []
    for day in range(start // DAY * DAY, end, DAY):
        name = month_of(day)
        if not expected or name != expected[-1]:
            expected.append(name)
    need(all(type(row) is dict and type(row.get('net_return')) in (int, float)
             and math.isfinite(row['net_return']) for row in months)
         and [row.get('month') for row in months] == expected, 'BTC_EDGE_PORTFOLIO_MONTHS')


def inputs(artifact):
    paired = type(artifact) is dict and artifact.get('schema') == 'aql.btc.paired-evaluation.v1'
    field = 'result_sha256' if paired else 'report_sha256'
    verify_seal(artifact, field)
    need(type(artifact.get('orders')) is int and artifact['orders'] == 0
         and artifact.get('trading_authority') == 'NONE' and artifact.get('source_class') == EVIDENCE
         and artifact.get('holdout_start_ms') == HOLDOUT_START_MS
         and artifact.get('symbol') == SYMBOL, 'BTC_EDGE_ARTIFACT_SCOPE')
    if paired:
        need(artifact.get('promotion') is False and artifact.get('real_pit_oos') == 'NOT_ATTESTED'
             and 'failure' not in artifact, 'BTC_EDGE_PAIRED_RESULT_SCOPE')
        need(artifact.get('regime_sha256') == REGIME_V1_SHA256, 'BTC_EDGE_PAIRED_REGIME_PIN')
        window = artifact.get('evaluated_window')
        arms = artifact.get('arms')
        need(type(window) is dict and type(arms) is dict and set(arms) == {'base', 'shadow'},
             'BTC_EDGE_PAIRED_EVIDENCE_MISSING')
        for name, arm in arms.items():
            need(type(arm) is dict, 'BTC_EDGE_ARM_IDENTITY')
            expected = ('btc-ema8-21-v1' if name == 'base'
                        else f"btc-shadow-slow-{arm.get('slow')}-v1")
            need(arm.get('strategy_version') == expected and type(arm.get('fast')) is int
                 and arm['fast'] == 8 and type(arm.get('slow')) is int
                 and (arm['slow'] == 21 if name == 'base' else 9 <= arm['slow'] <= 40 and arm['slow'] != 21),
                 'BTC_EDGE_ARM_IDENTITY')
        label = 'FROZEN_EVALUATION_WINDOW_DESCRIPTIVE'
    else:
        assumptions = artifact.get('assumptions')
        need(artifact.get('status') == 'RESEARCH_ONLY' and artifact.get('interval') == '1m'
             and type(assumptions) is dict and assumptions.get('strategy') == 'EMA_8_21_CROSS',
             'BTC_EDGE_ARTIFACT_SCOPE')
        before = artifact.get('warehouse_inventory_before')
        need(artifact.get('inventory_scope') == INVENTORY_SCOPE
             and isinstance(before, str) and re.fullmatch(r'[0-9a-f]{64}', before)
             and artifact.get('warehouse_inventory_after') == before,
             'BTC_EDGE_BASELINE_INVENTORY_MISMATCH')
        window = artifact
        arms = {'base': dict(artifact, strategy_version='btc-ema8-21-v1', fast=8, slow=21)}
        label = 'BASELINE_POST_HOC_DESCRIPTIVE'
    start, end = window.get('first_open_ms'), window.get('end_exclusive_ms')
    request_window(start, end)
    need(START <= start < end <= END and start % MINUTE == end % MINUTE == 0
         and type(artifact.get('bar_count')) is int and artifact['bar_count'] == (end - start) // MINUTE,
         'BTC_EDGE_WINDOW_SCOPE')
    for arm in arms.values():
        check_arm(arm, start, end)
    return start, end, arms, label, artifact[field], paired


def month_of(timestamp):
    return datetime.fromtimestamp(timestamp / 1000, timezone.utc).strftime('%Y-%m')


def metrics(returns):
    count = len(returns)
    if not count:
        return dict(closed_trades=0, win_rate=None, wilson_95=None, net_expectancy=None,
                    group_max_drawdown=None, minimum_sample_met=False)
    win_rate = sum(result > 0 for result in returns) / count
    z2 = WILSON_Z**2
    denominator = 1 + z2 / count
    centre = (win_rate + z2 / (2 * count)) / denominator
    radius = WILSON_Z * math.sqrt((win_rate * (1 - win_rate) + z2 / (4 * count)) / count) / denominator
    equity = peak = drawdown = 0.0
    for result in returns:
        equity += math.log1p(result)
        peak = max(peak, equity)
        drawdown = max(drawdown, -math.expm1(equity - peak))
    return dict(closed_trades=count, win_rate=win_rate, wilson_95=[max(0, centre-radius), min(1, centre+radius)],
                net_expectancy=math.fsum(result / count for result in returns), group_max_drawdown=drawdown,
                minimum_sample_met=count >= 20)


def source_coverage(bars, labels, start, end):
    """Count full UTC buckets inside the window, grouped by close month."""
    totals = defaultdict(Counter)
    counts = Counter()
    invalid = set()
    for opened, _, _, _, _, close, _ in bars:
        boundary = (opened // FOUR_HOURS + 1) * FOUR_HOURS
        counts[boundary] += 1
        if type(close) not in (int, float) or not math.isfinite(close) or close <= 0:
            invalid.add(boundary)

    available = set()
    first_boundary = ((start + FOUR_HOURS - 1) // FOUR_HOURS + 1) * FOUR_HOURS
    for boundary in range(first_boundary, end + 1, FOUR_HOURS):
        usable = counts[boundary] == REGIME_V1['minute_census'] and boundary not in invalid
        if usable:
            available.add(boundary)
        classified = usable and labels.get(boundary, UNKNOWN) != UNKNOWN
        for month in (month_of(boundary - 1), 'ALL_MONTHS'):
            totals[month].update(expected_4h_bars=1, available_4h_bars=int(usable),
                                 classified_4h_bars=int(classified),
                                 unknown_4h_bars=int(not classified))
    months = sorted({month_of(day) for day in range(start // DAY * DAY, end, DAY)})
    fields = ('expected_4h_bars', 'available_4h_bars', 'classified_4h_bars', 'unknown_4h_bars')
    return ([dict(close_month_utc=month, **{field: totals[month][field] for field in fields})
             for month in [*months, 'ALL_MONTHS']], available)


def report_rows(arms, labels, *, available_boundaries=None):
    boundaries = tuple(labels)
    if available_boundaries is None:
        available_boundaries = {time for time, label in labels.items() if label != UNKNOWN}
    rows, portfolios = [], []
    for name, arm in arms.items():
        strategy = f"EMA_{arm['fast']}_{arm['slow']}_CROSS"
        identity = dict(symbol=SYMBOL, strategy=strategy, strategy_version=arm['strategy_version'],
                        evidence_type=EVIDENCE, arm=name, context_relationship='SAME_INSTRUMENT')
        groups, decision_coverage = defaultdict(list), defaultdict(Counter)
        for trade in arm['trades']:
            decision = trade['entry_signal_close_ms']
            regime = entry_regime(labels, boundaries, decision)
            index = bisect_right(boundaries, decision + 1) - 1
            available = index >= 0 and boundaries[index] in available_boundaries
            month = month_of(trade['entry_open_ms'])
            for key in ((month, regime), ('ALL_MONTHS', regime), ('ALL_MONTHS', 'ALL_REGIMES')):
                groups[key].append(trade['net_return'])
                decision_coverage[key].update(available=int(available), classified=int(regime != UNKNOWN))
        for month in [row['month'] for row in arm['per_month']] + ['ALL_MONTHS']:
            for regime in REGIMES + (('ALL_REGIMES',) if month == 'ALL_MONTHS' else ()):
                group = groups[month, regime]
                counts = decision_coverage[month, regime]
                rows.append(dict(identity, entry_month_utc=month, entry_regime=regime,
                                 market_context=regime, traded_coin_regime=regime,
                                 entry_decision_coverage=dict(expected=len(group),
                                                              available=counts['available'],
                                                              classified=counts['classified'],
                                                              unknown=len(group)-counts['classified']),
                                 **metrics(group)))
        portfolios.append(dict(identity, per_month=arm['per_month'], open_position=arm['open_position']))
    return rows, portfolios


def decision_coverage_by_month(rows):
    totals = defaultdict(Counter)
    for row in rows:
        month, regime = row['entry_month_utc'], row['entry_regime']
        if (month == 'ALL_MONTHS') == (regime == 'ALL_REGIMES'):
            totals[row['arm'], month].update(row['entry_decision_coverage'])
    return [dict(arm=arm, entry_month_utc=month, **counts)
            for (arm, month), counts in totals.items()]



def run(warehouse, artifact):
    start, end, arms, label, input_pin, paired = inputs(artifact)
    need(warehouse.symbol == SYMBOL and not warehouse.locked, 'BTC_EDGE_READ_ONLY_BTC_REQUIRED')
    refuse_pending_commit(warehouse)
    try:
        before = scoped_inventory(warehouse)
    except (OSError, ValueError) as exc:
        if paired:
            raise
        raise ValueError('BTC_EDGE_BASELINE_INVENTORY_UNVERIFIED') from exc
    if not paired:
        need(before == artifact['warehouse_inventory_before'], 'BTC_EDGE_BASELINE_INVENTORY_MISMATCH')
    try:
        refuse_pending_commit(warehouse)
        bars, _ = read_slice(warehouse, start, end)
        refuse_pending_commit(warehouse)
        bar_pin = seal(canonical(bars))
        if paired:
            need(bar_pin == artifact.get('input_sha256'), 'BTC_EDGE_PAIRED_BARS_DIGEST')
        labels = closed_labels(bars, start, end)
        coverage, available = source_coverage(bars, labels, start, end)
        rows, portfolios = report_rows(arms, labels, available_boundaries=available)
    finally:
        refuse_pending_commit(warehouse)
        need(before == scoped_inventory(warehouse), 'PIPELINE_WAREHOUSE_CHANGED')
    refuse_pending_commit(warehouse)
    body = dict(schema='aql.btc.regime-edge-report.v1', status='RESEARCH_ONLY', label=label,
                source_class=EVIDENCE, qualification='NOT_ATTESTED', promotion=False,
                orders=0, trading_authority='NONE', holdout_start_ms=HOLDOUT_START_MS,
                start_ms=start, end_exclusive_ms=end, trade_artifact_sha256=input_pin,
                price_bars_sha256=bar_pin, warehouse_inventory_sha256=before,
                execution_assumptions=artifact.get('execution' if paired else 'assumptions'),
                inventory_scope=INVENTORY_SCOPE, regime=dict(REGIME_V1), regime_sha256=REGIME_V1_SHA256,
                rows=rows, source_bar_coverage_by_close_month=coverage,
                entry_decision_coverage_by_entry_month=decision_coverage_by_month(rows),
                monthly_mark_to_market_portfolio=portfolios,
                methods=dict(win_rate='NET_RETURN_STRICTLY_POSITIVE',
                             win_rate_interval='WILSON_95_DESCRIPTIVE_IGNORES_TRADE_TIME_DEPENDENCE',
                             group_drawdown='COMPOUNDED_CLOSED_TRADE_NET_RETURNS_FROM_UNIT_EQUITY',
                             source_coverage='FULL UTC FOUR-HOUR BUCKETS INSIDE WINDOW; CLOSE MONTH USES END MINUS ONE MS',
                             entry_decision_coverage='CLOSED TRADES BY ENTRY MONTH; LATEST CLOSED BUCKET',
                             coverage_unknown='EXPECTED MINUS CLASSIFIED; INCLUDES MISSING AND WARMUP',
                             warmup_scope='STARTS_AT_ARTIFACT_WINDOW; NO EARLIER PRICE SEED',
                             minimum_closed_trades=20, r3='SIDEWAYS_OR_UNCLEAR_OR_MIXED_TREND'),
                limits=['ONE_ACCEPTED_183_DAY_SLICE_OR_SUBWINDOW', 'ONE_STRATEGY_FAMILY',
                        'IN_SAMPLE_DESCRIPTIVE', 'NO_PIT_OR_EDGE_CLAIM',
                        'DEVELOPMENT_AND_VALIDATION_NOT_EVALUATED_BY_THIS_REPORT'])
    return dict(body, report_sha256=seal(canonical(body)))


def write_report(warehouse, artifact, out):
    out = safe(out).resolve()
    need(not out.is_relative_to(warehouse.root.resolve()), 'BTC_EDGE_OUTPUT_INSIDE_WAREHOUSE')
    report = run(warehouse, artifact)
    out = safe(out)
    need(not out.is_relative_to(warehouse.root.resolve()), 'BTC_EDGE_OUTPUT_INSIDE_WAREHOUSE')
    out.mkdir(parents=True, exist_ok=True)
    lines = [report['label'], f"Report SHA-256 {report['report_sha256']}",
             'Descriptive in-sample only. No PIT, edge, qualification or promotion claim.',
             'Wilson intervals ignore time dependence between trades.']
    for row in report['rows']:
        if row['entry_month_utc'] == 'ALL_MONTHS':
            lines.append(f"{row['strategy_version']} {row['entry_regime']} | "
                         f"closed trades={row['closed_trades']} | expectancy={row['net_expectancy']} | "
                         f"minimum sample met={row['minimum_sample_met']}")
    write_immutable(out / 'btc-edge-report.json', canonical(report) + b'\n')
    write_immutable(out / 'btc-edge-report.txt', ('\n'.join(lines) + '\n').encode())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--artifact', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    sys.addaudithook(deny_socket)
    root, artifact, out = map(owner_path, (args.root, args.artifact, args.out))
    need(not artifact.is_relative_to(root) and not out.is_relative_to(root),
         'BTC_EDGE_OUTPUT_OR_ARTIFACT_INSIDE_WAREHOUSE')
    evidence = load_artifact(artifact)
    inputs(evidence)
    result = write_report(HistoricalWarehouse(root, symbol=SYMBOL), evidence, out)
    print(result['report_sha256'])


if __name__ == '__main__':
    main()
