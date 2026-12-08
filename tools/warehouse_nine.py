"""Resume the owner's ETH-first, nine-symbol public archive run."""

import argparse
from datetime import date
import json
import os
import re
from pathlib import Path
from shutil import disk_usage
import sys
import sqlite3
import subprocess
import time
from urllib.parse import parse_qsl, urlencode
from urllib.request import ProxyHandler, build_opener
from xml.etree.ElementTree import ParseError, fromstring

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.research_warehouse_plan import CAP_BYTES, RESERVE_BYTES
from aql.warehouse.authority import LISTING_AUTHORITY
from aql.warehouse.quarantine import quarantine_census, recognized_eth_rejection
from aql.warehouse.commit import INTENT
from aql.warehouse import gap_registry, nine_obstacles as nine_evidence
from aql.warehouse.gap_catalog import KNOWN_PROBLEMS, KNOWN_STORE_NOTES, SECTION_COINS
from aql.warehouse import september_correction as september
from aql.warehouse.resume import BackfillProgress, PROGRESS
from aql.warehouse.engine import DAY, HistoricalWarehouse
from aql.warehouse.runner import catalog_index, run
from aql.warehouse.source import HOST, LIST_HOST, MAX_ZIP, NoRedirect, VisionHTTP, archive_window, verify_nine_retained
from aql.warehouse.storage import _writer_lock, canonical, need, safe, seal, sync_directory
from aql.warehouse.symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.realtime_market_feed.close_io import write_immutable

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
ATLAS = Path('E:/ATLAS')
SYMBOLS = ('ETHUSDT', 'BNBUSDT', 'XRPUSDT', 'SOLUSDT', 'TRXUSDT',
           'DOGEUSDT', 'ADAUSDT', 'LINKUSDT', 'XLMUSDT')
AUTHORITY = {
    'bulk_download_ref': 'Owner WhatsApp, 2026-12-02 16:49 and 2026-12-03 14:50 Riyadh: top ten spot coins; ETH trial first, then nine non-BTC histories.',
    'source_rights_ref': 'Owner WhatsApp, 2026-12-02 16:45 Riyadh: public Binance Vision spot archives, verified checksums; owner decision 2026-12-03 21:07 Riyadh accepts documented gaps without filling.',
    'network_permission_ref': 'Owner WhatsApp, 2026-12-03 14:50 Riyadh: public spot 1m archives via https://data.binance.vision only.',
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


def guard_existing(store, *, allow_named_pending=False):
    """Inspect metadata before report reads and before writer recovery."""
    need(allow_named_pending or not store.path(INTENT).exists(), 'NINE_PENDING_COMMIT_RECOVERY_BLOCKED')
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

class NineOperations:
    def __init__(self, reports, sleep):
        self.reports = reports
        self.sleep = sleep
        self.symbol = self.key = None
        self.stage = 'PREFLIGHT'
        self.previous = {}
        self.recheck_eth = None

    def context(self, store, key, stage):
        self.symbol, self.key, self.stage = store.symbol, key, stage

    def resume(self, store):
        if self.recheck_eth is not None and store.symbol != SYMBOLS[0]:
            self.recheck_eth()
        self.previous = {}
        pointer = store.path(gap_registry.POINTER)
        if pointer.is_file():
            ledger, _ = gap_registry.verify_nine_resume(store)
            proof = ledger['acquisition'] or {}
            for key, pin in proof.get('source_obstacles', {}).items():
                nine_evidence.verify(store, pin, key=key, listing_pin=proof['listing_sha256'])
                self.previous[key] = pin
        self.restore_reports(store)

    def restore_reports(self, store):
        directory = safe(self.reports / nine_evidence.DIRECTORY)
        if not directory.is_dir():
            return
        candidates, resolved, linked, listings = {}, [], set(), {}
        for path in sorted(directory.glob('*.json')):
            report = nine_evidence.read_report(store, path.stem)
            if report['symbol'] != store.symbol:
                continue
            status, key = report['status'], report['archive_key']
            if status == 'RESOLVED':
                resolved.append(report)
                continue
            if status != 'DEFERRED_SOURCE':
                continue
            listing_pin = report['listing_sha256']
            nine_evidence.verify(store, path.stem, key=key, listing_pin=listing_pin)
            if listing_pin not in listings:
                listing = gap_registry.sealed_object(store, 'catalog', listing_pin)
                need(seal(canonical(listing)) == listing_pin
                     and listing['schema'] == 'aql.warehouse.source-listing.v1'
                     and listing['source_class'] == 'RETROSPECTIVE_NON_PIT'
                     and listing['authority'] == AUTHORITY
                     and type(listing['observed_ms']) is int
                     and 0 < listing['observed_ms'] <= HOLDOUT_START_MS,
                     'NINE_OBSTACLE_LISTING_BINDING')
                entries = {}
                for item in listing['archives']:
                    bounds = archive_window(item['key'], symbol=store.symbol)
                    need(item['key'] not in entries and 0 <= bounds[0] < bounds[1] <= listing['observed_ms']
                         and bounds == (item['start_ms'], item['end_ms']), 'NINE_OBSTACLE_LISTING_BINDING')
                    entries[item['key']] = bounds
                listings[listing_pin] = gap_registry.required_partitions(listing['archives'])
            need(key in listings[listing_pin], 'NINE_OBSTACLE_LISTING_BINDING')
            candidates[path.stem] = report
        for pin, report in candidates.items():
            predecessor = report['previous_obstacle_sha256']
            if predecessor in candidates and candidates[predecessor]['archive_key'] == report['archive_key']:
                linked.add(predecessor)
        index = catalog_index(store)
        for report in resolved:
            previous = report['previous_obstacle_sha256']
            if previous not in candidates or report['archive_key'] != candidates[previous]['archive_key']:
                continue
            key = report['archive_key']
            receipts = {row['receipt_sha256'] for row in index.get(key, ())}
            if not receipts:
                from aql.warehouse import native_anomaly

                if native_anomaly.read_stage(store, key, 'ingestion_complete') is not None:
                    receipts = {row['anomaly_id'] for row in native_anomaly.records(store, keys=(key,))}
            # Resolution affects retry hints only. Admission still checks the
            # original and committed ledger evidence independently.
            if receipts.intersection(report['resolution_sha256s']):
                linked.add(previous)
        for pin, report in sorted(candidates.items()):
            if pin not in linked:
                self.previous[report['archive_key']] = pin

    def check_listing(self, keys):
        need(self.previous.keys() <= keys, 'NINE_OBSTACLE_MISSING_FROM_LISTING')

    def save(self, *, status, item=None, listing_pin=None, exc=None, attempts=0,
             previous=None, resolution=()):
        body = dict(schema=nine_evidence.SCHEMA, symbol=self.symbol,
                    archive_key=item['key'] if item else self.key, listing_sha256=listing_pin,
                    period=[item['start_ms'], item['end_ms']] if item else None,
                    status=status, stage=self.stage, attempt_count=attempts,
                    previous_obstacle_sha256=previous, resolution_sha256s=resolution,
                    error_chain=nine_evidence.error_details(exc) if exc else [])
        raw = canonical(dict(body=body, report_sha256=seal(canonical(body))))
        need(len(raw) <= nine_evidence.MAX_REPORT, 'NINE_OBSTACLE_BOUND')
        target = safe(self.reports / nine_evidence.DIRECTORY)
        target.mkdir(parents=True, exist_ok=True)
        pin = seal(raw)
        write_immutable(safe(target / f'{pin}.json'), raw)
        sync_directory(target)
        return pin

    def defer(self, store, item, listing_pin, exc, attempts, previous):
        try:
            pin = self.save(status='DEFERRED_SOURCE', item=item, listing_pin=listing_pin,
                            exc=exc, attempts=attempts, previous=previous or self.previous.get(item['key']))
        except Exception as save_error:
            self.print_error(exc)
            raise ValueError('NINE_OBSTACLE_WRITE_FAILED') from save_error
        nine_evidence.verify(store, pin, key=item['key'], listing_pin=listing_pin)
        print(f'DEFERRED_SOURCE {store.symbol} {item["key"]} {pin}')
        return pin

    def close(self, store, item, listing_pin, pin, attempts):
        previous = self.previous.pop(item['key'], None)
        references = sorted({p for p in (pin, previous) if p is not None})
        if references:
            from aql.warehouse import native_anomaly

            resolution = [r['receipt_sha256'] for r in catalog_index(store).get(item['key'], [])]
            if not resolution:
                resolution = [r['anomaly_id'] for r in native_anomaly.records(store, keys=(item['key'],))]
            need(bool(resolution), 'NINE_OBSTACLE_RESOLUTION_REQUIRED')
            for reference in references:
                self.save(status='RESOLVED', item=item, listing_pin=listing_pin,
                          attempts=attempts, previous=reference, resolution=sorted(resolution))

    def print_error(self, exc):
        print(f'STOP {nine_evidence.safe_message(exc)}')
        print(canonical(dict(symbol=self.symbol, archive_key=self.key,
                             stage=self.stage, error_chain=nine_evidence.error_details(exc))).decode())

    def stop(self, exc, *, status='FATAL'):
        self.print_error(exc)
        try:
            return self.save(status=status, exc=exc)
        except Exception as write_error:
            print(f'STOP NINE_OBSTACLE_WRITE_FAILED {nine_evidence.safe_message(write_error)}')
            return None


# A failure is local only when the operation is already inside the exact coin's
# scope and emits an explicit coin-local code. Unknown errors stop the run.
LOCAL_STOPS = {
    'NINE_PENDING_COMMIT_RECOVERY_BLOCKED', 'ARCHIVE_COMMIT_RECOVERY_REQUIRED',
    'NINE_EXISTING_INTEGRITY', 'SHARD_INTEGRITY', 'SHARD_IDENTITY',
    'SHARD_ROW_BOUND_OR_IDENTITY', 'REGISTRY_UNCOMMITTED_OR_MISSING_ROWS',
    'REGISTRY_SOURCE_IDENTITY', 'REGISTRY_SOURCE_FACTS',
    'SOURCE_BAR_CONFLICT', 'REGISTRY_SOURCE_CONFLICT', 'SOURCE_CATALOG_CONFLICT',
    'REGISTRY_CHAIN_OR_IDENTITY', 'REGISTRY_CHECKPOINT_DIGEST',
    'REGISTRY_SNAPSHOT_PENDING_OR_CORRUPT', 'GAP_REGISTRY_FACTS_MISMATCH',
    'GAP_REGISTRY_HASH_MISMATCH', 'GAP_REGISTRY_EVIDENCE_HASH_MISMATCH',
    'GAP_REGISTRY_INCIDENT_HASH_MISMATCH', 'NATIVE_ANOMALY_SHARD_CHANGED',
}


def execute(atlas, *, mode, symbols=(), archive_limit=1, factory=HistoricalWarehouse,
            source_factory=ScopedVision, free_space=lambda path: disk_usage(path).free,
            now_ms=None, operations=None):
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
    if operations is None:
        authority = check_prerequisites(atlas, mode, symbols=symbols, factory=factory,
                                        free_space=free_space)
    else:
        authority = load_authority(atlas) if mode != 'report' else None
        if mode != 'report':
            with writer_lock(root):
                eth = factory(root, symbol=SYMBOLS[0])
                guard_existing(eth)
                if mode != 'trial' or trial_marker.is_file():
                    require_eth(trial_marker, eth, authority, current_only=mode == 'trial')
                if mode == 'continue' or (mode == 'backfill' and SYMBOLS[0] not in selected):
                    require_eth(full_marker, eth, authority, full=True)
    uses_scoped_source = source_factory is ScopedVision and mode != 'report'
    if uses_scoped_source and not (mode == 'trial' and trial_marker.is_file()):
        load_listing_authority(atlas)
        source_factory = lambda **kwargs: ScopedVision(atlas=atlas, **kwargs)
    eth = factory(root, symbol=SYMBOLS[0]) if mode != 'report' else None

    def admit_nine(store):
        guard_existing(store)
        need(not quarantine_census(store)['integrity_quarantine_records'],
             'NINE_EXISTING_INTEGRITY')
        need(load_authority(atlas) == authority, 'NINE_SOURCE_SCOPE_REQUIRED')
        if uses_scoped_source:
            load_listing_authority(atlas)
        need(free_space(atlas) > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
    def recheck_eth():
        try:
            guard_existing(eth)
            require_eth(full_marker, eth, authority, full=True)
        except (ValueError, OSError, sqlite3.Error) as cause:
            raise ValueError('NINE_ETH_GATE_CHANGED') from cause

    if operations is not None:
        operations.recheck_eth = recheck_eth

    reports.mkdir(exist_ok=True)
    try:
        for symbol in selected:
            store = prior = None
            if operations is not None:
                operations.symbol, operations.key, operations.stage = symbol, None, 'COIN_PREFLIGHT'
            try:
                free_before = free_space(atlas)
                need(free_before > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
                store = factory(root, symbol=symbol)
                if operations is not None:
                    operations.context(store, None, 'COIN_PREFLIGHT')
                    pointer = store.path(gap_registry.POINTER)
                    if pointer.is_file():
                        from aql.warehouse.commit import read_state

                        prior = read_state(pointer, 'GAP_REGISTRY_POINTER_HASH_MISMATCH').get('sha256')

                with writer_lock(root):
                    guard_existing(store)
                    if (mode == 'backfill' or operations is not None and mode == 'continue') and symbol != SYMBOLS[0]:
                        if operations is not None:
                            operations.context(eth, None, 'ETH_GATE')
                        guard_existing(eth)
                        require_eth(full_marker, eth, authority, full=True)
                        if operations is not None:
                            operations.context(store, None, 'COIN_PREFLIGHT')
                    need(store.used() < CAP_BYTES, 'WAREHOUSE_BUDGET_EXCEEDED')
                    retained_only = mode == 'report' or (mode == 'trial' and trial_marker.is_file())
                    if retained_only:
                        # Refuse a missing/stale ledger before requesting the native report.
                        gap_registry.read(store)
                    report = store.report() if retained_only else None
                    if operations is not None and not retained_only:
                        for receipts in catalog_index(store).values():
                            for receipt in receipts:
                                verify_nine_retained(store, receipt['source_zip_sha256'],
                                                     receipt['checksum_sha256'], required=True)
                        if prior is not None:
                            _, current = gap_registry.verify_nine_resume(store)
                            if not current:
                                print(f'NOT CURRENT {symbol} {prior}')
                        need(not quarantine_census(store)['integrity_quarantine_records'],
                             'NINE_EXISTING_INTEGRITY')
                    if not retained_only and store.path('catalog/warehouse-policy.json').is_file():
                        before = compact_report(store, store.report())
                        need(not before['integrity_quarantine_records']
                             and not before['quarantine_zip_count'], 'NINE_EXISTING_INTEGRITY')
                if not retained_only:
                    if operations is not None:
                        operations.context(store, None, 'RUNNER')
                    source = bounded_listing(source_factory(authority=authority, symbol=symbol),
                                             min(timestamp, HOLDOUT_START_MS), symbol)
                    report = run(store, source, now_ms=min(timestamp, HOLDOUT_START_MS), trial=True,
                                 admission_check=admit_nine if operations is not None else guard_existing,
                                 document_gaps=True, gap_phase=mode,
                                 archive_limit=archive_limit if mode == 'trial' else 10000,
                                 clock_ms=(lambda: time.time_ns() // 1_000_000) if now_ms is None else None,
                                 nine_obstacles=operations)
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
                    if operations is not None:
                        item['status'] = ledger['status'] if ledger['status'].startswith('ACQUIRED_') else 'PARTIAL'
                        proof = ledger['acquisition'] or {}
                        item['source_obstacles'] = proof.get('source_obstacles', {})
                        item['pending_ranges'] = proof.get('pending_ranges', [])
                        item['gaps'] = [[gap['start_ms'], gap['end_ms']] for gap in ledger['gaps']
                                        if gap['missing_candles']]
                    summary['symbol_reports'].append(item)
                    if operations is not None and (item['source_obstacles'] or
                            (mode != 'trial' and item['status'] == 'PARTIAL')):
                        print(f'PARTIAL {symbol}')
                        if symbol == SYMBOLS[0] and mode != 'report':
                            break
                        continue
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
            except Exception as exc:
                if operations is not None and operations.stage == 'DISCOVERY' and nine_evidence.transport(exc):
                    obstacle = operations.stop(exc, status='DISCOVERY_DEFERRED')
                    need(obstacle is not None, 'NINE_OBSTACLE_WRITE_FAILED')
                    summary['symbol_reports'].append(dict(
                        symbol=symbol, status='PARTIAL', obstacle_sha256=obstacle,
                        last_documented_ledger_sha256=prior, ledger_status='NOT CURRENT'))
                    if symbol == SYMBOLS[0]:
                        break
                    continue
                if (operations is None or mode == 'report' or store is None or symbol == SYMBOLS[0]
                        or operations.stage == 'ETH_GATE' or str(exc) not in LOCAL_STOPS):
                    raise
                obstacle = operations.stop(exc, status='PARKED')
                need(obstacle is not None, 'NINE_OBSTACLE_WRITE_FAILED')
                # Lock acquisition proves the failed writer was released. Check
                # shared resources and the ETH marker again before another coin.
                with writer_lock(root):
                    need(free_space(atlas) > RESERVE_BYTES, 'WAREHOUSE_FREE_RESERVE')
                    need(load_authority(atlas) == authority, 'NINE_SOURCE_SCOPE_REQUIRED')
                    if uses_scoped_source:
                        load_listing_authority(atlas)
                    guard_existing(eth)
                    require_eth(full_marker, eth, authority, full=True)
                print(f'PARKED {symbol} {obstacle}')
                summary['symbol_reports'].append(dict(
                    symbol=symbol, status='PARKED', obstacle_sha256=obstacle,
                    last_documented_ledger_sha256=prior, ledger_status='NOT CURRENT'))
    except (Exception, KeyboardInterrupt) as exc:
        if operations is None and not isinstance(exc, (ValueError, OSError, RuntimeError, sqlite3.Error)):
            raise
        if operations is None:
            summary.update(status='STOP', reason=str(exc))
        else:
            summary.update(status='STOP', reason=nine_evidence.safe_message(exc),
                           failed_symbol=operations.symbol, archive_key=operations.key,
                           obstacle_sha256=operations.stop(exc),
                           last_documented_ledger_sha256=prior, ledger_status='NOT CURRENT')
    else:
        items = summary['symbol_reports']
        summary['status'] = (
            'DOCUMENTED_ANOMALIES_RESEARCH_BLOCKED' if any(item.get('research_blocked') for item in items)
            else 'PASS_WITH_DOCUMENTED_ANOMALIES' if any(item.get('native_anomaly_count') for item in items)
            else 'PASS'
        )
        if operations is not None and (len(items) != len(selected) or any(
                item['status'] in {'PARKED', 'PARTIAL'} for item in items)):
            summary['status'] = 'PARTIAL - NOT FULLY ACQUIRED'
    # Content addressing preserves the reports of interrupted and retried runs.
    encoded = canonical(summary)
    write_immutable(reports / f'warehouse-nine-{seal(encoded)}.json', encoded)
    return summary


def check_recovery_checkout(expected_head):
    need(isinstance(expected_head, str) and re.fullmatch(r'[0-9a-f]{40}', expected_head),
         'NINE_RECOVER_HEAD_MISMATCH')
    root = safe(REPOSITORY_ROOT)
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    environment['GIT_OPTIONAL_LOCKS'] = '0'

    def git(*args):
        try:
            return subprocess.run(['git', '-C', str(root), *args], cwd=root, env=environment,
                                  capture_output=True, check=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('NINE_RECOVER_CHECKOUT_REQUIRED') from exc

    top = Path(os.fsdecode(git('rev-parse', '--show-toplevel').rstrip(b'\r\n')))
    need(top.resolve() == root.resolve(), 'NINE_RECOVER_CHECKOUT_REQUIRED')
    need(git('rev-parse', 'HEAD').strip() == expected_head.encode(), 'NINE_RECOVER_HEAD_MISMATCH')
    need(not git('status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none'),
         'NINE_RECOVER_WORKTREE_DIRTY')
    need(git('rev-parse', 'HEAD').strip() == expected_head.encode(), 'NINE_RECOVER_HEAD_MISMATCH')



def recover(atlas, *, symbol, key, expected_digest, expected_head, confirmed, factory=HistoricalWarehouse):
    from aql.warehouse import native_anomaly, registry
    from aql.warehouse.commit import DIGEST, SHARD, read_state

    need(confirmed and symbol in SYMBOLS, 'NINE_RECOVER_ATTESTATION_REQUIRED')
    check_recovery_checkout(expected_head)
    need(isinstance(expected_digest, str) and DIGEST.fullmatch(expected_digest),
         'NINE_RECOVER_DIGEST_REQUIRED')
    start, end = archive_window(key, symbol=symbol)
    need(end <= HOLDOUT_START_MS, 'NINE_ARCHIVE_HOLDOUT')
    store = factory(safe(atlas / 'DataWarehouse'), symbol=symbol)
    need(store.path('catalog/warehouse-policy.json').is_file(), 'NINE_RECOVER_STORE_REQUIRED')
    load_authority(atlas)
    lock = safe(store.base_root / 'catalog' / 'writer.lock')
    need(lock.is_file() and lock.stat().st_nlink == 1, 'BTC_SHARED_LOCK_MUST_ALREADY_EXIST')

    def admit(exists, *, under_lock=False):
        need(exists, 'NINE_RECOVER_STORE_REQUIRED')
        intent = store.path(INTENT)
        need(intent.is_file() and intent.stat().st_nlink == 1
             and 0 < intent.stat().st_size <= 8 * 1024 * 1024, 'NINE_RECOVER_NAMED_INTENT_REQUIRED')
        state = read_state(intent, 'ARCHIVE_COMMIT_INVALID')
        need(seal(intent.read_bytes()) == expected_digest and state['symbol'] == symbol
             and state['receipt']['key'] == state['result']['key'] == key,
             'NINE_RECOVER_INTENT_IDENTITY')
        guard_existing(store, allow_named_pending=True)
        need(not quarantine_census(store)['integrity_quarantine_records'], 'NINE_EXISTING_INTEGRITY')
        need(type(state['shards']) is dict and len(state['shards']) <= 31,
             'NINE_RECOVER_SHARD_SCOPE')
        for shard in state['shards']:
            need(SHARD.fullmatch(shard), 'NINE_RECOVER_SHARD_SCOPE')
            day = (date.fromisoformat(Path(shard).stem) - date(1970, 1, 1)).days * DAY
            need(start <= day < day + DAY <= end, 'NINE_RECOVER_SHARD_SCOPE')
        detected = native_anomaly.detected_keys(store)
        need(all(other == key or native_anomaly.read_stage(store, other, 'ingestion_complete') is not None
                 for other in detected), 'NINE_RECOVER_OTHER_INCOMPLETE_ANOMALY')
        if under_lock:
            check_recovery_checkout(expected_head)
            load_authority(atlas)
            verify_nine_retained(store, state['receipt']['source_zip_sha256'],
                                 state['receipt']['checksum_sha256'], required=True)

    admit(store.root.is_dir())
    with store.writer(admission=admit):
        if (key in native_anomaly.detected_keys(store)
                and native_anomaly.read_stage(store, key, 'ingestion_complete') is None):
            raw, checksum, observed = native_anomaly.retained(store, key)
            native_anomaly.process(store, raw, checksum, key, observed)
        guard_existing(store)
        snapshot = registry.snapshot(store)
    return snapshot['event_watermark']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('authorize', 'authorize-listing', 'trial', 'continue', 'report', 'backfill', 'recover'))
    parser.add_argument('--preflight-only', action='store_true')
    parser.add_argument('--attest-owner-references', action='store_true')
    parser.add_argument('--attest-owner-listing', action='store_true')
    parser.add_argument('--symbols', nargs='*')
    parser.add_argument('--archive-limit', type=int, default=1)
    parser.add_argument('--recover-symbol', choices=SYMBOLS)
    parser.add_argument('--recover-key')
    parser.add_argument('--recover-intent-sha256')
    parser.add_argument('--recover-expected-head')
    parser.add_argument('--attest-recover', action='store_true')
    args = parser.parse_args()
    operations = None
    try:
        need(sys.platform == 'win32' and Path('E:/').is_dir(), 'E_DRIVE_MISSING')
        atlas = safe(ATLAS)
        need(atlas.resolve(strict=False) == atlas, 'ATLAS_OWNER_PATH_SCOPE')
        operations = NineOperations(safe(atlas / 'reports'), time.sleep)
        if args.mode == 'recover':
            operations.symbol, operations.stage = args.recover_symbol, 'RECOVER'
            need(args.recover_key and not args.preflight_only and not args.symbols
                 and not args.attest_owner_listing and not args.attest_owner_references
                 and args.archive_limit == 1, 'NINE_RECOVER_SCOPE')
            need(args.recover_symbol is not None, 'NINE_RECOVER_SCOPE')
            archive_window(args.recover_key, symbol=args.recover_symbol)
            operations.key = args.recover_key
            watermark = recover(atlas, symbol=args.recover_symbol, key=args.recover_key,
                                expected_digest=args.recover_intent_sha256,
                                expected_head=args.recover_expected_head, confirmed=args.attest_recover)
            print(f'PASS nine recover event_watermark={watermark}')
            return 0
        need(not any((args.recover_symbol, args.recover_key, args.recover_intent_sha256, args.recover_expected_head,
                       args.attest_recover)), 'NINE_RECOVER_SCOPE')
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
        result = execute(atlas, mode=args.mode, symbols=args.symbols, archive_limit=args.archive_limit,
                         operations=operations)
        print(f"{result['status']} nine report")
        if result['status'] == 'STOP':
            return 2
        if result['status'] == 'PARTIAL - NOT FULLY ACQUIRED':
            operations.stage = 'SUMMARY'
            operations.stop(ValueError('NINE_NOT_FULLY_ACQUIRED'), status='PARTIAL')
            return 2
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        if args.mode == 'recover':
            print('NOT_PASS nine recover')
        if operations is None:
            print(f'STOP {nine_evidence.safe_message(exc)}')
        else:
            operations.stop(exc)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
