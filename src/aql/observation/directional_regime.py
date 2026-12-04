"""Causal directional regime proposal. No production activation or I/O."""

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json


@dataclass(frozen=True)
class Definition:
    period: int = 60
    threshold_bps: int = 50
    interval_ms: int = 60_000

    def __post_init__(self):
        if (type(self.period) is not int or not 1 <= self.period <= 1440
                or type(self.threshold_bps) is not int or not 1 <= self.threshold_bps < 10_000
                or self.interval_ms != 60_000):
            raise ValueError('REGIME_DEFINITION_SCOPE')

    @property
    def pin(self):
        return sha256(json.dumps(dict(asdict(self), schema='aql.directional-regime.v1',
                                      status='PROPOSED'), sort_keys=True).encode()).hexdigest()


def classify(definition, points, *, close_ms, decision_ms):
    """Points are (close timestamp, availability timestamp, decimal price)."""
    expected = close_ms % definition.interval_ms == definition.interval_ms - 1
    if not expected or not 0 <= close_ms <= decision_ms:
        raise ValueError('REGIME_DECISION_SCOPE')
    start = close_ms - definition.period * definition.interval_ms
    seen = {}
    for closed, available, price in points:
        if not start <= closed <= close_ms or available > decision_ms:
            continue
        if closed in seen or available < closed or (close_ms - closed) % definition.interval_ms:
            return 'UNKNOWN'
        try:
            value = Decimal(price)
        except (InvalidOperation, TypeError):
            return 'UNKNOWN'
        if not value.is_finite() or value <= 0:
            return 'UNKNOWN'
        seen[closed] = value
    if len(seen) != definition.period + 1:
        return 'UNKNOWN'
    base, final = seen[start], seen[close_ms]
    change = (final - base) * 10_000
    if change >= base * definition.threshold_bps:
        return 'R1'
    if change <= -base * definition.threshold_bps:
        return 'R2'
    return 'R3'


def snapshot(definition, prices_by_symbol, *, symbol, close_ms, decision_ms, expected_pin):
    if definition.pin != expected_pin:
        raise ValueError('REGIME_DEFINITION_PIN_MISMATCH')
    regimes = {name: classify(definition, prices_by_symbol.get(name, ()),
                              close_ms=close_ms, decision_ms=decision_ms)
               for name in {'BTCUSDT', symbol}}
    return dict(schema='aql.directional-regime.v1', status='PROPOSED', definition_sha256=definition.pin,
                decision_ms=decision_ms, symbol=symbol, market_regime=regimes['BTCUSDT'],
                coin_regime=regimes[symbol])
