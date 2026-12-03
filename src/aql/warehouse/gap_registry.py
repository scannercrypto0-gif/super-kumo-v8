"""Sealed coverage metadata for gap-aware warehouse acquisition and research."""

import json
from hashlib import file_digest

from .gap_catalog import KNOWN_PROBLEMS, KNOWN_STORE_NOTES, SECTION_COINS
from .commit import DIGEST, INTENT, atomic_state, read_state
from .source import MAX_ZIP, archive_window
from .storage import canonical, need, seal
from tools.atlas_holdout import HOLDOUT_START_MS

MINUTE = 60_000
WARNING_BPS = 100
POINTER = 'catalog/gap-registry.current'
SCHEMA = 'aql.warehouse.gap-registry.v1'



def contract_bytes():
    return canonical(dict(schema='aql.warehouse.gap-contract.v1', section_coins=SECTION_COINS,
                          known_problems=KNOWN_PROBLEMS, known_store_notes=KNOWN_STORE_NOTES,
                          repair_status=None, fill_source=None,
                          holdout_start_ms=HOLDOUT_START_MS, warning_threshold_bps=WARNING_BPS))


def lock_contract(store):
    raw = contract_bytes()
    pin = seal(raw)
    store.write_once(f'catalog/{pin}.gap-contract.json', raw)
    return pin

def sources(store, *, verify):
    from .runner import catalog_index

    need(not store.path(INTENT).exists(), 'GAP_REGISTRY_PENDING_COMMIT')
    records = []
    objects = {}
    for key, receipts in sorted(catalog_index(store).items()):
        start, end = archive_window(key, symbol=store.symbol)
        need(end <= HOLDOUT_START_MS, 'GAP_REGISTRY_HOLDOUT')
        for receipt in sorted(receipts, key=lambda row: row['receipt_sha256']):
            zip_sha = receipt['source_zip_sha256']
            check_sha = receipt['checksum_sha256']
            derivation = receipt.get('derivation') or {}
            records.append(dict(source=key, start_ms=start, end_ms=end,
                                rows=receipt['rows'], receipt_sha256=receipt['receipt_sha256'],
                                stored_start_ms=receipt['first_open_ms'],
                                stored_end_ms=receipt['last_open_ms'] + MINUTE,
                                zip_sha256=zip_sha, checksum_sha256=check_sha,
                                anomaly=derivation.get('transform'),
                                publisher_zip_sha256=derivation.get('original_zip_sha256', zip_sha),
                                publisher_checksum_sha256=derivation.get('original_checksum_sha256', check_sha)))
            row = records[-1]
            for name, suffix, limit in (('zip_sha256', 'zip', MAX_ZIP),
                                             ('checksum_sha256', 'CHECKSUM', 512),
                                             ('publisher_zip_sha256', 'zip', MAX_ZIP),
                                             ('publisher_checksum_sha256', 'CHECKSUM', 512)):
                pin = row[name]
                need(isinstance(pin, str) and DIGEST.fullmatch(pin), 'GAP_REGISTRY_SOURCE_PIN')
                objects[(pin, suffix)] = limit
    if verify:
        for (pin, suffix), limit in sorted(objects.items()):
            path = store.path(f'raw/{pin}.{suffix}')
            info = path.stat()
            need(info.st_nlink == 1 and 0 < info.st_size <= limit, 'GAP_REGISTRY_RAW_BOUND')
            with path.open('rb') as stream:
                need(file_digest(stream, 'sha256').hexdigest() == pin, 'GAP_REGISTRY_RAW_HASH_MISMATCH')
    return records, seal(canonical(records))



def recorded_incidents(store):
    incidents = []
    for path in sorted(store.path('quarantine').glob('*.json')):
        need(path.stat().st_nlink == 1 and path.stat().st_size <= 8 * 1024 * 1024,
             'GAP_REGISTRY_INCIDENT_BOUND')
        raw = path.read_bytes()
        need(seal(raw) == path.stem, 'GAP_REGISTRY_INCIDENT_HASH_MISMATCH')
        item = json.loads(raw)
        key = item.get('key') or item.get('source_key')
        bounds = archive_window(key, symbol=store.symbol) if key else (None, None)
        need(bounds[1] is None or bounds[1] <= HOLDOUT_START_MS, 'GAP_REGISTRY_HOLDOUT')
        incidents.append(dict(evidence_sha256=path.stem, source=key, start_ms=bounds[0],
                              end_ms=bounds[1], reason=item.get('reason') or item.get('validator_error'),
                              status='QUARANTINED', repair_status=None, fill_source=None))
    return incidents

def warning(missing, total):
    return 'WARNING_GAP_RATIO' if missing and missing * 10_000 >= total * WARNING_BPS else None


def gap_sources(start, end, records):
    return sorted({row['source'] for row in records
                   if row['start_ms'] < end and start < row['end_ms']}) or ['NO_COMMITTED_SOURCE']


def build(store, report, *, complete):
    records, source_sha = sources(store, verify=False)
    first, last = report['stored_first_open_ms'], report['stored_last_open_ms']
    rows = report['one_minute_rows']
    if complete or not records:
        start = report['source_listing_first_ms']
        end = report['source_listing_last_complete_end_ms']
    else:
        start = min(row['start_ms'] for row in records)
        end = max(row['end_ms'] for row in records)
    need(0 <= start < end <= HOLDOUT_START_MS and start % MINUTE == end % MINUTE == 0,
         'GAP_REGISTRY_WINDOW')
    if rows:
        need(first is not None and last is not None and start <= first <= last < end,
             'GAP_REGISTRY_WINDOW')
        ranges = list(report['internal_gaps'])
        if start < first:
            ranges.insert(0, [start, first])
        if last + MINUTE < end:
            ranges.append([last + MINUTE, end])
    else:
        need(not records and first is None and last is None and not complete, 'GAP_REGISTRY_EMPTY')
        ranges = [[start, end]]
    gaps, sections = [], []
    cursor = start
    for left, right in ranges:
        need(cursor <= left < right <= end and left % MINUTE == right % MINUTE == 0,
             'GAP_REGISTRY_GAP_GRID')
        if cursor < left:
            sections.append(dict(start_ms=cursor, end_ms=left, rows=(left-cursor)//MINUTE,
                                 status='STORED'))
        gap = dict(start_ms=left, end_ms=right, missing_candles=(right-left)//MINUTE,
                   sources=gap_sources(left, right, records), status='MISSING',
                   repair_status=None, fill_source=None)
        gaps.append(gap)
        sections.append(dict(gap, rows=0))
        cursor = right
    if cursor < end:
        sections.append(dict(start_ms=cursor, end_ms=end, rows=(end-cursor)//MINUTE,
                             status='STORED'))
    need(sum(section['rows'] for section in sections) == rows, 'GAP_REGISTRY_ROW_CENSUS')
    missing = sum(gap['missing_candles'] for gap in gaps)
    classification = [name for name, coins in SECTION_COINS.items() if store.symbol in coins]
    need(classification, 'GAP_REGISTRY_SECTION_REQUIRED')
    return dict(schema=SCHEMA, symbol=store.symbol, section_keys=classification,
                contract_sha256=seal(contract_bytes()),
                known_problems=[item for item in KNOWN_PROBLEMS if item['coin'] == store.symbol],
                interval='1m', start_ms=start, end_ms=end,
                first_open_ms=first, last_open_ms=last, rows=rows, missing_candles=missing,
                status=(('ACQUIRED_WITH_GAPS' if gaps else 'ACQUIRED_NO_GAPS') if complete
                        else 'PARTIAL' if rows else 'NO_VERIFIED_ROWS'),
                gap_ratio_bps=missing * 10_000 // ((end-start)//MINUTE),
                warning_threshold_bps=WARNING_BPS, warning=warning(missing, (end-start)//MINUTE),
                source_inventory_sha256=source_sha, source_archives=records, sections=sections,
                gaps=gaps, incidents=recorded_incidents(store), orders=0, trading_authority='NONE')


def publish(store, report, *, complete):
    lock_contract(store)
    ledger = build(store, report, complete=complete)
    raw = canonical(ledger)
    pin = seal(raw)
    store.write_once(f'catalog/{pin}.gap-registry.json', raw)
    lines = [f"{store.symbol} {ledger['status']} | rows={ledger['rows']} | "
             f"missing={ledger['missing_candles']} | {ledger['warning'] or 'ratio below threshold'}",
             f"Registry SHA-256 {pin}", f"Source inventory SHA-256 {ledger['source_inventory_sha256']}"]
    if ledger['rows']:
        lines.append(f"Observed range [{ledger['first_open_ms']}, {ledger['last_open_ms'] + MINUTE})")
    lines += [f"[{gap['start_ms']}, {gap['end_ms']}) {gap['missing_candles']} missing "
              f"minutes | {', '.join(gap['sources'])}" for gap in ledger['gaps']]
    for incident in ledger['incidents']:
        lines.append(f"{incident['status']} {incident['source']} | {incident['reason']}")
    for row in ledger['source_archives']:
        if row['anomaly']:
            lines.append(f"Source anomaly {row['source']} | {row['anomaly']}")
    store.write_once(f'receipts/{pin}.gap-registry.txt', ('\n'.join(lines) + '\n').encode())
    atomic_state(store, POINTER, dict(schema=SCHEMA, sha256=pin))
    return pin


def read(store):
    need(not store.path(INTENT).exists(), 'GAP_REGISTRY_PENDING_COMMIT')
    need(not any(store.path('quarantine').glob('*.zip')), 'GAP_REGISTRY_UNDATED_QUARANTINE')
    need(store.path(POINTER).is_file(), 'GAP_REGISTRY_REQUIRED')
    pointer = read_state(store.path(POINTER), 'GAP_REGISTRY_POINTER_HASH_MISMATCH')
    pin = pointer.get('sha256')
    need(pointer.get('schema') == SCHEMA and isinstance(pin, str) and DIGEST.fullmatch(pin),
         'GAP_REGISTRY_POINTER_INVALID')
    path = store.path(f'catalog/{pin}.gap-registry.json')
    need(path.stat().st_nlink == 1 and path.stat().st_size <= 64 * 1024 * 1024,
         'GAP_REGISTRY_ARTIFACT_BOUND')
    raw = path.read_bytes()
    need(seal(raw) == pin, 'GAP_REGISTRY_HASH_MISMATCH')
    ledger = json.loads(raw)
    need(ledger['schema'] == SCHEMA and ledger['symbol'] == store.symbol, 'GAP_REGISTRY_IDENTITY')
    contract_pin = seal(contract_bytes())
    need(ledger['contract_sha256'] == contract_pin and
         store.path(f'catalog/{contract_pin}.gap-contract.json').read_bytes() == contract_bytes(),
         'GAP_REGISTRY_SECTION_CATALOG_CHANGED')
    records, source_sha = sources(store, verify=True)
    need(ledger['source_inventory_sha256'] == source_sha and ledger['source_archives'] == records
         and ledger['incidents'] == recorded_incidents(store),
         'GAP_REGISTRY_STALE')
    need(not store.path(INTENT).exists() and
         read_state(store.path(POINTER), 'GAP_REGISTRY_POINTER_HASH_MISMATCH') == pointer,
         'GAP_REGISTRY_CHANGED')
    return dict(ledger, gap_registry_sha256=pin)


def window(ledger, start, end):
    need(type(start) is int and type(end) is int and start % MINUTE == end % MINUTE == 0
         and ledger['start_ms'] <= start < end <= min(ledger['end_ms'], HOLDOUT_START_MS),
         'GAP_REGISTRY_WINDOW_UNVERIFIED')
    gaps = []
    for gap in ledger['gaps']:
        left, right = max(start, gap['start_ms']), min(end, gap['end_ms'])
        if left < right:
            gaps.append(dict(gap, start_ms=left, end_ms=right, missing_candles=(right-left)//MINUTE))
    missing = sum(gap['missing_candles'] for gap in gaps)
    return dict(start_ms=start, end_ms=end, gaps=gaps, missing_candles=missing,
                gap_ratio_bps=missing * 10_000 // ((end-start)//MINUTE),
                warning_threshold_bps=WARNING_BPS, warning=warning(missing, (end-start)//MINUTE),
                gap_registry_sha256=ledger['gap_registry_sha256'])
