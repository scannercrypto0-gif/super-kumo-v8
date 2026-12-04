import pytest

from aql.observation.directional_regime import Definition, snapshot


def test_separate_causal_market_and_coin_regimes():
    definition = Definition(period=1, threshold_bps=50)
    btc = [(59999, 59999, '100'), (119999, 119999, '101'), (179999, 179999, '5')]
    eth = [(59999, 59999, '100'), (119999, 119999, '99')]
    args = dict(symbol='ETHUSDT', close_ms=119999, decision_ms=119999,
                expected_pin=definition.pin)
    result = snapshot(definition, {'BTCUSDT': btc, 'ETHUSDT': eth}, **args)
    assert (result['market_regime'], result['coin_regime']) == ('R1', 'R2')
    assert snapshot(definition, {'ETHUSDT': eth[:1]}, **args)['coin_regime'] == 'UNKNOWN'
    assert snapshot(definition, {'ETHUSDT': eth[:1] + [(119999, 120000, '100')]}, **args)['coin_regime'] == 'UNKNOWN'
    assert snapshot(definition, {'ETHUSDT': eth[:1] + [(119999, 119999, '100')]}, **args)['coin_regime'] == 'R3'
    with pytest.raises(ValueError, match='PIN_MISMATCH'):
        snapshot(Definition(period=2, threshold_bps=50), {}, **args)
