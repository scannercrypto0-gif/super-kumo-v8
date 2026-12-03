"""Synthetic and offline coverage for market snapshots and capture resumption."""

from datetime import date
import io
import json
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse

import pytest

from aql.observation.contracts import CONTEXT_KEYS, digest
from aql.observation.market_state import FIELDS, snapshot
from aql.warehouse.storage import canonical, seal
from tools import btc_market_state as market


def point(field, observed, ingested, value):
    return dict(field=field, source='synthetic', observation_ms=observed, publication_ms=None,
                ingested_ms=ingested, available_at_ms=ingested, value=str(value))


def test_snapshot_and_state_join_exclude_future_and_expose_missing_sources():
    points = [
        point('us_equity_index', 1, 2, 150), point('us_equity_index', 3, 4, 160),
        point('us_equity_index', 5, 100, 100), point('btc_dominance', 1, 50, 60),
    ]
    snapshot_at_decision = snapshot(points, 10, supported=market.SERIES)
    assert set(snapshot_at_decision['context']) == CONTEXT_KEYS
    assert set(snapshot_at_decision['fields']) == set(FIELDS)
    assert snapshot_at_decision['fields']['us_equity_index']['value'] == '160'
    assert snapshot_at_decision['fields']['btc_dominance']['state'] == 'UNAVAILABLE'
    assert snapshot_at_decision['fields']['gold']['reason'] == 'NO_ADMITTED_KEYLESS_SOURCE'
    assert snapshot_at_decision['snapshot_sha256'] == digest({
        k: v for k, v in snapshot_at_decision.items() if k != 'snapshot_sha256'})
    trades = [
        dict(entry_signal_close_ms=10, entry_open_ms=11, exit_open_ms=20, net_return=0.1),
        dict(entry_signal_close_ms=32, entry_open_ms=33, exit_open_ms=35, net_return=-0.1),
    ]
    body = dict(status='RESEARCH_ONLY', orders=0, trading_authority='NONE', trades=trades,
                trade_count=2, end_exclusive_ms=100, holdout_start_ms=market.HOLDOUT_START_MS)
    backtest = dict(body, report_sha256=seal(canonical(body)))
    report = market.performance(backtest, points, minimum_trades=3)
    state = report['by_state']['us_equity_index=UP|dollar_index=UNKNOWN']
    assert state == dict(trade_count=2, net_return='-0.01', max_drawdown='0.1', minimum_sample_met=False)
    assert report['entry_snapshots'][0]['snapshot'] == snapshot_at_decision
    assert report == market.performance(backtest, list(reversed(points)), minimum_trades=3)
    shifted = dict(body, end_exclusive_ms=market.HOLDOUT_START_MS + 1)
    with pytest.raises(ValueError, match='MARKET_TRADE_HOLDOUT'):
        market.performance(dict(shifted, report_sha256=seal(canonical(shifted))), points)


def test_snapshot_refuses_invalid_ingest_clock_and_conflicting_values():
    invalid = dict(point('dollar_index', 1, 10, 100), available_at_ms=8)
    with pytest.raises(ValueError, match='MARKET_POINT_CLOCK'):
        snapshot([invalid], 11)
    with pytest.raises(ValueError, match='MARKET_POINT_CONFLICT'):
        snapshot([point('dollar_index', 1, 2, 100), point('dollar_index', 1, 2, 110)], 10)


class FixtureResponse(io.BytesIO):
    status = 200

    def __init__(self, url, payload):
        super().__init__(payload)
        self.url = url
        self.headers = {'Content-Length': str(len(payload))}

    def geturl(self):
        return self.url


class FixtureOpener:
    def __init__(self, *, fail_once=False):
        self.calls = []
        self.fail_once = fail_once

    def open(self, request, *, timeout):
        self.calls.append(request.full_url)
        if self.fail_once:
            self.fail_once = False
            raise URLError('synthetic failure')
        url = urlparse(request.full_url)
        assert url.scheme == 'https' and url.hostname == 'fred.stlouisfed.org'
        assert not request.has_header('Authorization') and timeout == 15
        query = {key: item[0] for key, item in parse_qs(url.query).items()}
        assert query['cosd'] == query['coed']
        return FixtureResponse(request.full_url,
                               f"observation_date,{query['id']}\n{query['cosd']},100\n".encode())


def test_capture_resume_integrity_and_retry(tmp_path):
    start, end = date(2023, 1, 3), date(2023, 1, 5)
    now = market._day_ms(end) + 100
    times = []
    fixture = FixtureOpener(fail_once=True)
    args = dict(now_ms=lambda: now, monotonic=lambda: sum(times), sleep=times.append)
    result = market.capture(tmp_path, start, end, opener=fixture, **args)
    assert (result['saved'], result['reused']) == (6, 0)
    assert len(fixture.calls) == 7
    assert 1 in times
    assert [t for t in times if t > 0][0] == 1
    assert all(p['publication_ms'] is None and p['available_at_ms'] == now
               for p in market.read_points(tmp_path))

    fixture = FixtureOpener()
    result = market.capture(tmp_path, start, end, opener=fixture, **args)
    assert (result['saved'], result['reused'], fixture.calls) == (0, 6, [])
    chunk = next(tmp_path.glob('dollar_index/*.json'))
    data = json.loads(chunk.read_text(encoding='utf-8'))
    data['csv_text'] = data['csv_text'].replace('100', '101')
    chunk.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='MARKET_CAPTURE_CHECKSUM'):
        market.capture(tmp_path, start, end, opener=fixture, **args)
    assert not fixture.calls


def test_capture_refuses_holdout_before_opening_network(tmp_path):
    epoch = date(1970, 1, 1)
    cutoff = epoch.fromordinal(epoch.toordinal() + market.HOLDOUT_START_MS // market.DAY_MS)
    fixture = FixtureOpener()
    with pytest.raises(ValueError, match='MARKET_CAPTURE_WINDOW'):
        market.capture(tmp_path, cutoff, cutoff.fromordinal(cutoff.toordinal() + 1), opener=fixture)
    assert not fixture.calls
