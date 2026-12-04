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


def test_bad_clocks_duplicate_and_missing_intermediate_are_unknown():
    definition = Definition(period=2, threshold_bps=50)
    prices = [(59999, 60000, '100'), (119999, 120000, '101'), (179999, 180000, '102')]

    def result(points):
        return snapshot(definition, {'ETHUSDT': points}, symbol='ETHUSDT',
                        close_ms=179999, decision_ms=180000, expected_pin=definition.pin)

    valid = result(prices)
    assert valid['classified_close_ms'] == 179999 and valid['coin_regime'] == 'R1'
    assert valid['price_evidence_sha256'] == result(prices[::-1])['price_evidence_sha256']
    assert result(prices + [prices[0]])['coin_regime'] == 'UNKNOWN'
    assert result(prices[:1] + prices[2:])['coin_regime'] == 'UNKNOWN'
    assert result([(59999, False, '100')] + prices[1:])['coin_regime'] == 'UNKNOWN'
    assert result([(59999, 59000, '100')] + prices[1:])['coin_regime'] == 'UNKNOWN'

    malformed = result(prices + [(179999, None, '102')])
    assert malformed['coin_regime'] == 'UNKNOWN'
    assert malformed['price_evidence_rejections']['ETHUSDT'] == ['INVALID_CLOCK']
    assert malformed['price_evidence_sha256'] != valid['price_evidence_sha256']
