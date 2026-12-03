"""Offline snapshots and local interrupted-publication tests."""

from copy import deepcopy
from datetime import date, timedelta
from itertools import permutations
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

import pytest

from aql.observation.contracts import CONTEXT_KEYS, digest
from aql.observation.market_state import FIELDS, SERIES, snapshot, source_url, validate_snapshot
from aql.warehouse.storage import canonical, seal
from tools import btc_market_chunks as chunks
from tools import btc_market_state as market


def point(field, day, ingested, value):
    return dict(field=field, source=source_url(field, day), observation_ms=chunks.day_ms(day),
                publication_ms=None, ingested_ms=ingested, available_at_ms=ingested, value=str(value))


def test_snapshot_and_state_join_exclude_future_and_expose_missing_sources():
    day = date(2023, 1, 1)
    clock = chunks.day_ms(day) + 3 * chunks.DAY_MS
    points = [
        point('us_equity_index', day, clock + 2, 150),
        point('us_equity_index', day + timedelta(days=1), clock + 4, 160),
        point('us_equity_index', day + timedelta(days=2), clock + 100, 100),
    ]
    snapshot_at_decision = snapshot(points, clock + 10)
    assert set(snapshot_at_decision['context']) == CONTEXT_KEYS
    assert set(snapshot_at_decision['fields']) == set(FIELDS)
    assert snapshot_at_decision['fields']['us_equity_index']['value'] == '160'
    assert snapshot_at_decision['fields']['btc_dominance']['state'] == 'UNAVAILABLE'
    assert snapshot_at_decision['fields']['gold']['reason'] == 'NO_ADMITTED_KEYLESS_SOURCE'
    assert snapshot_at_decision['snapshot_sha256'] == digest({
        k: v for k, v in snapshot_at_decision.items() if k != 'snapshot_sha256'})
    trades = [
        dict(entry_signal_close_ms=clock + 10, entry_open_ms=clock + 11,
             exit_open_ms=clock + 20, net_return=0.1),
        dict(entry_signal_close_ms=clock + 32, entry_open_ms=clock + 33,
             exit_open_ms=clock + 35, net_return=-0.1),
    ]
    body = dict(status='RESEARCH_ONLY', orders=0, trading_authority='NONE', trades=trades,
                trade_count=2, end_exclusive_ms=clock + 100, holdout_start_ms=market.HOLDOUT_START_MS)
    backtest = dict(body, report_sha256=seal(canonical(body)))
    report = market.performance(backtest, points, minimum_trades=3)
    state = report['by_state']['us_equity_index=UP|dollar_index=UNKNOWN']
    assert state == dict(trade_count=2, net_return='-0.01', max_drawdown='0.1', minimum_sample_met=False)
    assert report['entry_snapshots'][0]['snapshot'] == snapshot_at_decision
    assert report == market.performance(backtest, list(reversed(points)), minimum_trades=3)
    shifted = dict(body, end_exclusive_ms=market.HOLDOUT_START_MS + 1)
    with pytest.raises(ValueError, match='MARKET_TRADE_HOLDOUT'):
        market.performance(dict(shifted, report_sha256=seal(canonical(shifted))), points)


def test_snapshot_refuses_invalid_clock_conflict_and_unadmitted_provenance():
    day = date(2023, 1, 1)
    clock = chunks.day_ms(day)
    valid = point('dollar_index', day, clock + 10, 100)
    invalid = dict(valid, available_at_ms=clock + 8)
    with pytest.raises(ValueError, match='MARKET_POINT_CLOCK'):
        snapshot([invalid], clock + 20)
    with pytest.raises(ValueError, match='MARKET_POINT_CONFLICT'):
        snapshot([valid, dict(valid, value='110')], clock + 20)
    for invalid in (
        dict(valid, source='unknown provenance'),
        dict(valid, field='btc_dominance'),
        dict(valid, source=source_url('us_equity_index', day)),
        dict(valid, source=source_url('dollar_index', day + timedelta(days=1))),
    ):
        with pytest.raises(ValueError, match='MARKET_POINT_SOURCE_NOT_ADMITTED'):
            snapshot([invalid], clock + 20)


def test_older_conflicts_are_rejected_regardless_of_capture_order():
    day = date(2023, 1, 1)
    clock = chunks.day_ms(day)
    first = point('dollar_index', day, clock + 10, 100)
    latest = dict(first, ingested_ms=clock + 20, available_at_ms=clock + 20, value='120')
    for ordering in permutations((first, dict(first, value='110'), latest)):
        with pytest.raises(ValueError, match='MARKET_POINT_CONFLICT'):
            snapshot(ordering, clock + 30)
    identical = dict(first)
    for ordering in permutations((first, identical, latest)):
        assert snapshot(ordering, clock + 30) == snapshot([latest], clock + 30)


def test_snapshot_consumer_checks_admission_clock_and_context_even_if_resealed():
    day = date(2023, 1, 1)
    clock = chunks.day_ms(day)
    document = snapshot([point('dollar_index', day, clock + 10, 100)], clock + 20)
    assert validate_snapshot(document) == document
    assert validate_snapshot(snapshot([], clock + 20))['as_of_ms'] == clock + 20

    for key, change, error in (
        ('fields', ('dollar_index', 'source', 'not the admitted provider'), 'MARKET_POINT_SOURCE_NOT_ADMITTED'),
        ('fields', ('dollar_index', 'available_at_ms', clock + 30), 'MARKET_SNAPSHOT_FUTURE'),
        ('context', ('btc_dominance', 'missing_reason', 'other'), 'MARKET_SNAPSHOT_CONTEXT'),
    ):
        modified = deepcopy(document)
        field, attribute, value = change
        modified[key][field][attribute] = value
        del modified['snapshot_sha256']
        modified['snapshot_sha256'] = digest(modified)
        with pytest.raises(ValueError, match=error):
            validate_snapshot(modified)


def fixture_bytes(source):
    url = urlparse(source)
    assert url.scheme == 'https' and url.hostname == 'fred.stlouisfed.org'
    query = {key: item[0] for key, item in parse_qs(url.query).items()}
    assert query['cosd'] == query['coed']
    return f"observation_date,{query['id']}\n{query['cosd']},100\n".encode()


def test_capture_resume_integrity(tmp_path):
    start, end = date(2023, 1, 3), date(2023, 1, 5)
    now = chunks.day_ms(end) + 100
    calls = []

    def fetch(source):
        calls.append(source)
        return fixture_bytes(source)

    args = dict(now_ms=lambda: now, fetch=fetch)
    result = chunks.capture_days(tmp_path, start, end, **args)
    assert (result['saved'], result['reused'], len(calls)) == (6, 0, 6)
    assert all(p['publication_ms'] is None and p['available_at_ms'] == now
               for p in chunks.read_points(tmp_path))

    calls.clear()
    result = chunks.capture_days(tmp_path, start, end, **args)
    assert (result['saved'], result['reused'], calls) == (0, 6, [])
    chunk = next(tmp_path.glob('dollar_index/*.json'))
    data = json.loads(chunk.read_text(encoding='utf-8'))
    data['csv_text'] = data['csv_text'].replace('100', '101')
    chunk.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='MARKET_CAPTURE_CHECKSUM'):
        chunks.capture_days(tmp_path, start, end, **args)
    assert not calls


@pytest.mark.parametrize('phase', ('before-link', 'after-link'))
def test_process_exit_during_publish_cleans_only_stale_scratch(tmp_path, phase):
    start = date(2023, 1, 3)
    end = start + timedelta(days=1)
    now = chunks.day_ms(end) + 100
    first, interrupted = list(SERIES)[:2]
    date_name = start.isoformat() + '.json'
    first_path = tmp_path / first / date_name
    first_capture = chunks.make_capture(first, start, fixture_bytes(source_url(first, start)), now)
    chunks.publish_json(first_path, first_capture, create_only=True)
    original = first_path.read_bytes()

    # Exit while holding the capture lock, after scratch has been fsynced.
    # The next process acquires the lock before recovering the directory.
    repo = Path(__file__).resolve().parents[1]
    child = r"""
from datetime import date
from pathlib import Path
import sys
from tools import btc_market_chunks as chunks

original_link = chunks.os.link

def stop_during_publish(*args):
    if sys.argv[4] == 'after-link':
        original_link(*args)
    chunks.os._exit(73)

chunks.os.link = stop_during_publish
start = date.fromisoformat(sys.argv[2])
end = date.fromisoformat(sys.argv[3])
raw = f'observation_date,DFEDTARU\n{start},100\n'.encode()
chunks.capture_days(Path(sys.argv[1]), start, end, fetch=lambda _: raw,
                    now_ms=lambda: chunks.day_ms(end) + 100)
"""
    destination = tmp_path / interrupted / date_name
    run = subprocess.run(
        [sys.executable, '-B', '-c', child, str(tmp_path), start.isoformat(), end.isoformat(), phase],
        cwd=repo, env=dict(os.environ, PYTHONPATH=str(repo / 'src')),
        timeout=15, capture_output=True, check=False,
    )
    assert run.returncode == 73, run.stderr
    completed = phase == 'after-link'
    assert destination.exists() == completed
    completed_copy = destination.read_bytes() if completed else None
    assert len(list(destination.parent.glob('.atlas-market-capture-*'))) == 1

    legacy = destination.parent / '.atlas-market-abcd1234'
    legacy.write_bytes(b'abandoned legacy scratch')
    unrelated = destination.parent / '.atlas-market-report-keep1234'
    unrelated.write_bytes(b'leave unrelated files alone')
    calls = []

    def fetch(source):
        calls.append(source)
        return fixture_bytes(source)

    result = chunks.capture_days(tmp_path, start, end, fetch=fetch, now_ms=lambda: now)
    assert (result['saved'], result['reused']) == (2 - completed, 1 + completed)
    assert calls == [source_url(field, start) for field in list(SERIES)[1 + completed:]]
    assert result['stale_scratch_removed'] == 2
    assert result['directory_durability'] == ('DEGRADED' if os.name == 'nt' else 'FSYNC')
    assert not list(destination.parent.glob('.atlas-market-capture-*')) and not legacy.exists()
    assert unrelated.read_bytes() == b'leave unrelated files alone'
    assert first_path.read_bytes() == original
    if completed:
        assert destination.read_bytes() == completed_copy
    assert destination.exists() and len(list(chunks.read_points(tmp_path))) == 3


def test_capture_refuses_holdout_before_fetching(tmp_path):
    epoch = date(1970, 1, 1)
    cutoff = epoch + timedelta(days=market.HOLDOUT_START_MS // chunks.DAY_MS)
    with pytest.raises(ValueError, match='MARKET_CAPTURE_WINDOW'):
        chunks.capture_days(tmp_path, cutoff, cutoff + timedelta(days=1),
                            fetch=lambda _: pytest.fail('unexpected fetch'), now_ms=lambda: 0)


@pytest.mark.parametrize('value', (
    'D:/ATLAS/reports/btc.json', 'E:report.json', '//server/share/report.json',
    'E:/ATLAS/reports/../DataWarehouse/report.json', 'E:/ATLAS/DataWarehouse./report.json',
    'E:/ATLAS/reports/btc.json:alias', 'E:/ATLAS/reports/NUL.txt',
))
def test_owner_paths_refuse_ambiguous_or_other_drive_paths(value):
    with pytest.raises(ValueError):
        chunks._windows_path(value)


def test_owner_paths_refuse_warehouse_regardless_of_case_and_pin_capture_store():
    with pytest.raises(ValueError, match='MARKET_WAREHOUSE_PATH_REFUSED'):
        chunks._windows_path('E:/atlas/datawarehouse/catalog/state.json')
    with pytest.raises(ValueError, match='MARKET_MACROSTORE_PATH_REQUIRED'):
        chunks._windows_path('E:/ATLAS/Elsewhere', store=True)
    assert chunks._windows_path('E:/ATLAS/MacroStore', store=True) == chunks.MACRO_STORE
    assert chunks._windows_path('E:/ATLAS/reports/state.json') == PureWindowsPath('E:/ATLAS/reports/state.json')
