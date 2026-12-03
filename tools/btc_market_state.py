"""Capture keyless public observations and evaluate local research trade states."""

import argparse
import csv
from datetime import date, timedelta
from decimal import Decimal
import hashlib
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    _ROOT = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(_ROOT / 'src'), str(_ROOT)]

from aql.observation.contracts import canonical, digest
from aql.observation.market_state import FIELDS, UNAVAILABLE, snapshot, validate_point
from aql.warehouse.storage import canonical as backtest_canonical, safe, seal
from tools.atlas_holdout import HOLDOUT_START_MS

ENDPOINT = 'https://fred.stlouisfed.org/graph/fredgraph.csv'
SERIES = {'dollar_index': 'DTWEXBGS', 'us_policy_rate': 'DFEDTARU', 'us_equity_index': 'SP500'}
MAX_RESPONSE_BYTES = 65536
DAY_MS = 86400000
CHUNK_SCHEMA = 'aql.market-state.capture.v1'
REPORT_SCHEMA = 'aql.market-state.performance.v1'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('MARKET_REDIRECT_REFUSED')


def _day_ms(day):
    epoch = date(1970, 1, 1)
    return (day - epoch).days * DAY_MS


def _url(series, day):
    return ENDPOINT + '?' + urlencode(dict(id=series, cosd=day.isoformat(), coed=day.isoformat()))


def _write(path, body, *, create_only=False):
    path = safe(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix='.atlas-market-', delete=False) as handle:
        scratch = Path(handle.name)
        handle.write((canonical(body) + '\n').encode('utf-8'))
        handle.flush()
        os.fsync(handle.fileno())
    try:
        if create_only:
            os.link(scratch, path)
        else:
            os.replace(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)


def _parse_points(field, series, day, source, raw, ingested_ms):
    text = raw.decode('utf-8', errors='strict')
    rows = list(csv.reader(io.StringIO(text, newline=''), strict=True))
    if (not rows or rows[0] not in (['observation_date', series], ['DATE', series]) or len(rows) > 2
            or (len(rows) == 2 and (len(rows[1]) != 2 or rows[1][0] != day.isoformat()))):
        raise ValueError('MARKET_CSV_SHAPE')
    if len(rows) == 1 or rows[1][1] in ('', '.'):
        return []
    point = dict(field=field, source=source, observation_ms=_day_ms(day),
                 publication_ms=None, ingested_ms=ingested_ms,
                 available_at_ms=ingested_ms, value=rows[1][1])
    validate_point(point)
    return [point]


def _make_capture(field, day, raw, ingested_ms):
    series = SERIES[field]
    source = _url(series, day)
    points = _parse_points(field, series, day, source, raw, ingested_ms)
    body = dict(schema=CHUNK_SCHEMA, field=field, day=day.isoformat(), source=source,
                ingested_ms=ingested_ms, csv_sha256=hashlib.sha256(raw).hexdigest(),
                csv_text=raw.decode('utf-8'), points=points)
    return dict(body, capture_sha256=digest(body))


def _read_capture(path, field, day):
    doc = json.loads(safe(path).read_text(encoding='utf-8'))
    expected = _make_capture(field, day, doc['csv_text'].encode('utf-8'), doc['ingested_ms'])
    if doc != expected:
        raise ValueError('MARKET_CAPTURE_CHECKSUM')
    return expected


def _download(opener, source, *, monotonic, sleep, next_request):
    for attempt in range(4):
        sleep(max(0, next_request[0] - monotonic()))
        next_request[0] = monotonic() + 1.0
        try:
            with opener.open(Request(source, headers={'User-Agent': 'Atlas-Macro-Research/1'}),
                             timeout=15) as response:
                if response.status != 200 or response.geturl() != source:
                    raise ValueError('MARKET_HTTP_OR_SOURCE')
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                declared = response.headers.get('Content-Length')
                if not raw or len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError('MARKET_RESPONSE_SIZE')
                if declared is not None and len(raw) != int(declared):
                    raise IncompleteRead(raw)
                return raw
        except (URLError, TimeoutError, IncompleteRead) as exc:
            if attempt == 3 or isinstance(exc, HTTPError) and exc.code not in (
                    429, 500, 502, 503, 504):
                raise
            sleep(2 ** attempt)


def capture(store, start, end, *, opener=None, now_ms=None, monotonic=time.monotonic,
            sleep=time.sleep):
    """Resume verified daily chunks. End is exclusive."""
    if not date(1970, 1, 1) <= start < end or _day_ms(end) > HOLDOUT_START_MS:
        raise ValueError('MARKET_CAPTURE_WINDOW')
    now_ms = now_ms or (lambda: time.time_ns() // 1_000_000)
    if _day_ms(end) > now_ms():
        raise ValueError('MARKET_CAPTURE_INCOMPLETE_DAY')
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    store = safe(store)
    next_request = [0.0]
    saved = reused = 0
    for delta in range((end - start).days):
        day = start + timedelta(days=delta)
        for field, series in SERIES.items():
            path = safe(store / field / (day.isoformat() + '.json'))
            if path.exists():
                _read_capture(path, field, day)
                reused += 1
                continue
            raw = _download(opener, _url(series, day), monotonic=monotonic, sleep=sleep,
                            next_request=next_request)
            try:
                _write(path, _make_capture(field, day, raw, now_ms()), create_only=True)
            except FileExistsError:
                _read_capture(path, field, day)
                reused += 1
            else:
                saved += 1
    return dict(saved=saved, reused=reused, orders=0, trading_authority='NONE')


def read_points(store):
    for field in sorted(SERIES):
        for path in sorted(safe(store / field).glob('*.json')):
            day = date.fromisoformat(path.stem)
            if not 0 <= _day_ms(day) < HOLDOUT_START_MS:
                raise ValueError('MARKET_CAPTURE_WINDOW')
            yield from _read_capture(path, field, day)['points']


def performance(backtest, points, *, minimum_trades=20):
    if (type(minimum_trades) is not int or minimum_trades < 1
            or not isinstance(backtest, dict) or backtest.get('orders') != 0
            or backtest.get('trading_authority') != 'NONE' or backtest.get('status') != 'RESEARCH_ONLY'):
        raise ValueError('MARKET_RESEARCH_REPORT_REQUIRED')
    body = {key: value for key, value in backtest.items() if key != 'report_sha256'}
    if backtest.get('report_sha256') != seal(backtest_canonical(body)):
        raise ValueError('MARKET_BACKTEST_CHECKSUM')
    if (backtest.get('holdout_start_ms') != HOLDOUT_START_MS
            or type(backtest.get('end_exclusive_ms')) is not int
            or not 0 < backtest['end_exclusive_ms'] <= HOLDOUT_START_MS):
        raise ValueError('MARKET_TRADE_HOLDOUT')
    if backtest.get('trade_count') != len(backtest['trades']):
        raise ValueError('MARKET_TRADE_CENSUS')
    points = list(points)
    groups, snapshots, previous_exit = {}, [], -1
    unavailable = {}
    for trade in backtest['trades']:
        decision, entry, exit_ = (trade[key] for key in (
            'entry_signal_close_ms', 'entry_open_ms', 'exit_open_ms'))
        if (not all(type(value) is int for value in (decision, entry, exit_))
                or not 0 <= decision < entry < exit_ < backtest['end_exclusive_ms']
                or entry <= previous_exit):
            raise ValueError('MARKET_TRADE_WINDOW_OR_ORDER')
        previous_exit = exit_
        current = snapshot(points, decision, supported=SERIES)
        snapshots.append(dict(entry_open_ms=entry, snapshot=current))
        for field, item in current['fields'].items():
            if item['state'] == 'UNAVAILABLE':
                unavailable.setdefault(field, set()).add(item['reason'])
        net = Decimal(str(trade['net_return']))
        if not net.is_finite() or net <= -1:
            raise ValueError('MARKET_TRADE_RETURN')
        group = groups.setdefault(current['state'], [0, Decimal(1), Decimal(1), Decimal(0)])
        count, equity, peak, drawdown = group
        equity *= 1 + net
        peak = max(peak, equity)
        group[:] = [count + 1, equity, peak, max(drawdown, 1 - equity / peak)]
    breakdown = {state: dict(trade_count=count, net_return=str(equity - 1),
                             max_drawdown=str(drawdown), minimum_sample_met=count >= minimum_trades)
                 for state, (count, equity, _, drawdown) in groups.items()}
    report = dict(schema=REPORT_SCHEMA, status='RESEARCH_ONLY', orders=0, trading_authority='NONE',
                  method='compound in-state closed-trade returns; drawdown at state trade closes',
                  minimum_trades=minimum_trades, by_state=breakdown, entry_snapshots=snapshots,
                  source_report_sha256=backtest['report_sha256'],
                  unsupported_fields={field: UNAVAILABLE for field in FIELDS if field not in SERIES},
                  unavailable={field: sorted(reasons) for field, reasons in unavailable.items()})
    return dict(report, report_sha256=digest(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True, type=Path)
    parser.add_argument('--start', type=date.fromisoformat)
    parser.add_argument('--end', type=date.fromisoformat, help='Exclusive day')
    parser.add_argument('--offline', action='store_true', help='Build report from existing chunks only')
    parser.add_argument('--trades', type=Path, help='Local BTC research backtest report')
    parser.add_argument('--out', type=Path, help='Optional local state report path')
    parser.add_argument('--snapshot-out', type=Path, help='Standalone batch of entry snapshots')
    args = parser.parse_args()
    if (args.trades is None) != (args.out is None):
        parser.error('--trades and --out must be supplied together')
    if args.offline:
        if args.out is None or args.start is not None or args.end is not None:
            parser.error('--offline requires a report and no capture dates')
    elif args.start is None or args.end is None:
        parser.error('capture requires --start and --end')
    if args.snapshot_out is not None and args.out is None:
        parser.error('--snapshot-out requires --trades and --out')
    outputs = [safe(path) for path in (args.out, args.snapshot_out) if path is not None]
    if (len(set(outputs)) != len(outputs)
            or any(path.is_relative_to(safe(args.store)) or path == safe(args.trades) for path in outputs)):
        parser.error('report and snapshot outputs must be distinct and outside the captured store')
    result = dict(orders=0, trading_authority='NONE', offline=True) if args.offline else capture(
        args.store, args.start, args.end)
    if args.trades is not None:
        report = performance(json.loads(safe(args.trades).read_text(encoding='utf-8')),
                             read_points(args.store))
        _write(args.out, report)
        if args.snapshot_out is not None:
            _write(args.snapshot_out, [entry['snapshot'] for entry in report['entry_snapshots']])
    print(canonical(result))


if __name__ == '__main__':
    main()
