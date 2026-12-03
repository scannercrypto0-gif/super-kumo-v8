"""Retrospective BTC Paper simulation for one independently qualified registration."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import asdict
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / 'src'), str(root)]

from aql.observation.contracts import CONTEXT_KEYS, ContextValue, canonical, digest
from aql.observation.position_journal import DurablePositionJournal
from aql.observation.positions import PositionEvent
from aql.paper_sim.contracts import Policy, need, sha
from aql.research_timeframes import project_finalized_1m
from aql.warehouse.commit import INTENT, remove_scratch
from aql.warehouse.engine import DAY, HistoricalWarehouse
from aql.warehouse.research_inventory import deny_socket, owner_path, scoped_inventory
from aql.warehouse.storage import _writer_lock, durable_replace
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_paper_registration import verify_qualified_scope
from tools.realtime_market_feed.close_io import read
from tools.realtime_market_feed.native_consumers import _safe_generated_path
from tools.scanner_strategy_f.research_e2e_diagnostic import STEP, _eval_strategy

MINUTE = 60_000
MAX_BARS = 672
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
SOURCE = 'PAPER_SIM_RETROSPECTIVE_NOT_VENUE_V1'
SNAPSHOT = 'aql.market-state.snapshot.v1'
FIELDS = frozenset(('gold', 'dollar_index', 'btc_dominance', 'btc_realized_price',
                    'us_policy_rate', 'gold_silver_ratio', 'us_equity_index', 'news_flag'))
POINT = frozenset(('state', 'observation_ms', 'publication_ms', 'ingested_ms',
                   'available_at_ms', 'value', 'source', 'reason'))
JOB_FIELDS = frozenset(('schema', 'warehouse_root', 'start_ms', 'end_ms', 'definition',
                        'authorization', 'authorization_sha256', 'registration_sha256',
                        'trust_sha256', 'owner_trust_approval', 'owner_trust_approval_sha256',
                        'market_snapshots'))


def _window(start, end):
    need(type(start) is int and type(end) is int and 0 <= start < end <= HOLDOUT_START_MS,
         'HOLDOUT_OR_WINDOW_SCOPE')
    need(start % STEP == end % STEP == 0 and (end - start) // STEP <= MAX_BARS,
         'WINDOW_GRID_OR_BOUND')


def _market_snapshots(document):
    snapshots = document if isinstance(document, list) else [document]
    need(0 < len(snapshots) <= MAX_BARS, 'SNAPSHOT_COUNT')
    seen = set()
    for snapshot in snapshots:
        need(type(snapshot) is dict and set(snapshot) == {
            'schema', 'as_of_ms', 'fields', 'context', 'state', 'snapshot_sha256',
        } and snapshot['schema'] == SNAPSHOT and type(snapshot['state']) is str
             and bool(snapshot['state']), 'SNAPSHOT_SCHEMA')
        stamp = snapshot['as_of_ms']
        need(type(stamp) is int and 0 <= stamp < HOLDOUT_START_MS and stamp not in seen,
             'SNAPSHOT_TIME')
        seen.add(stamp)
        need(snapshot['snapshot_sha256'] == digest({
            k: v for k, v in snapshot.items() if k != 'snapshot_sha256'}), 'SNAPSHOT_PIN')
        need(type(snapshot['context']) is dict and set(snapshot['context']) == CONTEXT_KEYS
             and type(snapshot['fields']) is dict and set(snapshot['fields']) == FIELDS,
             'SNAPSHOT_FIELDS')
        for item in snapshot['context'].values():
            ContextValue(**item).validate(stamp)
        for name, field in snapshot['fields'].items():
            need(type(field) is dict and set(field) == POINT, 'SNAPSHOT_POINT')
            if field['state'] == 'UNAVAILABLE':
                need(type(field['reason']) is str and bool(field['reason'])
                     and all(field[key] is None for key in POINT - {'state', 'reason'}),
                     'SNAPSHOT_UNAVAILABLE_PROVENANCE')
            else:
                observed, published, ingested, available = (
                    field[k] for k in ('observation_ms', 'publication_ms', 'ingested_ms', 'available_at_ms')
                )
                need(field['state'] == 'AVAILABLE' and type(field['value']) is str
                     and type(field['source']) is str and bool(field['source'])
                     and field['reason'] is None
                     and all(type(t) is int for t in (observed, ingested, available))
                     and 0 <= observed <= ingested <= available <= stamp
                     and (published is None or type(published) is int and observed <= published <= ingested),
                     'SNAPSHOT_FUTURE_OR_INVALID_POINT')
                value = Decimal(field['value'])
                need(value.is_finite() and (name != 'news_flag' or value in (0, 1)),
                     'SNAPSHOT_POINT_VALUE')
    return sorted(snapshots, key=lambda snapshot: snapshot['as_of_ms'])


def _read_snapshots(reference):
    need(type(reference) is dict and set(reference) == {'path', 'sha256'}
         and sha(reference['sha256']), 'MARKET_SNAPSHOT_REFERENCE')
    path = _safe_generated_path(reference['path'], generated=False)
    need(path.is_file() and 0 < path.stat().st_size <= MAX_SNAPSHOT_BYTES, 'MARKET_SNAPSHOT_FILE')
    with path.open('rb') as stream:
        raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
    need(len(raw) <= MAX_SNAPSHOT_BYTES and hashlib.sha256(raw).hexdigest() == reference['sha256'],
         'MARKET_SNAPSHOT_FILE_PIN')
    return _market_snapshots(json.loads(raw))


def _unavailable(at_ms):
    body = dict(schema=SNAPSHOT, as_of_ms=at_ms,
                state='us_equity_index=UNKNOWN|dollar_index=UNKNOWN',
                fields={name: dict.fromkeys(POINT, None) | {
                    'state': 'UNAVAILABLE', 'reason': 'NO_SNAPSHOT_AVAILABLE_AT_DECISION'
                } for name in FIELDS},
                context={name: asdict(ContextValue(None, None, None, None,
                                                   'NO_SNAPSHOT_AVAILABLE_AT_DECISION'))
                         for name in CONTEXT_KEYS})
    return dict(body, snapshot_sha256=digest(body))


def _warehouse_bars(warehouse, start, end):
    """Only open requested days; verify native digests and reject every missing minute."""
    _window(start, end)
    days = range(start // DAY * DAY, end, DAY)

    need(not warehouse.path(INTENT).exists(), 'WAREHOUSE_COMMIT_PENDING')
    source = []
    for day in days:
        for row in warehouse._existing(day):
            opened = row['open_ms']
            if start <= opened < end:
                need(opened == start + len(source) * MINUTE, 'WAREHOUSE_MINUTE_GAP')
                source.append(dict(symbol='BTCUSDT', interval='1m', open_ms=opened, final=True,
                                   source_sha256=row['constituent_sha256'][0],
                                   available_at_ms=row['available_at_ms'],
                                   **{k: row[k] for k in ('o', 'h', 'l', 'c', 'v')}))
    need(len(source) == (end - start) // MINUTE, 'WAREHOUSE_MINUTE_GAP')
    need(not warehouse.path(INTENT).exists(), 'WAREHOUSE_COMMIT_PENDING')
    bars = []
    for i in range(0, len(source), STEP // MINUTE):
        row = project_finalized_1m(source[i:i + STEP // MINUTE], '15m')
        bars.append(dict(bar_open_ms=row['open_ms'], bar_close_ms=row['close_exclusive_ms'] - 1,
                         **{name: float(row[key]) for name, key in zip(
                             ('open', 'high', 'low', 'close', 'volume'), ('o', 'h', 'l', 'c', 'v'))}))
    return bars


def _events(definition, policy, bars, snapshots, run_sha):
    """Process closed-bar signals, next-open model fills and uncertain OHLC conservatively."""
    signals = _eval_strategy(definition, bars)
    need(len(signals) == len(bars), 'SCANNER_DENOMINATOR')
    times = [snapshot['as_of_ms'] for snapshot in snapshots]
    events = []
    pending = None
    active = None
    cash = Decimal(policy.capital)
    fee = Decimal(policy.taker_fee_bps) / 10000
    slip = (Decimal(policy.half_spread_bps) + Decimal(policy.slippage_bps)) / 10000
    risk = definition.spec['risk']
    for index, (row, (closed, signal)) in enumerate(zip(bars, signals)):
        opened = row['bar_open_ms']
        need(0 <= opened <= closed == row['bar_close_ms'] < HOLDOUT_START_MS and
             signal in {'ENTRY_SIGNAL', 'EXIT_SIGNAL', 'NO_SIGNAL', 'UNKNOWN'}, 'SCANNER_BAR_SCOPE')
        price = Decimal(str(row['open']))
        if pending is not None:
            action, decision = pending
            need(opened == decision + 1, 'FILL_NOT_NEXT_OPEN')
            if action == 'ENTRY_SIGNAL':
                execution = price * (1 + slip)
                notional = min(Decimal(policy.max_notional), cash * Decimal(str(risk['max_exposure'])),
                               cash / (1 + fee))
                units = notional / execution
                cash -= notional * (1 + fee)
                scope = 'paper:' + digest([run_sha, opened])
                mark = bisect_right(times, decision) - 1
                snapshot = snapshots[mark] if mark >= 0 else _unavailable(decision)
                active = (scope, index, price, units)
                events.append(PositionEvent(
                    scope, 'entry', 'opened', opened, closed, SOURCE, str(execution),
                    canonical(dict(run_sha256=run_sha, reason='MODELED_NEXT_OPEN_ENTRY',
                                   source_class='RETROSPECTIVE_NON_PIT', market_state=snapshot,
                                   units=str(units), decision_ms=decision, orders=0,
                                   trading_authority='NONE'))))
            else:
                scope, _, _, units = active
                execution = price * (1 - slip)
                cash += units * execution * (1 - fee)
                events.append(PositionEvent(scope, 'exit', 'closed', opened, closed, SOURCE, str(execution),
                                            canonical(dict(reason='MODELED_NEXT_OPEN_EXIT',
                                                           decision_ms=decision))))
                active = None
            pending = None

        if active is not None:
            scope, opened_index, entry_price, _ = active
            stop = entry_price * (1 - Decimal(str(risk['stop_fraction'])))
            target = entry_price * (1 + Decimal(str(risk['target_fraction'])))
            if Decimal(str(row['low'])) <= stop or Decimal(str(row['high'])) >= target or signal == 'UNKNOWN':
                events.append(PositionEvent(scope, 'unknown', 'quote', closed, closed, SOURCE,
                                            reason=canonical(dict(reason='UNOBSERVABLE_PAPER_OUTCOME'))))
                break
            if signal == 'EXIT_SIGNAL' or index + 1 - opened_index >= risk['holding_bars']:
                pending = ('EXIT_SIGNAL', closed)
        elif signal == 'ENTRY_SIGNAL' and cash > 0:
            pending = (signal, closed)
    return events


def _registered(job):
    receipt, output = verify_qualified_scope(
        job['authorization'], job['authorization_sha256'], trust_pin=job['trust_sha256'],
        trust_approval_path=job['owner_trust_approval'],
        trust_approval_pin=job['owner_trust_approval_sha256'],
    )
    recorded = read(output / (job['authorization_sha256'] + '.json'), job['registration_sha256'])
    need(recorded == receipt and recorded['status'] == 'REGISTERED_QUALIFIED_PAPER',
         'QUALIFIED_REGISTRATION_MISMATCH')
    authorization = read(job['authorization'], job['authorization_sha256'])
    return recorded, output, Policy(**authorization['policy'])


def _publish_events(output, events, verify_inventory):
    """Publish one verified journal generation with an automatically released OS lock."""
    path = _safe_generated_path(output / 'btc-paper-position-events.jsonl', generated=False)
    pending = _safe_generated_path(path.with_suffix('.pending'), generated=False)
    sidecar = _safe_generated_path(path.with_name(path.name + '.writer.lock'), generated=False)
    pending_sidecar = _safe_generated_path(pending.with_name(pending.name + '.writer.lock'),
                                          generated=False)
    with _writer_lock(path.with_suffix('.runner.lock')):
        # A stopped runner can leave artifacts only under its reserved staging names.
        # An orphan/torn production journal from a foreign writer still fails closed.
        need(not sidecar.exists(), 'JOURNAL_FOREIGN_WRITER_OR_ORPHAN')
        remove_scratch(pending_sidecar)
        remove_scratch(pending)
        prior = list(DurablePositionJournal(path).ledger.events.values())
        need(prior == events[:len(prior)], 'JOURNAL_REPLAY_PREFIX_CONFLICT')
        verify_inventory()
        if prior == events:
            return
        if path.exists():
            shutil.copyfile(path, pending)
        staging = DurablePositionJournal(pending)
        for event in events[len(prior):]:
            staging.append(event)
        need(list(DurablePositionJournal(pending).ledger.events.values()) == events,
             'JOURNAL_STAGING_REPLAY_CONFLICT')
        verify_inventory()
        need(not sidecar.exists() and list(DurablePositionJournal(path).ledger.events.values()) == prior,
             'JOURNAL_CONCURRENT_CHANGE')
        durable_replace(pending, path)


def _run(job, *, dry_run):
    need(type(job) is dict and set(job) == JOB_FIELDS and
         job['schema'] == 'aql.atlas.paper-runner-job.v1', 'JOB_SCHEMA')
    start, end = job['start_ms'], job['end_ms']
    _window(start, end)
    registration, output, policy = _registered(job)
    definition = StrategyDefinition.from_dict(job['definition'], registry=IndicatorRegistryV2())
    need(definition.digest == registration['strategy_sha256'], 'EXACT_STRATEGY_VERSION_REQUIRED')
    warehouse = HistoricalWarehouse(job['warehouse_root'], test_root=True)
    need(not output.is_relative_to(warehouse.root) and not warehouse.root.is_relative_to(output),
         'JOURNAL_WAREHOUSE_OVERLAP')
    source = job['market_snapshots']
    snapshots = [] if source is None else _read_snapshots(source)
    before = scoped_inventory(warehouse)

    def verify_inventory():
        after = scoped_inventory(warehouse)
        need(before == after, 'WAREHOUSE_RESEARCH_INVENTORY_CHANGED')
        return after

    try:
        bars = _warehouse_bars(warehouse, start, end)
        run_sha = digest(dict(job=job, registration=registration, bars=bars))
        with localcontext() as ctx:
            ctx.prec = 36
            events = _events(definition, policy, bars, snapshots, run_sha)
        if not dry_run:
            _publish_events(output, events, verify_inventory)
    finally:
        after = verify_inventory()
    report = dict(status='RETROSPECTIVE_PAPER_MODEL_ONLY', source_class='RETROSPECTIVE_NON_PIT',
                  trading_authority='NONE', orders=0, start_ms=start, end_exclusive_ms=end,
                  bar_count=len(bars), run_sha256=run_sha, events=[asdict(event) for event in events],
                  warehouse_inventory_before=before, warehouse_inventory_after=after,
                  cost_assumptions=dict(taker_fee_bps_per_side=policy.taker_fee_bps,
                                        half_spread_bps_per_side=policy.half_spread_bps,
                                        slippage_bps_per_side=policy.slippage_bps,
                                        fill='SIMULATED_NEXT_OPEN', maker_execution=False))
    return dict(report, report_sha256=digest(report))


def run(job_path, job_pin, *, dry_run):
    """Owner entry point. Guard all operator paths before replay."""
    job_path = owner_path(job_path)
    job = read(job_path, job_pin)
    need(type(job) is dict and set(job) == JOB_FIELDS, 'JOB_SCHEMA')
    _window(job['start_ms'], job['end_ms'])
    warehouse = owner_path(job['warehouse_root'])
    need(not job_path.parent.is_relative_to(warehouse), 'SIGNATURE_SCRATCH_WAREHOUSE_OVERLAP')
    for key in ('authorization', 'owner_trust_approval'):
        owner_path(job[key])
    if job['market_snapshots'] is not None:
        owner_path(job['market_snapshots']['path'])
    authorization = read(job['authorization'], job['authorization_sha256'])
    for key in ('trust', 'bundle', 'plan', 'factory_result', 'output_root'):
        owner_path(authorization[key])
    for path in authorization['protected_roots']:
        owner_path(path)
    # The existing single-process verifier uses tempfile for its public proof
    # scratch files. Scope its directory for this owner operation.
    previous = tempfile.tempdir
    tempfile.tempdir = str(job_path.parent)
    try:
        return _run(job, dry_run=dry_run)
    finally:
        tempfile.tempdir = previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--job-sha256', required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    sys.addaudithook(deny_socket)
    print(json.dumps(run(args.job, args.job_sha256, dry_run=args.dry_run), sort_keys=True))


if __name__ == '__main__':
    main()
