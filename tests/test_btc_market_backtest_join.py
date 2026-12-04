"""Offline acceptance test across the research runner and market report."""

from datetime import date
from io import BytesIO
from zipfile import ZipFile

from tests.test_warehouse import KEY, warehouse
from tools import btc_market_state as market, btc_research_backtest as backtest
from aql.observation.contracts import digest
from aql.observation.market_state import source_url
from tools.btc_market_chunks import DAY_MS, day_ms


def test_real_backtest_result_joins_only_decision_available_snapshots(tmp_path):
    store = warehouse(tmp_path)
    start = backtest.START
    prices = [20] * 23 + [30] * 25 + [10] * 26 + [40] * 26 + [15] * 26
    key = KEY.replace('2024-01-01', '2023-04-01')
    filename = key.rsplit('/', 1)[-1]
    csv_rows = []
    for i, price in enumerate(prices):
        opened = start + i * 60_000
        csv_rows.append(f'{opened},{price},{price},{price},{price},3,{opened+59_999},4,1,2,3,0\n')
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr(filename[:-4] + '.csv', ''.join(csv_rows))
    raw = stream.getvalue()
    manifest = f'{backtest.seal(raw)}  {filename}\n'.encode()
    with store.writer():
        store.import_archive(raw, manifest, key, observed_ms=start + DAY_MS)
    research = backtest.run(store, end=start + len(prices) * 60_000)
    assert research['trade_count'] > 0

    def capture(day, available, value):
        return dict(field='us_equity_index', source=source_url('us_equity_index', day),
                    observation_ms=day_ms(day), publication_ms=None, ingested_ms=available,
                    available_at_ms=available, value=str(value))

    points = [capture(date(2023, 3, 29), start - DAY_MS, 100),
              capture(date(2023, 3, 30), start - 1, 110)]
    future = capture(date(2023, 3, 31), research['end_exclusive_ms'], 50)
    report = market.performance(research, points)
    assert market.performance(research, [future, *reversed(points)]) == report
    assert report['report_sha256'] == digest({k: v for k, v in report.items() if k != 'report_sha256'})
    assert report['label'] == 'descriptive, in-sample, no promotion'
    assert not report['promotion'] and report['orders'] == 0
    assert sum(row['trade_count'] for row in report['by_state'].values()) == research['trade_count']
    for trade, joined in zip(research['trades'], report['entry_snapshots']):
        state = joined['snapshot']
        assert state['as_of_ms'] == trade['entry_signal_close_ms']
        assert state['fields']['us_equity_index']['available_at_ms'] <= state['as_of_ms']
