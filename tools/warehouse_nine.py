"""Resume the owner's ETH-first, nine-symbol public archive run."""

import argparse
from datetime import date
import json
from pathlib import Path
from shutil import disk_usage
import sys
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode
from urllib.request import ProxyHandler, build_opener
from xml.etree.ElementTree import ParseError, fromstring

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.research_warehouse_plan import CAP_BYTES, RESERVE_BYTES
from aql.warehouse.commit import INTENT
from aql.warehouse import gap_registry
from aql.warehouse.gap_catalog import KNOWN_PROBLEMS, KNOWN_STORE_NOTES, SECTION_COINS
from aql.warehouse import september_correction as september
from aql.warehouse.resume import BackfillProgress, PROGRESS
from aql.warehouse.engine import DAY, HistoricalWarehouse
from aql.warehouse.runner import catalog_index, run
from aql.warehouse.source import HOST, LIST_HOST, MAX_ZIP, NoRedirect, VisionHTTP, archive_window
from aql.warehouse.storage import _writer_lock, canonical, need, safe, seal
from aql.warehouse.symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.realtime_market_feed.close_io import write_immutable

ATLAS = Path('E:/ATLAS')
SYMBOLS = ('ETHUSDT', 'BNBUSDT', 'XRPUSDT', 'SOLUSDT', 'TRXUSDT',
           'DOGEUSDT', 'ADAUSDT', 'LINKUSDT', 'XLMUSDT')
AUTHORITY = {
    'bulk_download_ref': 'Owner WhatsApp, 2026-12-02 16:49 and 2026-12-03 14:50 Riyadh: top ten spot coins; ETH trial first, then nine non-BTC histories.',
    'source_rights_ref': 'Owner WhatsApp, 2026-12-02 16:45 Riyadh: public Binance Vision spot archives, verified checksums; owner decision 2026-12-03 21:07 Riyadh accepts documented gaps without filling.',
    'network_permission_ref': 'Owner WhatsApp, 2026-12-03 14:50 Riyadh: public spot 1m archives via https://data.binance.vision only.',
}


LISTING_AUTHORITY = {
    'listing_permission_ref': 'Owner WhatsApp, 2026-12-05 15:36 Riyadh ("allow, ok") to the question: allow GET for the archive listing only on https://s3-ap-northeast-1.amazonaws.com/data.binance.vision for Atlas research, public read, no keys, no orders.',
}
LISTING_FILE = 'warehouse-listing-authority.json'


def load_listing_authority(atlas):
    error = 'NINE_LISTING_AUTHORITY_REQUIRED'
    path = safe(atlas / 'private' / LISTING_FILE)
    expected = canonical(LISTING_AUTHORITY)
    need(path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size == len(expected)
         and path.read_bytes() == expected, error)
    return seal(expected)


class ScopedVision(VisionHTTP):
    listing_host = LIST_HOST

    def __init__(self, *, authority, symbol, opener=None, atlas=ATLAS):
        need(authority == AUTHORITY and symbol in SYMBOLS, 'NINE_SOURCE_SCOPE_REQUIRED')
        self.atlas = atlas
        super().__init__(authority=authority, symbol=symbol,
                         opener=opener or build_opener(ProxyHandler({}), NoRedirect()).open)

    def open(self, url, headers=None):
        listing = url.startswith(LIST_HOST + '?')
        if listing:
            load_listing_authority(self.atlas)
            query = url.removeprefix(LIST_HOST + '?')
            try:
                fields = parse_qsl(query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
            except ValueError as exc:
                raise ValueError('NINE_LISTING_QUERY_SCOPE') from exc
            args = dict(fields)
            required = {'list-type', 'max-keys', 'prefix'}
            token = args.get('continuation-token')
            need(not headers and len(args) == len(fields) and urlencode(fields) == query
                 and args.keys() in (required, required | {'continuation-token'})
                 and args['list-type'] == '2' and args['max-keys'] == '1000'
                 and args['prefix'] in {f'data/spot/{cadence}/klines/{self.symbol}/1m/'
                                        for cadence in ('monthly', 'daily')}
                 and (token is None or 0 < len(token) <= 8192), 'NINE_LISTING_QUERY_SCOPE')
        else:
            need(url.startswith(HOST + 'data/spot/'), 'SOURCE_HOST_DENIED')
            key = url.removeprefix(HOST).removesuffix('.CHECKSUM')
            need(archive_window(key, symbol=self.symbol)[1] <= HOLDOUT_START_MS,
                 'NINE_ARCHIVE_HOLDOUT')
        response = super().open(url, headers)
        if listing:
            declared = response.headers.get('Content-Type', '')
            if declared.partition(';')[0].strip().lower() not in {'application/xml', 'text/xml'}:
                response.close()
                raise ValueError('LIST_XML_UNSAFE')
        return response

    def small(self, url, maximum):
        raw = super().small(url, maximum)
        if url.startswith(LIST_HOST + '?'):
            need(b'<!DOCTYPE' not in raw.upper() and b'<!ENTITY' not in raw.upper()
                 and b'\x00' not in raw, 'LIST_XML_UNSAFE')
            try:
                root = fromstring(raw)
            except ParseError as exc:
                raise ValueError('LIST_XML_UNSAFE') from exc
            need(root.tag in {'ListBucketResult', '{http://s3.amazonaws.com/doc/2006-03-01/}ListBucketResult'}
                 and len(root.findall('{*}IsTruncated')) == 1
                 and root.findtext('{*}IsTruncated') in {'true', 'false'}, 'LIST_XML_UNSAFE')
            prefix = dict(parse_qsl(url.removeprefix(LIST_HOST + '?')))['prefix']
            for item in root.findall('{*}Contents'):
                key = item.findtext('{*}Key')
                need(len(item.findall('{*}Key')) == len(item.findall('{*}Size')) == 1
                     and key and key.startswith(prefix), 'LIST_XML_UNSAFE')
        return raw

    def discover(self, *, now_ms):
        pin = load_listing_authority(self.atlas)
        try:
            rows = super().discover(now_ms=min(now_ms, HOLDOUT_START_MS))
        except (ParseError, TypeError) as exc:
            raise ValueError('AUTHORIZED_HOST_DID_NOT_PROVIDE_XML_LISTING') from exc
        self.listing_evidence = dict(listing_source=LIST_HOST, listing_authority_sha256=pin)
        return rows


def requested_symbols(mode, symbols):
    need(set(SYMBOLS) == SPOT_SYMBOLS - {DEFAULT_SYMBOL}, 'NINE_SYMBOL_CENSUS')
    defaults = ('ETHUSDT',) if mode == 'trial' else SYMBOLS[1:] if mode == 'continue' else SYMBOLS
    selected = tuple(symbols or defaults)
    need(len(set(selected)) == len(selected) and set(selected) <= set(defaults), 'NINE_SYMBOL_SCOPE')
    return tuple(symbol for symbol in SYMBOLS if symbol in selected)


def recognized_eth_rejection(store, row):
    if store.symbol != september.ETH_SYMBOL:
        return False
    if row.get('schema') == 'aql.warehouse.rejection.v1':
        if ('native_diagnostic' in row
                or row.get('key') != september.ETH_KEY
                or row.get('reason') != 'NATIVE_TIME_OR_MARKET_FIELDS'
                or row.get('source_sha256') != september.ETH_ZIP_PIN
                or row.get('checksum_sha256') != september.ETH_CHECKSUM_PIN):
            return False
    else:
        diagnostic = row.get('native_diagnostic') or row
        if (row.get('key', diagnostic.get('source_key')) != september.ETH_KEY
                or row.get('reason', diagnostic.get('validator_error')) != 'NATIVE_TIME_OR_MARKET_FIELDS'
                or diagnostic.get('source_zip_sha256') != september.ETH_ZIP_PIN
                or diagnostic.get('checksum_sha256') != september.ETH_CHECKSUM_PIN):
            return False
    raw = store.path(f'raw/{september.ETH_ZIP_PIN}.zip')
    checksum = store.path(f'raw/{september.ETH_CHECKSUM_PIN}.CHECKSUM')
    need(raw.stat().st_size <= MAX_ZIP and checksum.stat().st_size <= 512,
         'NINE_ETH_ANOMALY_EVIDENCE_BOUND')
    # Re-derive from retained publisher bytes. The old diagnostic may have
    # failed to localize ETH, but neither it nor its disposition is rewritten.
    september.derive_eth(raw.read_bytes(), checksum.read_bytes())
    return True


def quarantine_census(store):
    total = interrupted = documented = 0
    for path in store.path('quarantine').glob('*.json'):
        need(path.stat().st_size <= 8 * 1024 * 1024, 'NINE_QUARANTINE_BOUND')
        body = path.read_bytes()
        need(path.stem == seal(body), 'NINE_QUARANTINE_DIGEST')
        row = json.loads(body)
        total += 1
        if (row.get('error_type') in {'ConnectionResetError', 'TimeoutError', 'URLError', 'ConnectionAbortedError'}
                or row.get('reason') == 'DOWNLOAD_INTERRUPTED'):
            interrupted += 1
        elif recognized_eth_rejection(store, row):
            documented += 1
    return dict(quarantine_records=total, transport_interruptions=interrupted,
                documented_eth_anomaly_records=documented,
                integrity_quarantine_records=total-interrupted-documented)


def compact_report(store, report):
    return dict(symbol=store.symbol, first_open_ms=report['stored_first_open_ms'],
                last_open_ms=report['stored_last_open_ms'], one_minute_rows=report['one_minute_rows'],
                gaps=report['internal_gaps'], archive_boundary_missing=report['archive_boundary_missing_ranges'],
                **quarantine_census(store),
                quarantine_zip_count=report['quarantined_checksum_candidates'],
                duplicate_source_rows=report['overlapping_accepted_source_rows'],
                stored_bytes=report['stored_bytes'], full_history_verified=report.get('full_history_verified'),
                failures=report.get('failures', []))



def bounded_listing(source, cutoff, symbol):
    """Validate the key before any runner acquisition or retained parse."""
    discover = source.discover

    def eligible(*, now_ms):
        rows = []
        for row in discover(now_ms=min(now_ms, cutoff)):
            start, end = archive_window(row['key'], symbol=symbol)
            need((row['start_ms'], row['end_ms']) == (start, end), 'NINE_ARCHIVE_WINDOW')
            if end <= cutoff:
                rows.append(row)
        need(rows, 'NINE_ELIGIBLE_LISTING_EMPTY')
        return rows

    source.discover = eligible
    return source


def eth_evidence(store, authority):
    need(not store.path(INTENT).exists() and store.path(PROGRESS).is_file(),
         'ETH_TRIAL_REQUIRED')
    index = catalog_index(store)
    progress = BackfillProgress(store)
    progress.validate(index)
    need(progress.last, 'ETH_TRIAL_REQUIRED')
    receipts = {}
    for key, records in index.items():
        need(archive_window(key, symbol=store.symbol)[1] <= HOLDOUT_START_MS,
             'NINE_ARCHIVE_HOLDOUT')
        for receipt in records:
            pin = receipt['source_zip_sha256']
            checksum = receipt['checksum_sha256']
            raw_path = store.path(f'raw/{pin}.zip')
            manifest_path = store.path(f'raw/{checksum}.CHECKSUM')
            need(0 < raw_path.stat().st_size <= MAX_ZIP
                 and raw_path.stat().st_size == receipt['source_zip_bytes']
                 and 0 < manifest_path.stat().st_size <= 512
                 and seal(raw_path.read_bytes()) == pin
                 and seal(manifest_path.read_bytes()) == checksum, 'ETH_EVIDENCE_DIGEST')
            receipts[pin] = receipt['receipt_sha256']
    need(receipts, 'ETH_TRIAL_REQUIRED')
    return dict(authority_sha256=seal(canonical(authority)), receipts=receipts)


def require_eth(marker, store, authority, *, full=False, current_only=False):
    reason = 'ETH_FULL_HISTORY_REQUIRED' if full else 'ETH_TRIAL_REQUIRED'
    need(marker.is_file(), reason)
    recorded = json.loads(marker.read_bytes())
    need(type(recorded) is dict and isinstance(recorded.get('gap_registry_sha256'), str), reason)
    pin = recorded['gap_registry_sha256']
    if full or current_only:
        ledger = gap_registry.read(store)
        need(ledger['gap_registry_sha256'] == pin, reason)
    else:
        need(store.path(gap_registry.POINTER).is_file(), reason)
        ledger = gap_registry.historical_trial(store, pin)
        from aql.warehouse.registry import snapshot
        snapshot(store)
    proof = ledger['acquisition']
    actual = eth_evidence(store, authority)
    receipts = {row['zip_sha256']: row['receipt_sha256'] for row in ledger['source_archives']}
    need(receipts and ledger['rows'] > 0 and proof is not None
         and proof['phase'] == ('backfill' if full else 'trial')
         and not proof['failed_source_partitions'] and proof['discovery_failure_sha256'] is None
         and proof['authority_sha256'] == recorded.get('authority_sha256') == actual['authority_sha256']
         and recorded.get('listing_snapshot_sha256') == proof['listing_sha256']
         and recorded.get('listing_authority_sha256') == proof.get('listing_authority_sha256')
         and recorded.get('receipts') == receipts
         and all(actual['receipts'].get(key) == digest for key, digest in receipts.items())
         and (recorded.get('first_open_ms'), recorded.get('last_open_ms')) ==
             (ledger['first_open_ms'], ledger['last_open_ms']), reason)
    if full:
        need(receipts == actual['receipts'] and proof['exhausted']
             and ledger['status'] in {'ACQUIRED_WITH_GAPS', 'ACQUIRED_NO_GAPS'}, reason)


def mark_eth(marker, store, authority, ledger):
    evidence = dict(eth_evidence(store, authority),
                    first_open_ms=ledger['first_open_ms'], last_open_ms=ledger['last_open_ms'],
                    listing_snapshot_sha256=ledger['acquisition']['listing_sha256'],
                    gap_registry_sha256=ledger['gap_registry_sha256'])
    listing_pin = ledger['acquisition'].get('listing_authority_sha256')
    if listing_pin is not None:
        evidence['listing_authority_sha256'] = listing_pin
    write_immutable(marker, canonical(evidence))



def writer_lock(root):
    lock = safe(root / 'catalog' / 'writer.lock')
    need(lock.is_file() and lock.stat().st_nlink == 1, 'BTC_SHARED_LOCK_MUST_ALREADY_EXIST')
    return _writer_lock(lock)


def guard_existing(store):
    """Inspect metadata before report reads and before writer recovery."""
    need(not store.path(INTENT).exists(), 'NINE_PENDING_COMMIT_RECOVERY_BLOCKED')
    # Quarantine ZIP names are digest pairs and carry no independently known period.
    need(not any(store.path('quarantine').glob('*.zip')), 'NINE_QUARANTINE_ZIP_WINDOW_UNKNOWN')
    need(all(archive_window(key, symbol=store.symbol)[1] <= HOLDOUT_START_MS
             for key in catalog_index(store)), 'NINE_ARCHIVE_HOLDOUT')
    for shard in store.path('bars').glob('????-??-??.sqlite'):
        day = (date.fromisoformat(shard.stem) - date(1970, 1, 1)).days * DAY
        need(day + DAY <= HOLDOUT_START_MS, 'NINE_SHARD_HOLDOUT')


def load_authority(atlas):
    path = safe(atlas / 'private' / 'warehouse-gap-authority.json')
    need(path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size <= 4096,
         'NINE_AUTHORITY_FILE_REQUIRED')
    authority = json.loads(path.read_bytes())
    need(authority == AUTHORITY, 'NINE_SOURCE_SCOPE_REQUIRED')
    return authority


def check_prerequisites(atlas, mode, *, symbols=(), factory=HistoricalWarehouse,
                        free_space=lambda path: disk_usage(path).free):
    root = safe(atlas / 'DataWarehouse')
    need(root.is_dir(), 'WAREHOUSE_ROOT_REQUIRED')
    need(free_space(atlas) > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
    authority = load_authority(atlas) if mode != 'report' else None
    selected = requested_symbols(mode, symbols)
    reports = safe(atlas / 'reports')
    trial_marker = safe(reports / 'warehouse-nine-eth-gap-trial.json')
    full_marker = safe(reports / 'warehouse-nine-eth-gap-acquisition.json')
    with writer_lock(root):
        for symbol in selected:
            store = factory(root, symbol=symbol)
            guard_existing(store)
            need(store.used() < CAP_BYTES, 'WAREHOUSE_BUDGET_EXCEEDED')
            if mode != 'report':
                need(not quarantine_census(store)['integrity_quarantine_records'],
                     'NINE_EXISTING_INTEGRITY')
        if mode != 'report':
            eth = factory(root, symbol=SYMBOLS[0])
            guard_existing(eth)
            if mode != 'trial' or trial_marker.is_file():
                require_eth(trial_marker, eth, authority, current_only=mode == 'trial')
            if mode == 'continue' or (mode == 'backfill' and SYMBOLS[0] not in selected):
                require_eth(full_marker, eth, authority, full=True)
    return authority

def execute(atlas, *, mode, symbols=(), archive_limit=1, factory=HistoricalWarehouse,
            source_factory=ScopedVision, free_space=lambda path: disk_usage(path).free,
            now_ms=None):
    need(mode in ('trial', 'continue', 'backfill', 'report'), 'NINE_MODE')
    selected = requested_symbols(mode, symbols)
    root = safe(atlas / 'DataWarehouse')
    reports = safe(atlas / 'reports')
    trial_marker = safe(reports / 'warehouse-nine-eth-gap-trial.json')
    full_marker = safe(reports / 'warehouse-nine-eth-gap-acquisition.json')
    need(root.is_dir(), 'WAREHOUSE_ROOT_REQUIRED')
    need(free_space(atlas) > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
    need(type(archive_limit) is int and 1 <= archive_limit <= 3, 'NINE_TRIAL_ARCHIVE_LIMIT')
    timestamp = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    summary = dict(schema='aql.warehouse.nine.v1', mode=mode, ETH_DECISION=september.ETH_DECISION, orders=0, trading_authority='NONE',
                   total_estimate='UNKNOWN_WITHOUT_A_COMPLETE_PUBLISHER_LISTING_FOR_ALL_NINE',
                   section_coins=SECTION_COINS, known_problems=KNOWN_PROBLEMS,
                   known_store_notes=KNOWN_STORE_NOTES, symbol_reports=[])
    authority = check_prerequisites(atlas, mode, symbols=symbols, factory=factory,
                                    free_space=free_space)
    if source_factory is ScopedVision and mode != 'report' and not (mode == 'trial' and trial_marker.is_file()):
        load_listing_authority(atlas)
        source_factory = lambda **kwargs: ScopedVision(atlas=atlas, **kwargs)
    eth = factory(root, symbol=SYMBOLS[0]) if mode != 'report' else None
    reports.mkdir(exist_ok=True)
    try:
        for symbol in selected:
            free_before = free_space(atlas)
            need(free_before > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
            store = factory(root, symbol=symbol)
            with writer_lock(root):
                guard_existing(store)
                if mode == 'backfill' and symbol != SYMBOLS[0]:
                    guard_existing(eth)
                    require_eth(full_marker, eth, authority, full=True)
                need(store.used() < CAP_BYTES, 'WAREHOUSE_BUDGET_EXCEEDED')
                retained_only = mode == 'report' or (mode == 'trial' and trial_marker.is_file())
                if retained_only:
                    # Refuse a missing/stale ledger before requesting the native report.
                    gap_registry.read(store)
                report = store.report() if retained_only else None
                if not retained_only and store.path('catalog/warehouse-policy.json').is_file():
                    before = compact_report(store, store.report())
                    need(not before['integrity_quarantine_records']
                         and not before['quarantine_zip_count'], 'NINE_EXISTING_INTEGRITY')
            if not retained_only:
                source = bounded_listing(source_factory(authority=authority, symbol=symbol),
                                         min(timestamp, HOLDOUT_START_MS), symbol)
                report = run(store, source, now_ms=min(timestamp, HOLDOUT_START_MS), trial=True, admission_check=guard_existing, document_gaps=True, gap_phase=mode,
                             archive_limit=archive_limit if mode == 'trial' else 10000,
                             clock_ms=(lambda: time.time_ns() // 1_000_000) if now_ms is None else None)
            with writer_lock(root):
                guard_existing(store)
                item = dict(compact_report(store, report), free_bytes_before=free_before,
                            cap_bytes=CAP_BYTES, reserve_bytes=RESERVE_BYTES)
                ledger = gap_registry.read(store)
                if ledger is not None:
                    pin = ledger['gap_registry_sha256']
                    item.update(gap_status=ledger['status'], gap_warning=ledger['warning'],
                                gap_registry_sha256=pin, missing_candles=ledger['missing_candles'],
                                readable_gap_report=f'receipts/{pin}.gap-registry.txt')
                    if ledger.get('native_anomalies'):
                        item.update(gaps=[[gap['start_ms'], gap['end_ms']] for gap in ledger['gaps']
                                          if gap['missing_candles']],
                                    parked_candles=ledger['parked_candles'],
                                    native_anomaly_count=len(ledger['native_anomalies']),
                                    research_blocked=ledger['research_blocked'])
                    if ledger['warning']:
                        print(f"WARNING {symbol} gap ratio at least {ledger['warning_threshold_bps']} bps")
                summary['symbol_reports'].append(item)
                if mode != 'report':
                    need(item['one_minute_rows'] and not item['failures']
                         and not item['integrity_quarantine_records'] and not item['quarantine_zip_count'],
                         f'NINE_INTEGRITY_REFUSED_{symbol}')
                    if mode != 'trial':
                        need(ledger is not None and ledger['status'] in
                             {'ACQUIRED_WITH_GAPS', 'ACQUIRED_NO_GAPS'},
                             f'NINE_ACQUISITION_INCOMPLETE_{symbol}')
                        if symbol == SYMBOLS[0]:
                            if full_marker.exists():
                                require_eth(full_marker, store, authority, full=True)
                            else:
                                mark_eth(full_marker, store, authority, ledger)
                    elif not trial_marker.exists():
                        mark_eth(trial_marker, store, authority, ledger)
            symbol_status = ('DOCUMENTED_ANOMALIES_RESEARCH_BLOCKED' if item.get('research_blocked')
                             else 'PASS_WITH_DOCUMENTED_ANOMALIES' if item.get('native_anomaly_count')
                             else 'PASS')
            print(f'{symbol_status} {symbol}')
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        summary.update(status='STOP', reason=str(exc))
    else:
        items = summary['symbol_reports']
        summary['status'] = (
            'DOCUMENTED_ANOMALIES_RESEARCH_BLOCKED' if any(item.get('research_blocked') for item in items)
            else 'PASS_WITH_DOCUMENTED_ANOMALIES' if any(item.get('native_anomaly_count') for item in items)
            else 'PASS'
        )
    # Content addressing preserves the reports of interrupted and retried runs.
    encoded = canonical(summary)
    write_immutable(reports / f'warehouse-nine-{seal(encoded)}.json', encoded)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('authorize', 'authorize-listing', 'trial', 'continue', 'report', 'backfill'))
    parser.add_argument('--preflight-only', action='store_true')
    parser.add_argument('--attest-owner-references', action='store_true')
    parser.add_argument('--attest-owner-listing', action='store_true')
    parser.add_argument('--symbols', nargs='*')
    parser.add_argument('--archive-limit', type=int, default=1)
    args = parser.parse_args()
    try:
        need(sys.platform == 'win32' and Path('E:/').is_dir(), 'E_DRIVE_MISSING')
        atlas = safe(ATLAS)
        need(atlas.resolve(strict=False) == atlas, 'ATLAS_OWNER_PATH_SCOPE')
        if args.mode == 'authorize-listing':
            need(args.attest_owner_listing and not args.preflight_only and not args.symbols
                 and not args.attest_owner_references, 'NINE_LISTING_ATTESTATION_REQUIRED')
            private = safe(atlas / 'private')
            private.mkdir(parents=True, exist_ok=True)
            write_immutable(safe(private / LISTING_FILE), canonical(LISTING_AUTHORITY))
            print('PASS listing authority')
            return 0
        need(not args.attest_owner_listing, 'NINE_LISTING_ATTESTATION_REQUIRED')
        if args.mode == 'authorize':
            need(not args.preflight_only, 'NINE_AUTHORIZE_PREFLIGHT_UNSUPPORTED')
            need(args.attest_owner_references, 'OWNER_REFERENCE_ATTESTATION_REQUIRED')
            ScopedVision(authority=AUTHORITY, symbol='ETHUSDT')
            private = safe(atlas / 'private')
            private.mkdir(parents=True, exist_ok=True)
            write_immutable(private / 'warehouse-gap-authority.json', canonical(AUTHORITY))
            print('PASS authority')
            return 0
        if args.preflight_only:
            check_prerequisites(atlas, args.mode, symbols=args.symbols)
            print('PASS nine prerequisites')
            return 0
        result = execute(atlas, mode=args.mode, symbols=args.symbols, archive_limit=args.archive_limit)
        if result['status'] == 'STOP':
            print(f"STOP {result['reason']}")
            return 2
        print(f"{result['status']} nine report")
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        print(f'STOP {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
