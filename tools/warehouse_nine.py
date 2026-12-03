"""Resume the owner's ETH-first, nine-symbol public archive run."""

import argparse
import json
from pathlib import Path
from shutil import disk_usage
import sys
import sqlite3
import time
from urllib.request import ProxyHandler, build_opener
from xml.etree.ElementTree import ParseError

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.research_warehouse_plan import CAP_BYTES, RESERVE_BYTES
from aql.warehouse.commit import INTENT
from aql.warehouse.engine import HistoricalWarehouse
from aql.warehouse.runner import catalog_index, run
from aql.warehouse.source import HOST, NoRedirect, VisionHTTP, archive_window
from aql.warehouse.storage import canonical, need, safe, seal
from aql.warehouse.symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS
from tools.realtime_market_feed.close_io import write_immutable

ATLAS = Path('E:/ATLAS')
SYMBOLS = ('ETHUSDT', 'BNBUSDT', 'XRPUSDT', 'SOLUSDT', 'TRXUSDT',
           'DOGEUSDT', 'ADAUSDT', 'LINKUSDT', 'XLMUSDT')
AUTHORITY = {
    'bulk_download_ref': 'Owner WhatsApp, 2026-12-02 16:49 and 2026-12-03 14:50 Riyadh: top ten spot coins; ETH trial first, then nine non-BTC histories.',
    'source_rights_ref': 'Owner WhatsApp, 2026-12-02 16:45 Riyadh: public Binance Vision spot archives, subject to verified checksums and gap refusal.',
    'network_permission_ref': 'Owner WhatsApp, 2026-12-03 14:50 Riyadh: public spot 1m archives via https://data.binance.vision only.',
}


class ScopedVision(VisionHTTP):
    # Use the authorized host even for listing. A non-XML response is a STOP.
    listing_host = HOST

    def __init__(self, *, authority, symbol, opener=None):
        need(authority == AUTHORITY, 'NINE_SOURCE_SCOPE_REQUIRED')
        super().__init__(authority=authority, symbol=symbol,
                         opener=opener or build_opener(ProxyHandler({}), NoRedirect()).open)

    def discover(self, *, now_ms):
        try:
            return super().discover(now_ms=now_ms)
        except (ParseError, TypeError) as exc:
            raise ValueError('AUTHORIZED_HOST_DID_NOT_PROVIDE_XML_LISTING') from exc


def requested_symbols(mode, symbols):
    need(set(SYMBOLS) == SPOT_SYMBOLS - {DEFAULT_SYMBOL}, 'NINE_SYMBOL_CENSUS')
    defaults = ('ETHUSDT',) if mode == 'trial' else SYMBOLS[1:] if mode == 'continue' else SYMBOLS
    selected = tuple(symbols or defaults)
    need(len(set(selected)) == len(selected) and set(selected) <= set(defaults), 'NINE_SYMBOL_SCOPE')
    return tuple(symbol for symbol in SYMBOLS if symbol in selected)


def compact_report(store, report):
    quarantined = []
    for path in store.path('quarantine').glob('*.json'):
        body = path.read_bytes()
        need(path.stem == seal(body), 'NINE_QUARANTINE_DIGEST')
        quarantined.append(json.loads(body))
    interrupted = sum(
        row.get('error_type') in {'ConnectionResetError', 'TimeoutError', 'URLError', 'ConnectionAbortedError'}
        or row.get('reason') == 'DOWNLOAD_INTERRUPTED'
        for row in quarantined
    )
    return dict(symbol=store.symbol, first_open_ms=report['stored_first_open_ms'],
                last_open_ms=report['stored_last_open_ms'], one_minute_rows=report['one_minute_rows'],
                gaps=report['internal_gaps'], archive_boundary_missing=report['archive_boundary_missing_ranges'],
                quarantine_records=len(quarantined), transport_interruptions=interrupted,
                integrity_quarantine_records=len(quarantined) - interrupted,
                quarantine_zip_count=report['quarantined_checksum_candidates'],
                duplicate_source_rows=report['overlapping_accepted_source_rows'],
                stored_bytes=report['stored_bytes'], full_history_verified=report.get('full_history_verified'),
                failures=report.get('failures', []))


def execute(atlas, *, mode, symbols=(), archive_limit=1, factory=HistoricalWarehouse,
            source_factory=ScopedVision, free_space=lambda path: disk_usage(path).free,
            now_ms=None):
    need(mode in ('trial', 'continue', 'backfill', 'report'), 'NINE_MODE')
    selected = requested_symbols(mode, symbols)
    root = safe(atlas / 'DataWarehouse')
    reports = safe(atlas / 'reports')
    trial_marker = safe(reports / 'warehouse-nine-eth-trial.json')
    need(root.is_dir(), 'WAREHOUSE_ROOT_REQUIRED')
    need(free_space(atlas) > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
    need(type(archive_limit) is int and 1 <= archive_limit <= 3, 'NINE_TRIAL_ARCHIVE_LIMIT')
    timestamp = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    summary = dict(schema='aql.warehouse.nine.v1', mode=mode, orders=0, trading_authority='NONE',
                   total_estimate='UNKNOWN_WITHOUT_A_COMPLETE_PUBLISHER_LISTING_FOR_ALL_NINE',
                   symbol_reports=[])
    if mode != 'report':
        authority_path = safe(atlas / 'private' / 'warehouse-authority.json')
        authority = json.loads(authority_path.read_bytes())
        need(authority == AUTHORITY, 'NINE_SOURCE_SCOPE_REQUIRED')
        if mode != 'trial':
            need(trial_marker.is_file(), 'ETH_TRIAL_REQUIRED')
            trial = json.loads(trial_marker.read_bytes())
            need(trial.get('symbol') == 'ETHUSDT' and trial.get('status') == 'TRIAL_PASSED'
                 and trial.get('one_minute_rows', 0) > 0, 'ETH_TRIAL_REQUIRED')
    reports.mkdir(exist_ok=True)
    try:
        for symbol in selected:
            free_before = free_space(atlas)
            need(free_before > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
            store = factory(root, symbol=symbol)
            need(store.used() < CAP_BYTES, 'WAREHOUSE_BUDGET_EXCEEDED')
            if mode == 'report':
                report = store.report()
            elif mode == 'trial' and trial_marker.is_file():
                report = store.report()
            else:
                if (store.root.exists() and store.path('catalog/warehouse-policy.json').is_file()
                        and not store.path(INTENT).exists()):
                    before = compact_report(store, store.report())
                    need(not before['gaps'] and not before['integrity_quarantine_records']
                         and not before['quarantine_zip_count'], 'NINE_EXISTING_INTEGRITY')
                source = source_factory(authority=authority, symbol=symbol)
                report = run(store, source, now_ms=timestamp, trial=True,
                             archive_limit=archive_limit if mode == 'trial' else 10000,
                             clock_ms=(lambda: time.time_ns() // 1_000_000) if now_ms is None else None)
            item = dict(compact_report(store, report), free_bytes_before=free_before,
                        cap_bytes=CAP_BYTES, reserve_bytes=RESERVE_BYTES)
            summary['symbol_reports'].append(item)
            if mode != 'report':
                need(item['one_minute_rows'] and not item['gaps'] and not item['failures']
                     and not item['integrity_quarantine_records'] and not item['quarantine_zip_count'],
                     f'NINE_INTEGRITY_REFUSED_{symbol}')
                if mode != 'trial':
                    need(item['full_history_verified'], f'NINE_FULL_HISTORY_UNVERIFIED_{symbol}')
                else:
                    ends = [archive_window(name, symbol=SYMBOLS[0])[1] for name in catalog_index(store)]
                    need(ends and item['last_open_ms'] + 60_000 == max(ends),
                         'ETH_TRIAL_TRAILING_MINUTES_MISSING')
                    if not trial_marker.exists():
                        write_immutable(trial_marker, canonical(dict(item, status='TRIAL_PASSED')))
            print(f'PASS {symbol}')
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        summary.update(status='STOP', reason=str(exc))
    else:
        summary['status'] = 'PASS'
    # Content addressing preserves the reports of interrupted and retried runs.
    encoded = canonical(summary)
    write_immutable(reports / f'warehouse-nine-{seal(encoded)}.json', encoded)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('authorize', 'trial', 'continue', 'report', 'backfill'))
    parser.add_argument('--symbols', nargs='*')
    parser.add_argument('--archive-limit', type=int, default=1)
    args = parser.parse_args()
    try:
        need(sys.platform == 'win32' and Path('E:/').is_dir(), 'E_DRIVE_MISSING')
        atlas = safe(ATLAS)
        need(atlas.resolve(strict=False) == atlas, 'ATLAS_OWNER_PATH_SCOPE')
        if args.mode == 'authorize':
            ScopedVision(authority=AUTHORITY, symbol='ETHUSDT')
            private = safe(atlas / 'private')
            private.mkdir(parents=True, exist_ok=True)
            write_immutable(private / 'warehouse-authority.json', canonical(AUTHORITY))
            print('PASS authority')
            return 0
        result = execute(atlas, mode=args.mode, symbols=args.symbols, archive_limit=args.archive_limit)
        if result['status'] != 'PASS':
            print(f"STOP {result['reason']}")
            return 2
        print('PASS nine report')
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        print(f'STOP {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
