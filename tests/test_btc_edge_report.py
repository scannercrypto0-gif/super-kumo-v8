"""Offline synthetic producer-to-EDGE tests."""

import json
import subprocess
import sys

import pytest

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, seal
from tests.test_warehouse import fixture, warehouse
from tools import btc_edge_report as edge
from tools import btc_frozen_plan as frozen
from tools import btc_research_backtest as baseline
from tools.btc_pipeline_proof import DAY, MINUTE, START

KEY = 'data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2023-04-01.zip'


def reseal(artifact, field='report_sha256'):
    body = {key: value for key, value in artifact.items() if key != field}
    return dict(body, **{field: seal(canonical(body))})


@pytest.fixture
def produced(tmp_path):
    store = warehouse(tmp_path / 'warehouse')
    raw, check = fixture(start=START, key=KEY)
    with store.writer():
        store.import_archive(raw, check, KEY, observed_ms=START + DAY)
    return store, baseline.run(store, start=START, end=START + DAY)


def test_baseline_uses_existing_sealed_artifact_and_preserves_inventory(produced, tmp_path, monkeypatch):
    store, artifact = produced

    def refuse(*args, **kwargs):
        pytest.fail('EDGE must never run a strategy or spend a budget')

    monkeypatch.setattr(baseline, 'simulate', refuse)
    monkeypatch.setattr(frozen, 'evaluate', refuse)
    monkeypatch.setattr(frozen, 'simulate', refuse)
    before = edge.scoped_inventory(store)
    artifact_path = tmp_path / 'btc-research-backtest.json'
    artifact_path.write_bytes(canonical(artifact) + b'\n')
    report = edge.write_report(store, edge.load_artifact(artifact_path), tmp_path / 'report')
    assert report['label'] == 'BASELINE_POST_HOC_DESCRIPTIVE'
    assert report['qualification'] == 'NOT_ATTESTED' and report['orders'] == 0
    assert report == edge.run(store, artifact)
    assert edge.scoped_inventory(store) == before == report['warehouse_inventory_sha256']
    assert json.loads((tmp_path / 'report' / 'btc-edge-report.json').read_bytes()) == report
    assert (tmp_path / 'report' / 'btc-edge-report.txt').is_file()
    assert (tmp_path / 'btc-research-backtest.json').read_bytes() == canonical(artifact) + b'\n'
    with pytest.raises(ValueError, match='BTC_EDGE_OUTPUT_INSIDE_WAREHOUSE'):
        edge.write_report(store, artifact, store.root / 'reports')


@pytest.mark.parametrize(('field', 'value'), [
    ('orders', 1), ('orders', False), ('trading_authority', 'OTHER'),
    ('status', 'LIVE'), ('holdout_start_ms', 0), ('source_class', 'SYNTHETIC_TEST'),
])
def test_artifact_scope_is_checked_after_seal(produced, field, value):
    _, artifact = produced
    with pytest.raises(ValueError, match='BTC_EDGE_ARTIFACT_SCOPE'):
        edge.inputs(reseal(dict(artifact, **{field: value})))


def test_modified_and_unsealed_artifact_refused(produced):
    _, artifact = produced
    with pytest.raises(ValueError, match='BTC_EDGE_ARTIFACT_DIGEST'):
        edge.inputs(dict(artifact, net_return=42))
    artifact.pop('report_sha256')
    with pytest.raises(ValueError, match='BTC_EDGE_ARTIFACT_UNSEALED'):
        edge.inputs(artifact)


def test_holdout_precedes_any_warehouse_access(produced, monkeypatch):
    store, artifact = produced

    def no_io(*args):
        pytest.fail('warehouse access must follow the window check')

    monkeypatch.setattr(edge, 'scoped_inventory', no_io)
    monkeypatch.setattr(edge, 'read_slice', no_io)
    with pytest.raises(ValueError, match='HOLDOUT'):
        edge.run(store, reseal(dict(artifact, end_exclusive_ms=HOLDOUT_START_MS + MINUTE)))


def trade(entry, exit, result):
    return dict(entry_open_ms=entry, entry_signal_close_ms=entry-1,
                exit_open_ms=exit, exit_signal_close_ms=exit-1, net_return=result)


@pytest.mark.parametrize('order', ['overlap', 'disordered'])
def test_wrong_trade_order_refused(produced, order):
    _, artifact = produced
    first = trade(START+MINUTE, START+4*MINUTE, .1)
    second = trade(START+2*MINUTE, START+5*MINUTE, .2)
    trades = [first, second] if order == 'overlap' else [second, first]
    with pytest.raises(ValueError, match='BTC_EDGE_TRADE_ORDER'):
        edge.inputs(reseal(dict(artifact, trades=trades, trade_count=2)))


def test_wilson_expectancy_and_drawdown():
    result = edge.metrics([.1, -.2, 0, .1])
    assert result['win_rate'] == .5
    assert result['net_expectancy'] == pytest.approx(0)
    assert result['wilson_95'] == pytest.approx([.1500389892, .8499610108])
    assert result['group_max_drawdown'] == pytest.approx(.2)
    assert not result['minimum_sample_met']
    assert edge.metrics([0] * 20)['minimum_sample_met']


def test_thousands_of_trades_month_boundaries_open_position_and_no_double_count():
    from tools.btc_price_regime import FOUR_HOURS, REGIMES

    boundary = START + 30*DAY
    start = boundary - 3*DAY
    end = boundary + 3*DAY
    trades = [trade(t, t+MINUTE, .01 if index % 2 else -.01)
              for index, t in enumerate(range(start+MINUTE, end-2*MINUTE, 2*MINUTE))]
    assert len(trades) > 4000
    assert any(row['entry_open_ms'] < boundary <= row['exit_open_ms'] for row in trades)
    arm = dict(trades=trades, trade_count=len(trades), fast=8, slow=21,
               strategy_version='btc-ema8-21-v1',
               per_month=[dict(month='2023-04', net_return=.67), dict(month='2023-05', net_return=-.23)],
               open_position=dict(entry_open_ms=end-MINUTE, entry_signal_close_ms=end-MINUTE-1))
    edge.check_arm(arm, start, end)
    labels = {start+FOUR_HOURS: REGIMES[0], boundary: REGIMES[1]}
    rows, portfolio = edge.report_rows({'base': arm}, labels)
    total, = [row for row in rows if row['entry_regime'] == 'ALL_REGIMES']
    assert total['closed_trades'] == len(trades)
    entry_months = [row for row in rows if row['entry_month_utc'] != 'ALL_MONTHS']
    assert sum(row['closed_trades'] for row in entry_months) == len(trades)
    assert all(row['market_context'] == row['traded_coin_regime'] == row['entry_regime']
               and row['context_relationship'] == 'SAME_INSTRUMENT' for row in rows)
    assert any(row['entry_regime'] == 'UNKNOWN' and row['closed_trades'] for row in rows)
    assert portfolio[0]['open_position'] == arm['open_position']
    assert portfolio[0]['per_month'] == arm['per_month']
    assert abs(total['net_expectancy']) < .001


def test_socket_hook_denies_network():
    result = subprocess.run([sys.executable, '-c',
        'import socket,sys; from aql.warehouse.research_inventory import deny_socket; '
        'sys.addaudithook(deny_socket); socket.socket()'], capture_output=True, text=True)
    assert result.returncode and 'RESEARCH_SOCKET_DENIED' in result.stderr


def test_detects_inventory_change_during_report(produced, monkeypatch):
    store, artifact = produced
    original = edge.read_slice

    def read_and_mutate(*args):
        bars = original(*args)
        store.path('catalog/synthetic-change.json').write_bytes(b'{}')
        return bars

    monkeypatch.setattr(edge, 'read_slice', read_and_mutate)
    with pytest.raises(ValueError, match='PIPELINE_WAREHOUSE_CHANGED'):
        edge.run(store, artifact)


def test_trade_crossing_month_is_attributed_once_to_entry_month():
    from tools.btc_price_regime import REGIMES

    may = START + 30 * DAY
    trade_row = trade(may-MINUTE, may+MINUTE, .2)
    arm = dict(trades=[trade_row], fast=8, slow=21,
               strategy_version='btc-ema8-21-v1',
               open_position=None, per_month=[dict(month='2023-04', net_return=.01),
                                             dict(month='2023-05', net_return=-.02)])
    rows, portfolios = edge.report_rows({'base': arm}, {may-240*MINUTE: REGIMES[0], may: REGIMES[1]})
    april = next(row for row in rows if row['entry_month_utc'] == '2023-04'
                 and row['entry_regime'] == REGIMES[0])
    assert april['closed_trades'] == 1 and april['net_expectancy'] == .2
    assert not any(row['closed_trades'] for row in rows if row['entry_month_utc'] == '2023-05')
    assert portfolios[0]['per_month'] == arm['per_month']
