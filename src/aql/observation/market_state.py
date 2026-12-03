"""Versioned retrospective, non-authorizing market context snapshots."""

from dataclasses import asdict
from decimal import Decimal, InvalidOperation

from .contracts import CONTEXT_KEYS, ContextValue, digest

SCHEMA = 'aql.market-state.snapshot.v1'
FIELDS = (
    'gold', 'dollar_index', 'btc_dominance', 'btc_realized_price',
    'us_policy_rate', 'gold_silver_ratio', 'us_equity_index', 'news_flag',
)
UNAVAILABLE = 'NO_ADMITTED_KEYLESS_SOURCE'
POINT_KEYS = {'field', 'source', 'observation_ms', 'publication_ms',
              'ingested_ms', 'available_at_ms', 'value'}


def validate_point(point):
    if (not isinstance(point, dict) or set(point) != POINT_KEYS
            or point['field'] not in FIELDS or not isinstance(point['source'], str)
            or not point['source'] or not isinstance(point['value'], str)):
        raise ValueError('MARKET_POINT_SHAPE')
    observed, published, ingested, available = (
        point[key] for key in ('observation_ms', 'publication_ms', 'ingested_ms', 'available_at_ms')
    )
    if (not all(type(t) is int for t in (observed, ingested, available))
            or not 0 <= observed <= ingested <= available
            or published is not None and (
                type(published) is not int or not observed <= published <= ingested)
            ):
        raise ValueError('MARKET_POINT_CLOCK')
    try:
        value = Decimal(point['value'])
    except InvalidOperation as exc:
        raise ValueError('MARKET_POINT_VALUE') from exc
    if not value.is_finite() or (point['field'] == 'news_flag' and value not in (0, 1)):
        raise ValueError('MARKET_POINT_VALUE')


def _missing(reason):
    return dict(state='UNAVAILABLE', available_at_ms=None, observation_ms=None,
                publication_ms=None, ingested_ms=None, source=None, value=None,
                reason=reason)


def _state(fields, previous):
    labels = []
    for field in ('us_equity_index', 'dollar_index'):
        current = fields[field]
        if current['state'] == 'UNAVAILABLE' or field not in previous:
            trend = 'UNKNOWN'
        else:
            now = Decimal(current['value'])
            prior = Decimal(previous[field]['value'])
            trend = 'UP' if now > prior else 'DOWN' if now < prior else 'FLAT'
        labels.append(f'{field}={trend}')
    return '|'.join(labels)


def snapshot(points, decision_ms, *, supported=()):
    """Use only records available at the decision, preserving missing slots.

    The caller supplies its already-audited outer admission cutoff.
    """
    if type(decision_ms) is not int or decision_ms < 0:
        raise ValueError('MARKET_DECISION_CLOCK')
    candidates = {field: {} for field in FIELDS}
    for point in points:
        validate_point(point)
        if point['available_at_ms'] > decision_ms:
            continue
        history = candidates[point['field']]
        observed = point['observation_ms']
        captured = history.get(observed)
        if captured is not None and captured['available_at_ms'] == point['available_at_ms']:
            if captured != point:
                raise ValueError('MARKET_POINT_CONFLICT')
        if captured is None or point['available_at_ms'] > captured['available_at_ms']:
            history[observed] = point

    fields, previous = {}, {}
    for field, history in candidates.items():
        observations = sorted(history, reverse=True)
        if not observations:
            fields[field] = _missing('NO_POINT_AVAILABLE_AT_DECISION' if field in supported else UNAVAILABLE)
            continue
        chosen = history[observations[0]]
        fields[field] = dict(state='AVAILABLE', reason=None, **{
            key: value for key, value in chosen.items() if key != 'field'
        })
        if len(observations) > 1:
            previous[field] = history[observations[1]]

    context = {key: ContextValue(None, None, None, None, 'NOT_CAPTURED_BY_MARKET_CONTRACT')
               for key in CONTEXT_KEYS}
    dominance = fields['btc_dominance']
    context['btc_dominance'] = ContextValue(
        dominance['value'], dominance['source'], dominance['observation_ms'],
        dominance['available_at_ms'], dominance['reason'],
    )
    for item in context.values():
        item.validate(decision_ms)
    body = dict(schema=SCHEMA, as_of_ms=decision_ms, fields=fields, state=_state(fields, previous),
                context={key: asdict(value) for key, value in context.items()})
    return dict(body, snapshot_sha256=digest(body))
