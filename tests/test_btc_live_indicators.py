import pytest

from aql.observation.btc_live_indicators import STEP, indicators


def candle(index, price):
    return dict(open_ms=index * STEP, high=str(price + 1), low=str(price - 1),
                close=str(price), source_confirmed_close=True)


@pytest.mark.parametrize(('direction', 'regime', 'rsi'), [
    (1, 'UPTREND', '100'), (-1, 'DOWNTREND', '0'), (0, 'SIDEWAYS', '50'),
])
def test_pinned_replay_and_regime(direction, regime, rsi):
    candles = [candle(i, 100 + i * direction) for i in range(54)]
    first = list(indicators(candles))
    assert first == list(indicators(candles))
    assert first[-2]['regime'] == 'UNKNOWN'
    assert first[-1]['regime'] == regime
    assert first[-1]['rsi14'] == rsi
    assert first[-1]['atr14'] == '2'
    assert len(first[-1]['indicator_policy_sha256']) == 64
    reset = list(indicators([*candles, candle(55, 95)]))[-1]
    assert reset['regime'] == 'UNKNOWN'
    assert all(reset[key] is None for key in ('ema20', 'ema50', 'rsi14', 'atr14'))


def test_pending_candle_is_not_used():
    with pytest.raises(ValueError, match='LIVE_FINAL_CANDLE_REQUIRED'):
        list(indicators([{**candle(0, 10), 'source_confirmed_close': False}]))
