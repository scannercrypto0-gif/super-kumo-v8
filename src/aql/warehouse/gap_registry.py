"""Sealed coverage metadata for gap-aware warehouse acquisition and research."""

import json
from hashlib import file_digest

from .gap_census import coverage, request_window, scope
from .gap_catalog import KNOWN_PROBLEMS, KNOWN_STORE_NOTES, SECTION_COINS
from .commit import DIGEST, INTENT, atomic_state, read_state
from .source import MAX_ZIP, archive_window
from .storage import canonical, need, seal
from .symbols import DEFAULT_SYMBOL
from aql.holdout import HOLDOUT_START_MS

MINUTE = 60_000
WARNING_BPS = 100
POINTER = 'catalog/gap-registry.current'
SCHEMA = 'aql.warehouse.gap-registry.v1'
PHASES = {'trial', 'backfill', 'continue'}
BTC_CENSUS_SCOPE = (
    'Generated pre-Holdout shard census without an independently pinned persistent ledger. '
    'Raw archive and later shard bytes are outside this verification.'
)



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

def sources(store, index, *, verify):
    records = []
    objects = {}
    for key, receipts in sorted(index.items()):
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
    for candidate in sorted(store.path('quarantine').glob('*.json')):
        path = store.path(f'quarantine/{candidate.name}')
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


def sealed_object(store, section, pin):
    need(isinstance(pin, str) and DIGEST.fullmatch(pin), 'GAP_REGISTRY_EVIDENCE_PIN')
    path = store.path(f'{section}/{pin}.json')
    need(path.stat().st_nlink == 1 and path.stat().st_size <= 64 * 1024 * 1024,
         'GAP_REGISTRY_EVIDENCE_BOUND')
    raw = path.read_bytes()
    need(seal(raw) == pin, 'GAP_REGISTRY_EVIDENCE_HASH_MISMATCH')
    return json.loads(raw)


def required_partitions(listing):
    monthly = [item for item in listing if '/monthly/' in item['key']]
    return {item['key'] for item in listing if '/monthly/' in item['key'] or not any(
        month['start_ms'] <= item['start_ms'] and item['end_ms'] <= month['end_ms']
        for month in monthly)}



def discovery_path(phase):
    need(phase in PHASES, 'GAP_REGISTRY_ACQUISITION_IDENTITY')
    return f'catalog/gap-discovery-{phase}.current'


def checkpoint_discovery(store, phase, listing_pin):
    """Save the actual discovery pin before acquisition or ledger publication."""
    atomic_state(store, discovery_path(phase),
                 dict(symbol=store.symbol, phase=phase, listing_sha256=listing_pin))


def discovery_checkpoint(store, phase):
    checkpoint = read_state(store.path(discovery_path(phase)), 'GAP_REGISTRY_DISCOVERY_CHECKPOINT')
    need(checkpoint.get('symbol') == store.symbol and checkpoint.get('phase') == phase,
         'GAP_REGISTRY_DISCOVERY_CHECKPOINT')
    return checkpoint['listing_sha256']

def acquisition(store, pin, records, *, anomalies=None):
    if pin is None:
        return None
    evidence = sealed_object(store, 'receipts', pin)
    need(evidence['schema'] == 'aql.warehouse.gap-acquisition.v1'
         and evidence['symbol'] == store.symbol
         and evidence['phase'] in PHASES, 'GAP_REGISTRY_ACQUISITION_IDENTITY')
    listing_pin = evidence['listing_sha256']
    need(listing_pin == discovery_checkpoint(store, evidence['phase']),
         'GAP_REGISTRY_DISCOVERY_LISTING_MISMATCH')
    listing = sealed_object(store, 'catalog', listing_pin)
    need(listing['schema'] == 'aql.warehouse.source-listing.v1'
         and isinstance(listing['authority'], dict)
         and 0 < listing['observed_ms'] <= HOLDOUT_START_MS, 'GAP_REGISTRY_LISTING_IDENTITY')
    listing_custody = {}
    if {'listing_source', 'listing_authority_sha256'} & listing.keys():
        from .source import LIST_HOST
        from .authority import LISTING_AUTHORITY

        expected = seal(canonical(LISTING_AUTHORITY))
        need(listing.get('listing_source') == LIST_HOST
             and listing.get('listing_authority_sha256') == expected
             and evidence.get('listing_authority_sha256') == expected, 'GAP_REGISTRY_LISTING_AUTHORITY')
        listing_custody = dict(listing_source=LIST_HOST, listing_authority_sha256=expected)
    else:
        need('listing_authority_sha256' not in evidence, 'GAP_REGISTRY_LISTING_AUTHORITY')
    archives = listing['archives']
    bounds = {}
    for item in archives:
        key = item['key']
        start, end = archive_window(key, symbol=store.symbol)
        need(key not in bounds and (start, end) == (item['start_ms'], item['end_ms'])
             and 0 <= start < end <= listing['observed_ms'], 'GAP_REGISTRY_LISTING_SCOPE')
        bounds[key] = (start, end)
    need(bounds, 'GAP_REGISTRY_LISTING_EMPTY')
    receipts = sorted(row['receipt_sha256'] for row in records)
    required = required_partitions(archives)
    if anomalies is None:
        from .native_anomaly import records as native_records

        anomalies = native_records(store)
    settled = {entry['key'] for entry in anomalies}
    pending = sorted(required - ({row['source'] for row in records} | settled))
    failures = []
    for failure_pin in evidence['failure_sha256s']:
        failure = sealed_object(store, 'quarantine', failure_pin)
        need(failure['key'] in pending, 'GAP_REGISTRY_FAILURE_SCOPE')
        failures.append(failure['key'])
    discovery_pin = evidence['discovery_failure_sha256']
    if discovery_pin is not None:
        event = sealed_object(store, 'receipts', discovery_pin)
        need(event['schema'] == 'aql.warehouse.gap-discovery-failure.v1'
             and event['symbol'] == store.symbol and event['listing_sha256'] == listing_pin,
             'GAP_REGISTRY_DISCOVERY_FAILURE_SCOPE')
    exhausted = not pending and not failures and discovery_pin is None
    need(receipts == evidence['receipt_sha256s']
         and pending == evidence['pending_source_partitions']
         and exhausted == evidence['acquisition_plan_exhausted'],
         'GAP_REGISTRY_EXHAUSTION_MISMATCH')
    obstacle_evidence = {}
    if 'source_obstacles' in evidence:
        from .nine_obstacles import verify

        obstacles = evidence['source_obstacles']
        need(type(obstacles) is dict and obstacles and set(obstacles) <= set(pending),
             'NINE_OBSTACLE_PENDING_SCOPE')
        for key, obstacle in obstacles.items():
            verify(store, obstacle, key=key, listing_pin=listing_pin)
        obstacle_evidence['source_obstacles'] = obstacles
    return dict(evidence_sha256=pin, listing_sha256=listing_pin, phase=evidence['phase'],
                authority_sha256=seal(canonical(listing['authority'])),
                required_source_partitions=sorted(required), pending_source_partitions=pending,
                pending_ranges=[list(bounds[key]) for key in pending], failed_source_partitions=failures,
                failure_sha256s=evidence['failure_sha256s'], discovery_failure_sha256=discovery_pin,
                exhausted=exhausted,
                start_ms=min(left for left, _ in bounds.values()),
                end_ms=max(right for _, right in bounds.values()), **listing_custody, **obstacle_evidence)


def acquire_evidence(store, report, records):
    body = dict(schema='aql.warehouse.gap-acquisition.v1', symbol=store.symbol,
                listing_sha256=report['listing_snapshot_sha256'], phase=report['gap_phase'],
                receipt_sha256s=sorted(row['receipt_sha256'] for row in records),
                pending_source_partitions=report['pending_source_partitions'],
                acquisition_plan_exhausted=report['acquisition_plan_exhausted'],
                discovery_failure_sha256=report.get('discovery_failure_sha256'),
                failure_sha256s=[seal(canonical(failure)) for failure in report['failures']])
    listing = sealed_object(store, 'catalog', body['listing_sha256'])
    if 'listing_authority_sha256' in listing:
        body['listing_authority_sha256'] = listing['listing_authority_sha256']
    if 'source_obstacles' in report:
        body['source_obstacles'] = report['source_obstacles']
    return store.document('receipts', body).stem


def union(ranges):
    merged = []
    for left, right in sorted(ranges):
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def build(store, physical, records, source_sha, proof, incidents, *, scoped_btc=False, anomalies=None):
    if anomalies is None:
        from .native_anomaly import records as native_records

        anomalies = native_records(store)
    parked = {}
    excluded = {}
    for anomaly in anomalies:
        if anomaly['disposition'] == 'ROW_EXCLUDED':
            excluded.update((opened, anomaly) for opened in anomaly['excluded_opens'])
        for incident in anomaly['incidents']:
            for opened in incident.get('unadmitted_opens', []):
                parked[opened] = anomaly
    file_exclusions = [item for item in anomalies if item['disposition'] == 'FILE_EXCLUDED']
    first, last = physical['stored_first_open_ms'], physical['stored_last_open_ms']
    rows = physical['one_minute_rows']
    complete = proof is not None and proof['exhausted']
    if proof is not None:
        start, end = proof['start_ms'], proof['end_ms']
    elif scoped_btc:
        need(rows > 0, 'GAP_REGISTRY_EMPTY')
        start, end = first, last + MINUTE
    else:
        need(records, 'GAP_REGISTRY_EVIDENCE_REQUIRED')
        start = min(row['start_ms'] for row in records)
        end = max(row['end_ms'] for row in records)
    request_window(start, end)
    if rows:
        need(start <= first <= last < end, 'GAP_REGISTRY_WINDOW')
        ranges = list(physical['internal_gaps'])
        if start < first:
            ranges.insert(0, [start, first])
        if last + MINUTE < end:
            ranges.append([last + MINUTE, end])
    else:
        need(not records and (not complete or anomalies), 'GAP_REGISTRY_EMPTY')
        ranges = [[start, end]]
    pending = union(proof['pending_ranges']) if proof else []
    verified = union([(row['start_ms'], row['end_ms']) for row in records]
                     + [tuple(item['period']) for item in file_exclusions])
    anomaly_cuts = {point for opened in parked.keys() | excluded.keys()
                    if opened % MINUTE == 0 for point in (opened, opened + MINUTE)}
    anomaly_cuts.update(point for item in file_exclusions for point in item['period'])
    gaps, sections = [], []
    cursor = start
    for left, right in ranges:
        need(cursor <= left < right <= end and left % MINUTE == right % MINUTE == 0,
             'GAP_REGISTRY_GAP_GRID')
        if cursor < left:
            sections.append(dict(start_ms=cursor, end_ms=left, rows=(left-cursor)//MINUTE,
                                 status='STORED'))
        cuts = sorted({left, right, *(point for span in pending + verified for point in span
                                     if left < point < right),
                       *(point for point in anomaly_cuts if left < point < right)})
        for begin, finish in zip(cuts, cuts[1:]):
            unresolved = (not complete and proof is not None and
                          (any(a <= begin < b for a, b in pending)
                           or not any(a <= begin < b for a, b in verified)))
            gap = dict(start_ms=begin, end_ms=finish,
                       missing_candles=0 if unresolved else (finish-begin)//MINUTE,
                       pending_candles=(finish-begin)//MINUTE if unresolved else 0,
                       sources=gap_sources(begin, finish, records), rows=0,
                       status='ACQUISITION_PENDING' if unresolved else 'MISSING',
                       repair_status=None, fill_source=None)
            anomaly = parked.get(begin) or excluded.get(begin) or next(
                (item for item in file_exclusions if item['period'][0] <= begin < item['period'][1]),
                None)
            if anomaly:
                gap.update(origin=anomaly['origin'], anomaly_id=anomaly['anomaly_id'])
            if begin in parked:
                gap.update(status='ADMIT_BLOCKED_LEGACY_SHARD', missing_candles=0,
                           pending_candles=0, parked_candles=(finish-begin)//MINUTE)
            gaps.append(gap)
            sections.append(gap)
        cursor = right
    if cursor < end:
        sections.append(dict(start_ms=cursor, end_ms=end, rows=(end-cursor)//MINUTE,
                             status='STORED'))
    missing = sum(gap['missing_candles'] for gap in gaps)
    unacquired = sum(gap['pending_candles'] for gap in gaps)
    parked_count = sum(gap.get('parked_candles', 0) for gap in gaps)
    need(sum(section['rows'] for section in sections) == rows
         and rows + missing + unacquired + parked_count == (end-start)//MINUTE,
         'GAP_REGISTRY_ROW_CENSUS')
    classification = [name for name, coins in SECTION_COINS.items() if store.symbol in coins]
    need(classification, 'GAP_REGISTRY_SECTION_REQUIRED')
    status = ('ACQUIRED_WITH_GAPS' if missing else 'ACQUIRED_NO_GAPS') if complete else (
        'OBSERVED_CENSUS' if proof is None else 'PARTIAL' if rows else 'NO_VERIFIED_ROWS')
    if proof and proof.get('source_obstacles'):
        status = 'PARTIAL'
    native_fields = {}
    if anomalies:
        native_fields = dict(native_anomalies=anomalies, parked_candles=parked_count,
                             research_blocked=any(entry['disposition'] == 'NEW_ANOMALY'
                                                  or entry['incidents'] for entry in anomalies))
    return dict(schema=SCHEMA, symbol=store.symbol, section_keys=classification,
                contract_sha256=seal(contract_bytes()), acquisition=proof,
                known_problems=[item for item in KNOWN_PROBLEMS if item['coin'] == store.symbol],
                interval='1m', start_ms=start, end_ms=end, first_open_ms=first, last_open_ms=last,
                rows=rows, missing_candles=missing, pending_candles=unacquired, status=status,
                gap_ratio_bps=missing * 10_000 // ((end-start)//MINUTE),
                warning_threshold_bps=WARNING_BPS, warning=warning(missing, (end-start)//MINUTE),
                shard_inventory_sha256=physical['shard_inventory_sha256'],
                source_inventory_sha256=source_sha, source_archives=records, sections=sections,
                gaps=gaps, incidents=incidents, orders=0, trading_authority='NONE', **native_fields)


def publish(store, report, *, complete=False):
    lock_contract(store)
    shards, index = scope(store)
    records, source_sha = sources(store, index, verify=False)
    pin = acquire_evidence(store, report, records) if 'listing_snapshot_sha256' in report else None
    proof = acquisition(store, pin, records)
    need(not complete or (proof is not None and proof['exhausted']), 'GAP_REGISTRY_EXHAUSTION_MISMATCH')
    ledger = build(store, coverage(store, shards), records, source_sha, proof, recorded_incidents(store))
    raw = canonical(ledger)
    pin = seal(raw)
    store.write_once(f'catalog/{pin}.gap-registry.json', raw)
    lines = [f"{store.symbol} {ledger['status']} | rows={ledger['rows']} | "
             f"missing={ledger['missing_candles']} | {ledger['warning'] or 'ratio below threshold'}",
             f"Registry SHA-256 {pin}", f"Source inventory SHA-256 {ledger['source_inventory_sha256']}"]
    if ledger['rows']:
        lines.append(f"Observed range [{ledger['first_open_ms']}, {ledger['last_open_ms'] + MINUTE})")
    lines += [f"[{gap['start_ms']}, {gap['end_ms']}) {gap['missing_candles']} missing, {gap['pending_candles']} pending "
              f"minutes | {', '.join(gap['sources'])}" for gap in ledger['gaps']]
    for anomaly in ledger.get('native_anomalies', []):
        lines.append(f"{anomaly['disposition']} {anomaly['key']} | {anomaly['anomaly_id']}")
        for item in anomaly['incidents']:
            lines.append(f"{item['status']} {item['shard']}")
    for incident in ledger['incidents']:
        lines.append(f"{incident['status']} {incident['source']} | {incident['reason']}")
    for row in ledger['source_archives']:
        if row['anomaly']:
            lines.append(f"Source anomaly {row['source']} | {row['anomaly']}")
    store.write_once(f'receipts/{pin}.gap-registry.txt', ('\n'.join(lines) + '\n').encode())
    atomic_state(store, POINTER, dict(schema=SCHEMA, sha256=pin,
                                    acquisition_sha256=proof['evidence_sha256'] if proof else None))
    return pin



def record_discovery_failure(store, phase, error):
    previous_listing = (discovery_checkpoint(store, phase)
                        if store.path(discovery_path(phase)).exists() else None)
    event = store.document('receipts', dict(schema='aql.warehouse.gap-discovery-failure.v1',
                           symbol=store.symbol, listing_sha256=previous_listing,
                           error_type=type(error).__name__, orders=0, trading_authority='NONE'))
    if previous_listing is not None:
        listing = sealed_object(store, 'catalog', previous_listing)
        _, index = scope(store)
        pending = sorted(required_partitions(listing['archives']) - index.keys())
        publish(store, dict(listing_snapshot_sha256=previous_listing, gap_phase=phase,
                            acquisition_plan_exhausted=False, pending_source_partitions=pending,
                            failures=[], discovery_failure_sha256=event.stem))

def read_artifact(store, pin):
    need(isinstance(pin, str) and DIGEST.fullmatch(pin), 'GAP_REGISTRY_POINTER_INVALID')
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
    return ledger


def read(store, *, strict_scope=False):
    btc = store.symbol == DEFAULT_SYMBOL
    shards, index = scope(store, allow_later=btc and not strict_scope)
    if btc:
        # Enumerate the owner's actual pre-Holdout shards without publishing
        # into the legacy store or reading raw objects of ambiguous scope.
        records, source_sha = sources(store, index, verify=False)
        ledger = build(store, coverage(store, shards), records, source_sha, None, [],
                       scoped_btc=True)
        need(not store.path(INTENT).exists(), 'GAP_REGISTRY_CHANGED')
        ledger['verification_scope'] = BTC_CENSUS_SCOPE
        return dict(ledger, gap_registry_sha256=seal(canonical(ledger)))
    need(store.path(POINTER).is_file(), 'GAP_REGISTRY_REQUIRED')
    pointer = read_state(store.path(POINTER), 'GAP_REGISTRY_POINTER_HASH_MISMATCH')
    need(pointer.get('schema') == SCHEMA, 'GAP_REGISTRY_POINTER_INVALID')
    pin = pointer.get('sha256')
    ledger = read_artifact(store, pin)
    records, source_sha = sources(store, index, verify=True)
    proof = acquisition(store, pointer.get('acquisition_sha256'), records)
    expected = build(store, coverage(store, shards), records, source_sha, proof, recorded_incidents(store))
    need(ledger == expected, 'GAP_REGISTRY_FACTS_MISMATCH')
    from .registry import snapshot
    snapshot(store)
    need(not store.path(INTENT).exists() and
         read_state(store.path(POINTER), 'GAP_REGISTRY_POINTER_HASH_MISMATCH') == pointer,
         'GAP_REGISTRY_CHANGED')
    return dict(ledger, gap_registry_sha256=pin)



def verify_nine_resume(store):
    """Verify a current ledger or prove it differs only by new sealed ETH anomalies."""
    try:
        return read(store), True
    except ValueError as exc:
        reason = str(exc)
        if store.symbol != 'ETHUSDT' or reason not in {
            'GAP_REGISTRY_EXHAUSTION_MISMATCH', 'GAP_REGISTRY_FACTS_MISMATCH',
            'GAP_REGISTRY_FAILURE_SCOPE',
        }:
            raise

    from .native_anomaly import records as native_records
    from .registry import snapshot

    shards, index = scope(store)
    pointer_path = store.path(POINTER)
    pointer = read_state(pointer_path, 'GAP_REGISTRY_POINTER_HASH_MISMATCH')
    need(pointer.get('schema') == SCHEMA, 'GAP_REGISTRY_POINTER_INVALID')
    pin = pointer['sha256']
    ledger = read_artifact(store, pin)
    need(seal(canonical(ledger)) == pin, 'GAP_REGISTRY_HASH_MISMATCH')
    historical = ledger.get('native_anomalies', [])
    current_anomalies = native_records(store)
    historical_pins = {canonical(row) for row in historical}
    current_pins = {canonical(row) for row in current_anomalies}
    need(historical_pins < current_pins, 'GAP_REGISTRY_FACTS_MISMATCH')
    additions = [row for row in current_anomalies if canonical(row) not in historical_pins]
    added = {row['zip_sha256'] for row in additions}
    historical_records = ledger['source_archives']
    current_records, _ = sources(store, index, verify=True)
    historical_receipts = {row['receipt_sha256'] for row in historical_records}
    retained = [row for row in current_records if row['receipt_sha256'] in historical_receipts]
    need(retained == historical_records and all(
        row['receipt_sha256'] in historical_receipts or row['zip_sha256'] in added
        for row in current_records), 'GAP_REGISTRY_FACTS_MISMATCH')
    source_sha = seal(canonical(retained))
    proof = acquisition(store, pointer.get('acquisition_sha256'), retained, anomalies=historical)
    if reason == 'GAP_REGISTRY_FAILURE_SCOPE':
        # acquisition() verifies the sealed failure objects against historical
        # pending keys. Only newly verified native records can settle them here.
        failures = set(proof['failed_source_partitions']) if proof is not None else set()
        need(failures and failures <= {row['key'] for row in additions}, reason)
    expected = build(store, coverage(store, shards), retained, source_sha, proof,
                     recorded_incidents(store), anomalies=historical)
    need(ledger == expected, 'GAP_REGISTRY_FACTS_MISMATCH')
    snapshot(store)
    need(not store.path(INTENT).exists()
         and read_state(pointer_path, 'GAP_REGISTRY_POINTER_HASH_MISMATCH') == pointer,
         'GAP_REGISTRY_CHANGED')
    return dict(ledger, gap_registry_sha256=pin), False



def require_contiguous(store, start, end, *, strict_scope=False):
    request_window(start, end)
    ledger = read(store, strict_scope=strict_scope)
    result = window(ledger, start, end)
    need(not result['gaps'], f"SOURCE_GAP_REGISTERED {result['gaps']} {result['warning'] or ''}")
    return result


def historical_trial(store, pin):
    """Reconstruct a trial from its immutable publisher bytes after later runs."""
    from .engine import parse_archive
    from .native_anomaly import records as native_records

    _, index = scope(store)
    ledger = read_artifact(store, pin)
    trial_anomalies = ledger.get('native_anomalies', [])
    current_anomalies = {canonical(anomaly) for anomaly in native_records(store)}
    need(all(canonical(anomaly) in current_anomalies for anomaly in trial_anomalies),
         'GAP_REGISTRY_STALE_TRIAL')
    current, _ = sources(store, index, verify=True)
    catalog = {row['receipt_sha256']: row for row in current}
    records = ledger['source_archives']
    current_incidents = {item['evidence_sha256']: item for item in recorded_incidents(store)}
    incidents = ledger['incidents']
    need(records and all(catalog.get(row['receipt_sha256']) == row for row in records)
         and all(current_incidents.get(item['evidence_sha256']) == item for item in incidents),
         'GAP_REGISTRY_STALE_TRIAL')
    source_sha = seal(canonical(records))
    proof = acquisition(store, (ledger['acquisition'] or {}).get('evidence_sha256'), records,
                        anomalies=trial_anomalies)
    need(proof is not None and proof['phase'] == 'trial' and not proof['failed_source_partitions'],
         'GAP_REGISTRY_TRIAL_PROOF_REQUIRED')
    opens = set()
    for row in records:
        raw = store.path(f"raw/{row['zip_sha256']}.zip").read_bytes()
        check = store.path(f"raw/{row['checksum_sha256']}.CHECKSUM").read_bytes()
        candles, _ = parse_archive(raw, check, row['source'], row['end_ms'], symbol=store.symbol)
        opens.update(candle['open_ms'] for candle in candles)
    times = sorted(opens)
    physical = dict(stored_first_open_ms=times[0], stored_last_open_ms=times[-1],
                    one_minute_rows=len(times),
                    internal_gaps=[[left+MINUTE, right] for left, right in zip(times, times[1:])
                                   if left + MINUTE < right],
                    shard_inventory_sha256=ledger['shard_inventory_sha256'])
    need(ledger == build(store, physical, records, source_sha, proof, incidents,
                         anomalies=trial_anomalies),
         'GAP_REGISTRY_FACTS_MISMATCH')
    return dict(ledger, gap_registry_sha256=pin)

def window(ledger, start, end):
    request_window(start, end)
    need(ledger['start_ms'] <= start < end <= ledger['end_ms'],
         'GAP_REGISTRY_WINDOW_UNVERIFIED')
    need(not any(start < item['period'][1] and item['period'][0] < end
                 and (item['disposition'] == 'NEW_ANOMALY' or item['incidents'])
                 for item in ledger.get('native_anomalies', [])),
         'NATIVE_ANOMALY_RESEARCH_BLOCKED')
    gaps = []
    for gap in ledger['gaps']:
        left, right = max(start, gap['start_ms']), min(end, gap['end_ms'])
        if left < right:
            count = (right-left)//MINUTE
            pending = gap['status'] == 'ACQUISITION_PENDING'
            gaps.append(dict(gap, start_ms=left, end_ms=right,
                             missing_candles=0 if pending else count,
                             pending_candles=count if pending else 0))
    missing = sum(gap['missing_candles'] for gap in gaps)
    return dict(start_ms=start, end_ms=end, gaps=gaps, missing_candles=missing,
                pending_candles=sum(gap['pending_candles'] for gap in gaps),
                gap_ratio_bps=missing * 10_000 // ((end-start)//MINUTE),
                warning_threshold_bps=WARNING_BPS, warning=warning(missing, (end-start)//MINUTE),
                gap_registry_sha256=ledger['gap_registry_sha256'])
