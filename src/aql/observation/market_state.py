"""Versioned retrospective, non-authorizing market context snapshots."""

from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from .contracts import CONTEXT_KEYS, ContextValue, digest

SCHEMA = 'aql.market-state.snapshot.v1'
FIELDS = (
    'gold', 'dollar_index', 'btc_dominance', 'btc_realized_price',
    'us_policy_rate', 'gold_silver_ratio', 'us_equity_index', 'news_flag',
)
UNAVAILABLE = 'NO_ADMITTED_KEYLESS_SOURCE'
DAY_MS = 86400000
EPOCH = date(1970, 1, 1)
FRED_ENDPOINT = 'https://fred.stlouisfed.org/graph/fredgraph.csv'
SERIES = {'dollar_index': 'DTWEXBGS', 'us_policy_rate': 'DFEDTARU', 'us_equity_index': 'SP500'}
POINT_KEYS = {'field', 'source', 'observation_ms', 'publication_ms',
              'ingested_ms', 'available_at_ms', 'value'}


def source_url(field, day):
    series = SERIES[field]
    return FRED_ENDPOINT + '?' + urlencode(
        dict(id=series, cosd=day.isoformat(), coed=day.isoformat()))


def validate_point(point):
    if (not isinstance(point, dict) or set(point) != POINT_KEYS
            or not isinstance(point['field'], str) or point['field'] not in FIELDS
            or not isinstance(point['source'], str)
            or not point['source'] or not isinstance(point['value'], str)):
        raise ValueError('MARKET_POINT_SHAPE')
    observed, published, ingested, available = (
        point[key] for key in ('observation_ms', 'publication_ms', 'ingested_ms', 'available_at_ms')
    )
    if (not all(type(t) is int for t in (observed, ingested, available))
            or not 0 <= observed <= ingested <= available or observed % DAY_MS or published is not None):
        raise ValueError('MARKET_POINT_CLOCK')
    try:
        day = EPOCH + timedelta(days=observed // DAY_MS)
    except OverflowError as exc:
        raise ValueError('MARKET_POINT_CLOCK') from exc
    field = point['field']
    if field not in SERIES or point['source'] != source_url(field, day):
        raise ValueError('MARKET_POINT_SOURCE_NOT_ADMITTED')
    try:
        value = Decimal(point['value'])
    except InvalidOperation as exc:
        raise ValueError('MARKET_POINT_VALUE') from exc
    if not value.is_finite():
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


def snapshot(points, decision_ms):
    """Use only records available at the decision, preserving missing slots.

    The caller supplies its already-audited outer admission cutoff.
    """
    if type(decision_ms) is not int or decision_ms < 0:
        raise ValueError('MARKET_DECISION_CLOCK')
    identities = {}
    for point in points:
        validate_point(point)
        identity = (point['field'], point['observation_ms'], point['available_at_ms'])
        if identities.setdefault(identity, point) != point:
            raise ValueError('MARKET_POINT_CONFLICT')

    candidates = {field: {} for field in FIELDS}
    for (field, observed, available), point in identities.items():
        if available > decision_ms:
            continue
        captured = candidates[field].get(observed)
        if captured is None or available > captured['available_at_ms']:
            candidates[field][observed] = point

    fields, previous = {}, {}
    for field, history in candidates.items():
        observations = sorted(history, reverse=True)
        if not observations:
            fields[field] = _missing('NO_POINT_AVAILABLE_AT_DECISION' if field in SERIES else UNAVAILABLE)
            continue
        chosen = history[observations[0]]
        fields[field] = dict(state='AVAILABLE', reason=None, **{
            key: value for key, value in chosen.items() if key != 'field'
        })
        if len(observations) > 1:
            previous[field] = history[observations[1]]

    body = dict(schema=SCHEMA, as_of_ms=decision_ms, fields=fields, state=_state(fields, previous),
                context=_context(fields, decision_ms))
    return dict(body, snapshot_sha256=digest(body))


def _context(fields, decision_ms):
    context = {key: ContextValue(None, None, None, None, 'NOT_CAPTURED_BY_MARKET_CONTRACT')
               for key in CONTEXT_KEYS}
    dominance = fields['btc_dominance']
    context['btc_dominance'] = ContextValue(
        dominance['value'], dominance['source'], dominance['observation_ms'],
        dominance['available_at_ms'], dominance['reason'],
    )
    for item in context.values():
        item.validate(decision_ms)
    return {key: asdict(value) for key, value in context.items()}


def validate_snapshot(doc):
    """Validate the sealed v1 snapshot and admitted point/context binding."""
    if (not isinstance(doc, dict)
            or set(doc) != {'schema', 'as_of_ms', 'fields', 'state', 'context', 'snapshot_sha256'}
            or doc['schema'] != SCHEMA):
        raise ValueError('MARKET_SNAPSHOT_SHAPE')
    decision_ms, fields = doc['as_of_ms'], doc['fields']
    if type(decision_ms) is not int or decision_ms < 0:
        raise ValueError('MARKET_DECISION_CLOCK')
    if not isinstance(fields, dict) or set(fields) != set(FIELDS):
        raise ValueError('MARKET_SNAPSHOT_FIELDS')
    for field, item in fields.items():
        if not isinstance(item, dict) or set(item) != (POINT_KEYS - {'field'}) | {'state', 'reason'}:
            raise ValueError('MARKET_SNAPSHOT_FIELDS')
        if item['state'] == 'UNAVAILABLE':
            reason = 'NO_POINT_AVAILABLE_AT_DECISION' if field in SERIES else UNAVAILABLE
            if item != _missing(reason):
                raise ValueError('MARKET_SNAPSHOT_MISSING_FIELD')
        elif item['state'] == 'AVAILABLE' and item['reason'] is None:
            validate_point(dict(field=field, **{key: value for key, value in item.items()
                                                if key not in ('state', 'reason')}))
            if item['available_at_ms'] > decision_ms:
                raise ValueError('MARKET_SNAPSHOT_FUTURE')
        else:
            raise ValueError('MARKET_SNAPSHOT_FIELDS')
    # The snapshot omits the prior observations. Bind label shape and
    # availability here; only the producer can calculate relative direction.
    state = doc['state']
    labels = state.split('|') if isinstance(state, str) else []
    if len(labels) != 2:
        raise ValueError('MARKET_SNAPSHOT_STATE')
    for field, label in zip(('us_equity_index', 'dollar_index'), labels):
        allowed = ('UNKNOWN', 'UP', 'DOWN', 'FLAT') if fields[field]['state'] == 'AVAILABLE' else ('UNKNOWN',)
        if label not in {f'{field}={trend}' for trend in allowed}:
            raise ValueError('MARKET_SNAPSHOT_STATE')
    if doc['context'] != _context(fields, decision_ms):
        raise ValueError('MARKET_SNAPSHOT_CONTEXT')
    if doc['snapshot_sha256'] != digest({key: value for key, value in doc.items()
                                         if key != 'snapshot_sha256'}):
        raise ValueError('MARKET_SNAPSHOT_DIGEST')
    return doc
