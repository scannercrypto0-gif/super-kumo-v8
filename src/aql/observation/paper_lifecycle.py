"""Offline SYNTHETIC_TEST proof of the Paper/Secretary journal handoff."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from aql.observation.contracts import canonical
from tools.realtime_market_feed.close_io import write_immutable
import json

from aql.observation.positions import PositionEvent
from tools.atlas_holdout import HOLDOUT_START_MS

SOURCE = 'SYNTHETIC_TEST'


@dataclass(frozen=True)
class Observation:
    identity: str
    symbol: str
    closed_ms: int
    received_ms: int
    price: str | None
    scanner_offered: bool
    clock_ok: bool
    custody_sha256: str | None = None
    regime_evidence_sha256: str | None = None


def apply_synthetic(journal, observation, *, strategy_sha256, symbol, holding_ms, max_age_ms, decide, exit_decision=lambda _: False, route=None, activation=None):
    """One qualified-callable fixture, one coin and one active position.

    The recovery rule takes the first eligible observed close when exit is due.
    Its fixture entry is modeled at the observed close for lifecycle verification.
    This interface accepts no live feed, registration or owner job.
    """
    obs = observation
    if (obs.symbol != symbol or not obs.identity or type(obs.closed_ms) is not int
            or type(obs.received_ms) is not int
            or not 0 <= obs.closed_ms <= obs.received_ms < HOLDOUT_START_MS
            or type(holding_ms) is not int or holding_ms <= 0
            or type(max_age_ms) is not int or max_age_ms < 0
            or type(obs.scanner_offered) is not bool or type(obs.clock_ok) is not bool):
        raise ValueError('SYNTHETIC_OBSERVATION_SCOPE')
    policy = dict(strategy_sha256=strategy_sha256, symbol=symbol, holding_ms=holding_ms,
                  max_age_ms=max_age_ms, activation=activation)
    input_bytes = json.dumps(obs.__dict__, sort_keys=True).encode()
    fingerprint = sha256(input_bytes).hexdigest()
    events = list(journal.ledger.events.values())
    for event in events:
        context = json.loads(event.reason or '{}') if event.source == SOURCE else {}
        if context.get('policy') != policy:
            raise ValueError('SYNTHETIC_JOURNAL_SCOPE')
        if event.event_id == obs.identity:
            if context['input_sha256'] != fingerprint:
                raise ValueError('SYNTHETIC_OBSERVATION_CONFLICT')
            return context['status']

    decision_root = journal.path.with_suffix('.decisions')
    evidence_id = sha256(obs.identity.encode()).hexdigest()
    existing = decision_root / f'{evidence_id}.json'
    def record(status, reason):
        decision_root.mkdir(exist_ok=True, parents=True)
        write_immutable(existing, canonical(dict(policy=policy, identity=obs.identity,
                        input_sha256=fingerprint, event_ms=obs.closed_ms, received_ms=obs.received_ms, status=status,
                        reason=reason, evidence_class=SOURCE, orders=0, trading_authority='NONE')).encode())
        return status

    if existing.exists():
        prior = json.loads(existing.read_bytes())
        if prior['input_sha256'] != fingerprint or prior['policy'] != policy:
            raise ValueError('SYNTHETIC_OBSERVATION_CONFLICT')
        return prior['status']

    active = [items for items in journal.ledger.positions.values() if items[-1].kind != 'closed']
    retained = [json.loads(item.read_bytes()) for item in decision_root.glob('*.json')]
    if any(item['policy'] != policy for item in retained):
        raise ValueError('SYNTHETIC_JOURNAL_SCOPE')
    if ((events and (obs.closed_ms <= events[-1].event_ms or obs.received_ms < events[-1].received_ms))
            or any(obs.closed_ms <= item['event_ms'] or obs.received_ms < item['received_ms']
                   for item in retained if item['status'] != 'OUT_OF_ORDER')):
        return record('OUT_OF_ORDER', 'OBSERVATION_AFTER_NEWER_EVENT')
    try:
        price = Decimal(obs.price) if isinstance(obs.price, str) else None
    except InvalidOperation:
        price = None
    if not obs.clock_ok:
        blocked_reason = 'CLOCK_INVALID'
    elif obs.price is None:
        blocked_reason = 'FEED_INTERRUPTED'
    elif price is None or not price.is_finite() or price <= 0:
        blocked_reason = 'INVALID_PRICE'
    elif obs.received_ms - obs.closed_ms > max_age_ms:
        blocked_reason = 'STALE_PRICE'
    else:
        blocked_reason = None
    eligible = blocked_reason is None
    if active:
        opened = active[0][0]
        position_id = opened.position_id
        due = obs.received_ms >= opened.event_ms + holding_ms
        if eligible and (obs.closed_ms >= opened.event_ms + holding_ms
                         or exit_decision(obs)):
            status, kind = 'CLOSED_VERIFIED', 'closed'
        elif due:
            status, kind = 'EXIT_PENDING', 'quote'
        else:
            status, kind = ('OPEN_MONITORED' if eligible else 'OPEN_DATA_INTERRUPTED'), 'quote'
    elif eligible and (route(obs) if route else obs.scanner_offered) and decide(obs):
        position_id = sha256(f'{strategy_sha256}:{symbol}:{obs.identity}'.encode()).hexdigest()
        status, kind = 'OPEN_MONITORED', 'opened'
    else:
        return record('NO_ENTRY' if eligible else 'ENTRY_BLOCKED_FEED_OR_CLOCK',
                      blocked_reason or 'SCANNER_OR_STRATEGY_DECLINED')

    reason = json.dumps(dict(policy=policy, input_sha256=fingerprint, status=status,
                             blocked_reason=blocked_reason, regime_evidence_sha256=obs.regime_evidence_sha256,
                             custody_sha256=obs.custody_sha256, orders=0, trading_authority='NONE'),
                        sort_keys=True)
    journal.append(PositionEvent(position_id, obs.identity, kind, obs.closed_ms, obs.received_ms,
                                 SOURCE, obs.price if eligible else None, reason))
    return status


def synthetic_lab_readback(journal):
    rows = []
    for position_id, events in sorted(journal.ledger.positions.items()):
        if any(event.source != SOURCE for event in events):
            raise ValueError('SYNTHETIC_JOURNAL_SCOPE')
        last = events[-1]
        rows.append(dict(position_id=position_id, status=json.loads(last.reason)['status'],
                         entry_price=events[0].price,
                         exit_price=last.price if last.kind == 'closed' else None))
    return dict(evidence_class=SOURCE, orders=0, trading_authority='NONE', positions=rows)
