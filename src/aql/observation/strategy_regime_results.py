"""Descriptive per-regime results derived from verified position journal events."""

from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from math import sqrt

EVIDENCE = {'SYNTHETIC_TEST', 'BACKTEST', 'RETROSPECTIVE_PAPER',
            'LIVE_OBSERVATION', 'LIVE_PAPER'}
REGIMES = ('R1', 'R2', 'R3', 'UNKNOWN')


def wilson(wins, count):
    if not count:
        return None
    z = 1.959963984540054
    rate = wins / count
    center = rate + z * z / (2 * count)
    radius = z * sqrt(rate * (1 - rate) / count + z * z / (4 * count**2))
    divisor = 1 + z * z / count
    return [max(0, (center - radius) / divisor), min(1, (center + radius) / divisor)]


def _row(positions, fee, minimum):
    closed = sorted((events for events in positions if events[-1].kind == 'closed'),
                    key=lambda events: (events[-1].event_ms, events[-1].position_id))
    net = []
    equity = peak = Decimal(1)
    drawdown = Decimal(0)
    for events in closed:
        opened, exited = events[0], events[-1]
        # Charge the pinned fee assumption to the journaled price pair.
        change = Decimal(exited.price) * (1 - fee) / (Decimal(opened.price) * (1 + fee)) - 1
        net.append(change)
        equity *= 1 + change
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    count = len(net)
    wins = sum(value > 0 for value in net)
    unresolved = sum(json.loads(events[-1].reason or '{}').get('status') in {'EXIT_PENDING', 'UNRESOLVED'}
                     for events in positions if events[-1].kind != 'closed')
    return dict(closed_trades=count, wins=wins, losses=sum(value < 0 for value in net),
                break_evens=sum(value == 0 for value in net),
                win_rate=wins / count if count else None, win_rate_ci=wilson(wins, count),
                net_expectancy=str(sum(net) / count) if count else None,
                max_drawdown=str(drawdown) if count else None,
                entry_regime_month_return=str(equity - 1) if count else None,
                portfolio_regime_return=None, regime_exposure=None, coverage=None,
                open_positions=len(positions) - count, unresolved_positions=unresolved,
                missingness=['MARKED_PORTFOLIO_AND_OPPORTUNITY_EVIDENCE_UNAVAILABLE'],
                sample_status=('NO_EVIDENCE' if not positions else
                               'MINIMUM_MET' if count >= minimum else 'INSUFFICIENT_SAMPLE'))


def _pin(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def journal_pin(journal):
    return _pin([asdict(event) for event in journal.ledger.events.values()])


def _verified_regime(journal, entry, context, run):
    from aql.observation.directional_regime import Definition, snapshot
    from tools.realtime_market_feed.close_io import read

    reference = context.get('regime_evidence_sha256')
    if not isinstance(reference, str) or len(reference) != 64 or set(reference) - set('0123456789abcdef'):
        return 'UNKNOWN', 'NO_REFERENCE' if reference is None else 'UNVERIFIED'
    activation = context.get('policy', {}).get('activation') or {}
    if any(activation.get(key) != run[key] for key in ('profile_sha256', 'classifier_sha256', 'evaluation_sha256', 'fee_bps')):
        return 'UNKNOWN', 'UNVERIFIED'
    try:
        evidence = read(journal.path.parent / f'{reference}.regime.json', reference)
        if (evidence['custody_sha256'] != context.get('custody_sha256')
                or evidence['classified_close_ms'] != entry.event_ms
                or evidence['decision_ms'] != entry.received_ms):
            return 'UNKNOWN', 'UNVERIFIED'
        result = snapshot(Definition(**evidence['classifier']), evidence['prices_by_symbol'],
                          symbol=context['policy']['symbol'], close_ms=entry.event_ms,
                          decision_ms=entry.received_ms, expected_pin=run['classifier_sha256'])
        return result['coin_regime'], 'VERIFIED'
    except FileNotFoundError:
        return 'UNKNOWN', 'UNAVAILABLE'
    except (KeyError, ValueError, TypeError, OSError):
        return 'UNKNOWN', 'UNVERIFIED'


def report(journal, *, strategy_sha256, months, evidence_class, fee_bps, minimum,
           run, expected_run_sha256):
    """Read the ledger from the existing durable journal, including explicit empty groups."""
    if (evidence_class not in EVIDENCE or type(fee_bps) is not int or not 0 <= fee_bps < 10_000
            or type(minimum) is not int or minimum < 1 or not months or len(set(months)) != len(months)):
        raise ValueError('REGIME_REPORT_SCOPE')
    if evidence_class == 'LIVE_PAPER':
        raise ValueError('LIVE_PAPER_CUSTODY_VERIFIER_REQUIRED')
    fields = {'months', 'minimum', 'strategy_sha256', 'profile_sha256', 'classifier_sha256', 'evaluation_sha256',
              'journal_sha256', 'evidence_class', 'fee_bps', 'execution_price_basis'}
    if (type(run) is not dict or set(run) != fields or _pin(run) != expected_run_sha256
            or run['months'] != months or type(run['minimum']) is not int or run['minimum'] != minimum
            or run['strategy_sha256'] != strategy_sha256 or run['evidence_class'] != evidence_class
            or type(run['fee_bps']) is not int or run['fee_bps'] != fee_bps
            or run['journal_sha256'] != journal_pin(journal)
            or run['execution_price_basis'] != 'JOURNALED_PRICE_SLIPPAGE_UNATTESTED'
            or any(type(run[key]) is not str or len(run[key]) != 64
                   or set(run[key]) - set('0123456789abcdef') for key in
                   ('profile_sha256', 'classifier_sha256', 'evaluation_sha256'))):
        raise ValueError('REGIME_REPORT_RUN_BINDING')
    for month in months:
        if datetime.strptime(month, '%Y-%m').strftime('%Y-%m') != month:
            raise ValueError('REGIME_REPORT_MONTH')
    groups = {(month, regime): [] for month in sorted(months) for regime in REGIMES}
    census = []
    for position_id, events in sorted(journal.ledger.positions.items()):
        first = events[0]
        # Only journal evidence explicitly bound to the requested class may enter the report.
        if any(event.source != evidence_class for event in events):
            raise ValueError('REGIME_REPORT_MIXED_EVIDENCE')
        context = json.loads(first.reason or '{}')
        claimed = context.get('strategy_sha256', context.get('policy', {}).get('strategy_sha256'))
        if claimed != strategy_sha256:
            raise ValueError('REGIME_REPORT_STRATEGY_PIN')
        activation = context.get('policy', {}).get('activation')
        if activation is not None and (activation.get('fee_bps') != fee_bps
                                       or activation.get('execution') != 'SYNTHETIC_CLOSE_SLIPPAGE_UNATTESTED'):
            raise ValueError('REGIME_REPORT_EXECUTION_BINDING')
        month = datetime.fromtimestamp(first.event_ms / 1000, timezone.utc).strftime('%Y-%m')
        if month in months:
            regime, verification = _verified_regime(journal, first, context, run)
            census.append(dict(position_id=position_id, entry_event_id=first.event_id,
                               reference_sha256=context.get('regime_evidence_sha256'),
                               verification=verification, coin_regime=regime))
            groups[month, regime].append(events)
    rows = [dict(month=month, coin_regime=regime, **_row(positions, Decimal(fee_bps) / 10_000, minimum))
            for (month, regime), positions in groups.items()]
    census_pin = _pin(census)
    body = dict(schema='aql.strategy-regime-results.v1', evidence_class=evidence_class,
                strategy_sha256=strategy_sha256, fee_bps_per_side=fee_bps,
                regime_evidence_census=census, regime_evidence_census_sha256=census_pin,
                effective_inputs_sha256=_pin(dict(run_sha256=expected_run_sha256,
                                                  regime_evidence_census_sha256=census_pin)),
                run_sha256=expected_run_sha256, profile_sha256=run['profile_sha256'],
                classifier_sha256=run['classifier_sha256'], evaluation_sha256=run['evaluation_sha256'],
                input_journal_sha256=run['journal_sha256'], slippage_basis='UNATTESTED',
                confidence_method='WILSON_95_INDEPENDENT_BERNOULLI_ASSUMPTION',
                confidence_limit='Correlated trades violate independence. Dependence-aware methods are pending.',
                drawdown_basis='CLOSE_TO_CLOSE_COMPOUNDED_TRADES',
                monthly_basis='ENTRY_UTC_MONTH_COMPOUNDED_TRADE_RETURNS',
                rows=rows, orders=0, trading_authority='NONE')
    raw = json.dumps(body, sort_keys=True, separators=(',', ':')).encode()
    return dict(body, report_sha256=sha256(raw).hexdigest())
