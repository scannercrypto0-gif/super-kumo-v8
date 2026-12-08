"""Pinned Binance time-defect census and restartable archive dispositions."""
from collections import defaultdict
import json
import re
from pathlib import Path

from .engine import DAY, _parse_archive
from .source import HOST, MAX_ZIP, archive_window
from .storage import canonical, need, seal
from aql.holdout import HOLDOUT_START_MS

POLICY = 'AQL-BINANCE-NATIVE-ANOMALY-v1'
CATALOG = Path(__file__).resolve().parents[3] / 'docs/research/anomaly-catalog-v1.json'
CATALOG_SHA256 = '9ec95f665aa2aa6518a88a320913f4035745a7f5122a02f1437d00d174d18d66'


def catalog():
    with CATALOG.open('rb') as stream:
        raw = stream.read(32 * 1024)
    need(seal(raw.replace(b'\r\n', b'\n')) == CATALOG_SHA256, 'NATIVE_ANOMALY_CATALOG_PIN')
    entries = json.loads(raw)
    by_key = {entry['key']: entry for entry in entries}
    need(len(entries) == len(by_key) == 28, 'NATIVE_ANOMALY_CATALOG_CENSUS')
    return by_key


def inspect(raw, checksum, key, *, symbol, source_url, observed_ms):
    """Return original validated rows and the reproducible anomaly facts, if any."""
    need(source_url == HOST + key, 'NATIVE_ANOMALY_SOURCE_URL')
    start, end = archive_window(key, symbol=symbol)
    need(end <= HOLDOUT_START_MS, 'NATIVE_ANOMALY_HOLDOUT')
    rows, metadata, failed = _parse_archive(raw, checksum, key, observed_ms,
                                            symbol=symbol, census_time_defects=True)
    expected = catalog().get(key)
    if not failed:
        need(expected is None, 'NATIVE_ANOMALY_CATALOG_MISMATCH')
        return rows, metadata, None
    count = len(rows) + len(failed)
    disposition = ('ROW_EXCLUDED' if len(failed) * 100 <= count else 'FILE_EXCLUDED')
    failing_list = ''.join(f'{opened},{predicates}\n' for opened, predicates in failed)
    facts = dict(key=key, zip_sha256=seal(raw), checksum_object_sha256=seal(checksum),
                 csv_sha256=metadata['member_sha256'], rows=count, failed_rows=len(failed),
                 close_failures=sum('close' in flags for _, flags in failed),
                 offgrid_failures=sum('offgrid' in flags for _, flags in failed),
                 failing_list_sha256=seal(failing_list.encode('utf-8')),
                 first_fail=failed[0][0], last_fail=failed[-1][0], disposition=disposition)
    if expected is not None:
        need(expected == facts, 'NATIVE_ANOMALY_CATALOG_MISMATCH')
    else:
        facts['disposition'] = 'NEW_ANOMALY'
    excluded = ([opened for opened, _ in failed] if facts['disposition'] == 'ROW_EXCLUDED'
                else [opened for opened, _ in failed] + [row['open_ms'] for row in rows])
    if facts['disposition'] != 'ROW_EXCLUDED':
        rows = []
    facts.update(symbol=symbol, period=[start, end], origin='BINANCE_PUBLISHER',
                 source_url=source_url, policy=POLICY, detected_at=observed_ms,
                 excluded_opens=sorted(excluded))
    return rows, metadata, facts


def monthly_substitution(item, known_months, symbol):
    if '/daily/' not in item['key']:
        return False
    for key in known_months:
        if key.startswith(f'data/spot/monthly/klines/{symbol}/1m/'):
            start, end = archive_window(key, symbol=symbol)
            if start <= item['start_ms'] < end:
                return True
    return False


def detected_keys(warehouse):
    keys = []
    for candidate in sorted(warehouse.path('catalog').glob('*.native-detected.json')):
        path = warehouse.path(f'catalog/{candidate.name}')
        need(path.is_file() and path.stat().st_nlink == 1
             and 0 < path.stat().st_size <= 8 * 1024 * 1024, 'NATIVE_ANOMALY_STAGE_BOUND')
        key = json.loads(path.read_bytes())['key']
        need(path == warehouse.path(stage_path(key, 'detected')), 'NATIVE_ANOMALY_STAGE_INVALID')
        need(archive_window(key, symbol=warehouse.symbol)[1] <= HOLDOUT_START_MS,
             'NATIVE_ANOMALY_HOLDOUT')
        keys.append(key)
    return keys


def plan_admission(warehouse, *, anomaly_id, key, valid_rows, excluded_opens):
    """Return rows eligible for insertion and records for legacy collisions.

    If a missing valid row targets an existing shard, park all missing valid
    rows of this archive. The caller must persist the records before continuing.
    """
    valid_by_day = defaultdict(list)
    excluded_by_day = defaultdict(set)
    for row in valid_rows:
        valid_by_day[row['open_ms'] // DAY * DAY].append(row)
    for opened in excluded_opens:
        excluded_by_day[opened // DAY * DAY].add(opened)

    identity = dict(anomaly_id=anomaly_id, key=key, origin='BINANCE_PUBLISHER')
    eligible = []
    legacy = []
    blocked = []
    for day in sorted(valid_by_day.keys() | excluded_by_day.keys()):
        shard = warehouse._shard_name(day)
        if not warehouse.path(shard).exists():
            eligible.extend(valid_by_day[day])
            continue
        existing = {row['open_ms']: row for row in warehouse._existing(day)}
        for opened in sorted(excluded_by_day[day] & existing.keys()):
            legacy.append(dict(identity, status='LEGACY_ROW_CONFLICT', open_ms=opened,
                               shard=shard))
        parked = []
        for row in valid_by_day[day]:
            opened = row['open_ms']
            if opened not in existing:
                parked.append(opened)
                continue
            original = existing[opened]
            need(all(original[field] == row[field] for field in
                     ('constituent_sha256', 'o', 'h', 'l', 'c', 'v')), 'SOURCE_BAR_CONFLICT')
        if parked:
            blocked.append(dict(identity, status='ADMIT_BLOCKED_LEGACY_SHARD',
                                shard=shard, unadmitted_opens=parked))
    if blocked:
        blocked[0]['unadmitted_opens'] = sorted(
            blocked[0]['unadmitted_opens'] + [row['open_ms'] for row in eligible]
        )
        eligible = []
    return eligible, [*legacy, *blocked]


STAGES = ('detected', 'registered', 'disposition_committed', 'ingestion_complete')


def stage_path(key, stage):
    return f'catalog/{seal(key.encode("utf-8"))}.native-{stage}.json'


def retained(warehouse, key):
    path = warehouse.path(stage_path(key, 'detected'))
    if not path.exists():
        return None
    stage = read_stage(warehouse, key, 'detected')
    pins = (stage['zip_sha256'], stage['checksum_object_sha256'])
    need(all(re.fullmatch('[0-9a-f]{64}', pin) for pin in pins), 'NATIVE_ANOMALY_OBJECT_PIN')
    paths = [warehouse.path(f'raw/{pin}.{suffix}') for pin, suffix in
             zip(pins, ('zip', 'CHECKSUM'), strict=True)]
    for path, cap in zip(paths, (MAX_ZIP, 512), strict=True):
        need(path.is_file() and path.stat().st_nlink == 1
             and 0 < path.stat().st_size <= cap, 'NATIVE_ANOMALY_OBJECT_BOUND')
    return paths[0].read_bytes(), paths[1].read_bytes(), stage['detected_at']


def read_stage(warehouse, key, stage):
    path = warehouse.path(stage_path(key, stage))
    if not path.exists():
        return None
    need(path.is_file() and path.stat().st_nlink == 1
         and 0 < path.stat().st_size <= 8 * 1024 * 1024, 'NATIVE_ANOMALY_STAGE_BOUND')
    raw = path.read_bytes()
    document = json.loads(raw)
    need(canonical(document) == raw and document.get('key') == key,
         'NATIVE_ANOMALY_STAGE_INVALID')
    return document


def advance(warehouse, key, stage, document):
    need(warehouse.locked, 'WRITER_LOCK_REQUIRED')
    position = STAGES.index(stage)
    existing = [warehouse.path(stage_path(key, prior)).exists() for prior in STAGES]
    need(all(existing[:position]) and (existing[position] or not any(existing[position+1:])),
         'NATIVE_ANOMALY_STAGE_ORDER')
    warehouse.write_once(stage_path(key, stage), canonical(document))


def verify_registered(warehouse, raw, checksum, key, observed_ms):
    rows, metadata, facts = inspect(raw, checksum, key, symbol=warehouse.symbol,
                                    source_url=HOST + key, observed_ms=observed_ms)
    need(facts is not None and read_stage(warehouse, key, 'detected') == facts,
         'NATIVE_ANOMALY_REDERIVATION_MISMATCH')
    pin = seal(canonical(facts))
    expected = dict(key=key, anomaly_id=pin)
    manifest = warehouse.path(f'catalog/{pin}.native-anomaly.json')
    encoded = canonical(facts)
    need(read_stage(warehouse, key, 'registered') == expected
         and manifest.is_file() and manifest.stat().st_nlink == 1
         and manifest.stat().st_size == len(encoded) and manifest.read_bytes() == encoded,
         'NATIVE_ANOMALY_REGISTRATION_MISMATCH')
    return rows, metadata, facts, expected


def receipt_rows(warehouse, raw, checksum, receipt):
    rows, metadata, facts, identity = verify_registered(
        warehouse, raw, checksum, receipt['key'], receipt['observed_ms'])
    document = read_stage(warehouse, receipt['key'], 'disposition_committed')
    need(document is not None and all(document.get(k) == v for k, v in identity.items())
         and facts['disposition'] == 'ROW_EXCLUDED' and not any(
             item['status'] == 'ADMIT_BLOCKED_LEGACY_SHARD' for item in document['incidents'])
         and receipt.get('native_anomaly_id') == identity['anomaly_id'],
         'NATIVE_ANOMALY_UNAUTHORIZED_INGESTION')
    return rows, metadata


def process(warehouse, raw, checksum, key, observed_ms):
    """Advance the native anomaly transaction, returning None for a clean ZIP."""

    rows, _, facts = inspect(raw, checksum, key, symbol=warehouse.symbol,
                              source_url=HOST + key, observed_ms=observed_ms)
    if facts is None:
        need(not warehouse.path(stage_path(key, 'detected')).exists(),
             'NATIVE_ANOMALY_REDERIVATION_MISMATCH')
        return None
    warehouse.write_once(f"raw/{facts['zip_sha256']}.zip", raw)
    warehouse.write_once(f"raw/{facts['checksum_object_sha256']}.CHECKSUM", checksum)
    advance(warehouse, key, 'detected', facts)
    pin = seal(canonical(facts))
    warehouse.write_once(f'catalog/{pin}.native-anomaly.json', canonical(facts))
    identity = dict(key=key, anomaly_id=pin)
    advance(warehouse, key, 'registered', identity)
    disposition = read_stage(warehouse, key, 'disposition_committed')
    receipt_path = warehouse.path(f"catalog/{facts['zip_sha256']}.json")
    if not receipt_path.exists():
        eligible, incidents = plan_admission(warehouse, anomaly_id=pin, key=key,
                                             valid_rows=rows, excluded_opens=facts['excluded_opens'])
        if facts['disposition'] == 'ROW_EXCLUDED' and not eligible and rows and not any(
                item['status'] == 'ADMIT_BLOCKED_LEGACY_SHARD' for item in incidents):
            # All valid rows were already present and verified. A source receipt
            # can still be published without changing any shard.
            eligible = rows
        advance(warehouse, key, 'disposition_committed',
                dict(identity, disposition=facts['disposition'], incidents=incidents))
        if eligible:
            warehouse._import_archive(raw, checksum, key, observed_ms=observed_ms,
                                      native_anomaly_id=pin)
    else:
        receipt = json.loads(receipt_path.read_bytes())
        receipt_rows(warehouse, raw, checksum, receipt)
        need(disposition is not None, 'NATIVE_ANOMALY_STAGE_ORDER')
    advance(warehouse, key, 'ingestion_complete',
            dict(identity, receipt_sha256=json.loads(receipt_path.read_bytes())['receipt_sha256']
                 if receipt_path.exists() else None))
    return dict(identity, status='NATIVE_ANOMALY_DOCUMENTED', source_sha256=facts['zip_sha256'],
                disposition=facts['disposition'])


def records(warehouse, *, keys=None):
    """Re-derive completed incident facts before using them as report evidence."""

    detected = detected_keys(warehouse)
    if keys is not None:
        selected = set(keys)
        need(selected <= set(detected), 'NATIVE_ANOMALY_UNKNOWN_KEY')
        detected = [key for key in detected if key in selected]
    records = []
    for key in detected:
        raw, checksum, observed_ms = retained(warehouse, key)
        rows, _, facts, identity = verify_registered(warehouse, raw, checksum, key, observed_ms)
        complete = read_stage(warehouse, key, 'ingestion_complete')
        disposition = read_stage(warehouse, key, 'disposition_committed')
        need(complete is not None and disposition is not None and
             all(record.get(k) == v for record in (complete, disposition)
                 for k, v in identity.items()), 'NATIVE_ANOMALY_INCOMPLETE')
        need(disposition['disposition'] == facts['disposition']
             and identity['anomaly_id'] == seal(canonical(facts)),
             'NATIVE_ANOMALY_DISPOSITION_MISMATCH')
        _, incidents = plan_admission(
            warehouse, anomaly_id=identity['anomaly_id'], key=key, valid_rows=rows,
            excluded_opens=facts['excluded_opens'])
        need(incidents == disposition['incidents'], 'NATIVE_ANOMALY_DISPOSITION_MISMATCH')
        path = warehouse.path(f"catalog/{facts['zip_sha256']}.json")
        if path.exists():
            receipt = json.loads(path.read_bytes())
            need(receipt['receipt_sha256'] == complete['receipt_sha256'],
                 'NATIVE_ANOMALY_COMPLETION_MISMATCH')
            receipt_rows(warehouse, raw, checksum, receipt)
        else:
            need(complete['receipt_sha256'] is None and (
                not rows or any(item['status'] == 'ADMIT_BLOCKED_LEGACY_SHARD' for item in incidents)),
                 'NATIVE_ANOMALY_COMPLETION_MISMATCH')
        records.append(dict(facts, anomaly_id=identity['anomaly_id'], incidents=incidents))
    return records


def missing_ranges(physical_gaps, anomalies):
    """A missing-minute report excludes provably parked original rows."""
    parked = sorted({opened for entry in anomalies for incident in entry['incidents']
                     for opened in incident.get('unadmitted_opens', [])})
    if not parked:
        return physical_gaps
    from bisect import bisect_left
    from .engine import MINUTE

    missing = []
    for start, end in physical_gaps:
        cursor = start
        for opened in parked[bisect_left(parked, start):bisect_left(parked, end)]:
            if cursor < opened:
                missing.append([cursor, opened])
            cursor = opened + MINUTE
        if cursor < end:
            missing.append([cursor, end])
    return missing


ETH_DECEMBER_KEY = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2017-12.zip'

# Coordinator B2 real-byte evidence. B1 CSV identity and failure census are
# loaded separately from the sealed catalog and never redefined here.
_ETH_DECEMBER_B2 = dict(
    excluded_opens_count=44564,
    excluded_first=1512086400000,
    excluded_last=1514764740000,
    excluded_opens_json_sha256='c7e108ecd23a3238b82ac1d48f1ad5f2d3e4e83e0143c85d50377e424257a0cd',
    source_open_time_gaps=[[1513591280810, 1513592040000], [1513600200000, 1513604040000]],
)


def eth_december_evidence(warehouse, observed_ms):
    """Verify retained originals read-only against B1 and coordinator B2."""
    from .diagnose import diagnose_archive

    key = ETH_DECEMBER_KEY
    pins = catalog()[key]
    need(warehouse.symbol == 'ETHUSDT' and pins['disposition'] == 'FILE_EXCLUDED',
         'ETH_DECEMBER_SCOPE')
    paths = (warehouse.path(f"raw/{pins['zip_sha256']}.zip"),
             warehouse.path(f"raw/{pins['checksum_object_sha256']}.CHECKSUM"))
    for path, limit in zip(paths, (MAX_ZIP, 512), strict=True):
        need(path.is_file() and path.stat().st_nlink == 1
             and 0 < path.stat().st_size <= limit, 'ETH_DECEMBER_RETAINED_BOUND')
    raw, checksum = (path.read_bytes() for path in paths)
    need(seal(raw) == pins['zip_sha256'] and seal(checksum) == pins['checksum_object_sha256'],
         'ETH_DECEMBER_RETAINED_DIGEST')
    rows, _, facts = inspect(raw, checksum, key, symbol=warehouse.symbol,
                              source_url=HOST + key, observed_ms=observed_ms)
    need(not rows and facts is not None and
         all(facts.get(field) == value for field, value in pins.items()),
         'ETH_DECEMBER_NATIVE_FACTS')
    diagnostic = diagnose_archive(raw, checksum, key, symbol=warehouse.symbol, observed_ms=observed_ms)
    need(diagnostic.get('validator_error') == 'NATIVE_TIME_OR_MARKET_FIELDS',
         'ETH_DECEMBER_NATIVE_DIAGNOSTIC')
    excluded = facts['excluded_opens']
    need(excluded and len(excluded) == pins['rows'], 'ETH_DECEMBER_EXCLUSION_COUNT')
    b2 = dict(excluded_opens_count=len(excluded), excluded_first=excluded[0],
              excluded_last=excluded[-1], excluded_opens_json_sha256=seal(canonical(excluded)),
              source_open_time_gaps=diagnostic['source_open_time_gaps'])
    need(b2 == _ETH_DECEMBER_B2, 'ETH_DECEMBER_COORDINATOR_FACTS')
    start, end = archive_window(key, symbol=warehouse.symbol)
    need(facts['period'] == [start, end], 'ETH_DECEMBER_PERIOD')
    diagnostic_pin = seal(canonical(dict(pins, **b2, period=[start, end])))
    return dict(pins, **b2, period=[start, end], documented_gap_ranges=[[start, end]],
                diagnostic_facts_sha256=diagnostic_pin,
                missing_minutes=(end - start) // 60000, symbol='ETHUSDT',
                source_classification='BINANCE_PUBLISHER_NATIVE_TIMESTAMP_DEFECT',
                diagnostic_policy=POLICY, diagnostic_policy_version=1,
                owner_decision_date='2026-12-07',
                owner_decision_ref='AQL-ETH-2017-12-DOCUMENTED-ANOMALY-001',
                data_modified=False, gaps_silently_filled=False,
                gap_filling_status='POSTPONED_UNTIL_ACTUAL_OPERATION'), diagnostic
