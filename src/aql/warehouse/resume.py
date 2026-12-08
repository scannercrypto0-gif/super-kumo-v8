"""Per-symbol checkpoints derived from committed source receipts."""

import json
import os
import re
from contextlib import contextmanager
from http.client import IncompleteRead
from pathlib import Path
from tempfile import NamedTemporaryFile

from .commit import INTENT, atomic_state, read_state, remove_scratch, state_bytes
from .source import VisionHTTP, archive_window, verify_nine_retained
from .storage import LAYOUT, canonical, durable_replace, need, safe, seal, sync_directory

PROGRESS = 'catalog/backfill-progress.json'


LEGACY_ETH_LISTING_PIN = '66c1fa6a6812c7850975e9d19a3aec88e51d6dd5c950c7e0a94abefd45781e53'
LEGACY_ETH_REPORT_PIN = 'e6d4dc5e62442a4d869f98126c2e739939e772f0b62430204b465022e6f02836'
LEGACY_ETH_AUTHORITY_PIN = '37b543bd8e9d9899a193a482271b5252fbf9cefeb621bc123e7240f7c9c3eff3'
LEGACY_ETH_SOURCE_PIN = '0d3142f0c1b70ab25c29ac39e0bfb72e83a92e9ee2d361a4a0bfb9f3452cf369'
LEGACY_ETH_RECEIPT_PIN = '18bf78681bc59fa120a9d619f469eb736be38a5c7cb8963f4d30b5083bb3ac24'
LEGACY_ETH_FAILURE_PIN = '12cad9ff0cf52ecf2fd99b041fa1119359bc98b8668572c8b85e542271c42fcc'
LEGACY_ETH_REJECTION_PIN = '47a42763821f3d643f18a766088b9f4daacd078c00db4eba5d78ac8be5d117d9'
LEGACY_ETH_ARCHIVE_COUNT = 3506
LEGACY_ETH_LATER_COUNT = 10
LEGACY_ETH_OBSERVED_MS = 1796278070562
LEGACY_ETH_FIRST_OPEN = 1502942400000
LEGACY_ETH_LAST_OPEN = 1504223940000
LEGACY_ETH_ROWS = 21360


class BackfillProgress:
    def __init__(self, warehouse):
        self.warehouse = warehouse
        self.path = warehouse.path(PROGRESS)
        self.last = {}
        if self.path.exists():
            state = read_state(self.path, 'BACKFILL_PROGRESS_INVALID')
            need(state.get('version') == 1 and state.get('symbol') == warehouse.symbol
                 and state.get('root') == str(warehouse.root)
                 and isinstance(state.get('months'), dict), 'BACKFILL_PROGRESS_INVALID')
            self.last = state['months']

    def validate(self, index):
        for month, point in self.last.items():
            need(isinstance(point, dict) and isinstance(point.get('key'), str)
                 and month_for(point['key'], self.warehouse.symbol) == month
                 and point in [dict(key=point['key'], receipt_sha256=c['receipt_sha256'])
                               for c in index.get(point['key'], ())], 'BACKFILL_PROGRESS_INVALID')

    def refresh(self, index):
        months = {}
        for key, receipts in index.items():
            month = month_for(key, self.warehouse.symbol)
            for receipt in receipts:
                point = dict(key=key, receipt_sha256=receipt['receipt_sha256'])
                prior = months.get(month)
                if prior is None or position(point, self.warehouse.symbol) > position(prior, self.warehouse.symbol):
                    months[month] = point
        self.validate(index)
        if months != self.last or not self.path.exists():
            atomic_state(self.warehouse, PROGRESS, dict(version=1, symbol=self.warehouse.symbol,
                         root=str(self.warehouse.root), months=months))
            self.last = months


def month_for(key, symbol):
    archive_window(key, symbol=symbol)
    return key.rsplit('-1m-', 1)[1][:7]


def position(point, symbol):
    start, end = archive_window(point['key'], symbol=symbol)
    return end, start, point['key'], point['receipt_sha256']


def bootstrap_paths(warehouse):
    base = warehouse.base_root
    marker = safe(base.parent / f'.{base.name}.{warehouse.symbol}.backfill-bootstrap')
    body = dict(version=1, symbol=warehouse.symbol, root=str(warehouse.root))
    return marker, body


def prepare_bootstrap(marker, body):
    marker.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=marker.parent, prefix=marker.name + '.', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(state_bytes(body))
        stream.flush()
        os.fsync(stream.fileno())
    durable_replace(temporary, marker)


def validate_bootstrap_layout(warehouse):
    permitted = {warehouse.path(name) for name in LAYOUT}
    catalog = warehouse.path('catalog')
    permitted_catalog = {warehouse.path('catalog/' + name) for name in (
        'writer.lock', 'warehouse-policy.json', 'warehouse-policy.json.pending',
        'backfill-progress.json.tmp',
    )}
    for directory in warehouse.root.iterdir():
        directory = safe(directory)
        need(directory in permitted and directory.is_dir(), 'BACKFILL_TRIAL_PROGRESS_REQUIRED')
        for entry in directory.iterdir():
            entry = safe(entry)
            need(directory == catalog and entry in permitted_catalog and entry.is_file()
                 and entry.stat().st_nlink == 1, 'BACKFILL_TRIAL_PROGRESS_REQUIRED')


def _pinned_legacy_eth_documents(warehouse, owned, committed, events):
    """Explain the two named artifacts as inert metadata during adoption only."""
    from .september_correction import ETH_KEY
    from aql.holdout import HOLDOUT_START_MS

    error = 'BACKFILL_TRIAL_PROGRESS_REQUIRED'
    listing_name = f'catalog/{LEGACY_ETH_LISTING_PIN}.json'
    report_name = f'receipts/{LEGACY_ETH_REPORT_PIN}.json'
    if listing_name not in owned and report_name not in owned:
        return set()
    need(warehouse.symbol == 'ETHUSDT', error)

    def pinned_document(name, pin):
        path = owned[name]
        info = path.stat()
        need(path.is_file() and info.st_nlink == 1 and info.st_size <= 8 * 1024 * 1024, error)
        with path.open('rb') as stream:
            raw = stream.read(8 * 1024 * 1024 + 1)
        need(len(raw) <= 8 * 1024 * 1024 and seal(raw) == pin, error)
        document = json.loads(raw)
        need(type(document) is dict and canonical(document) == raw, error)
        return document

    try:
        listing = pinned_document(listing_name, LEGACY_ETH_LISTING_PIN)
        authority = listing['authority']
        need(set(listing) == {'archives', 'authority', 'observed_ms', 'schema', 'source_class'}
             and listing['schema'] == 'aql.warehouse.source-listing.v1'
             and listing['source_class'] == 'RETROSPECTIVE_NON_PIT'
             and type(listing['observed_ms']) is int
             and listing['observed_ms'] == LEGACY_ETH_OBSERVED_MS
             and type(authority) is dict
             and set(authority) == {'bulk_download_ref', 'network_permission_ref', 'source_rights_ref'}
             and seal(canonical(authority)) == LEGACY_ETH_AUTHORITY_PIN, error)
        archives = listing['archives']
        need(type(archives) is list and len(archives) == LEGACY_ETH_ARCHIVE_COUNT, error)
        keys = set()
        later = 0
        for item in archives:
            key = item['key']
            start, end = archive_window(key, symbol='ETHUSDT')
            need(key not in keys and (item['start_ms'], item['end_ms']) == (start, end)
                 and end <= LEGACY_ETH_OBSERVED_MS, error)
            keys.add(key)
            later += end > HOLDOUT_START_MS
        need(later == LEGACY_ETH_LATER_COUNT, error)

        report = pinned_document(report_name, LEGACY_ETH_REPORT_PIN)
        expected = dict(schema='aql.research.warehouse-report.v1', root=str(warehouse.root),
                        status='RUN_BLOCKED', source_class='RETROSPECTIVE_NON_PIT',
                        trading_authority='NONE', orders_enabled=False, pit_oos='NOT_ATTESTED',
                        full_history_verified=False, acquisition_plan_exhausted=False,
                        archive_count=1, one_minute_rows=LEGACY_ETH_ROWS,
                        stored_first_open_ms=LEGACY_ETH_FIRST_OPEN, stored_last_open_ms=LEGACY_ETH_LAST_OPEN,
                        listing_snapshot_sha256=LEGACY_ETH_LISTING_PIN)
        need(all(type(report.get(key)) is type(value) and report[key] == value
                 for key, value in expected.items()) and LEGACY_ETH_LAST_OPEN <= HOLDOUT_START_MS, error)
        imports, failures = report['this_run'], report['failures']
        need(type(imports) is list and len(imports) == 1
             and type(failures) is list and len(failures) == 1, error)
        imported, failure = imports[0], failures[0]
        source = committed[LEGACY_ETH_SOURCE_PIN]
        august = ETH_KEY.replace('2017-09', '2017-08')
        need(len(committed) == 1 and source['receipt_sha256'] == LEGACY_ETH_RECEIPT_PIN
             and imported['status'] == 'ARCHIVE_IMPORTED'
             and imported['key'] == source['key'] == august and august in keys
             and imported['source_sha256'] == LEGACY_ETH_SOURCE_PIN
             and imported['source_rows'] == imported['inserted_rows'] == source['rows'] == LEGACY_ETH_ROWS
             and imported['conflicts'] == 0
             and source['first_open_ms'] == LEGACY_ETH_FIRST_OPEN
             and source['last_open_ms'] == LEGACY_ETH_LAST_OPEN
             and failure['key'] == ETH_KEY and ETH_KEY in keys
             and seal(canonical(failure)) == LEGACY_ETH_FAILURE_PIN, error)
        for pin in (LEGACY_ETH_FAILURE_PIN, LEGACY_ETH_REJECTION_PIN):
            name = f'quarantine/{pin}.json'
            need(name in owned and any(event['event_type'] == 'SOURCE_REJECTED_QUARANTINED'
                 and event['evidence_sha256'] == pin and event['after']['key'] == ETH_KEY
                 for event in events), error)
        return {listing_name, report_name}
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(error) from exc


def verified_legacy_eth_index(warehouse, catalog_index, marker):
    """Verify owner-approved legacy ETH custody without recovery or mutation."""
    from .registry import ZERO, dataset_id, history, snapshot
    from .september_correction import ETH_CHECKSUM_PIN, ETH_ZIP_PIN
    from .quarantine import quarantine_census
    from aql.holdout import HOLDOUT_START_MS

    error = 'BACKFILL_TRIAL_PROGRESS_REQUIRED'
    need(not any(path.exists() for path in (
        marker, warehouse.path(INTENT), warehouse.path(PROGRESS), warehouse.path(PROGRESS + '.tmp'),
    )), error)
    # Avoid creating missing layout, lock or policy files before restoring progress.
    need(all(warehouse.path(name).is_dir() for name in LAYOUT), error)
    policy = warehouse.path('catalog/warehouse-policy.json')
    expected = canonical(dict(schema='aql.warehouse.policy.v1', root=str(warehouse.root),
                              cap=warehouse.cap, reserve=warehouse.reserve))
    need(policy.is_file() and policy.stat().st_size == len(expected)
         and policy.stat().st_nlink == 1 and policy.read_bytes() == expected
         and warehouse.path('catalog/writer.lock').is_file(), error)

    directories = {*LAYOUT, 'catalog/registry'}
    owned = {}
    for path in warehouse._owned_paths():
        name = path.relative_to(warehouse.root).as_posix()
        if path.is_dir():
            need(name in directories, error)
        else:
            need(path.is_file() and path.stat().st_nlink == 1, error)
            owned[name] = path
    index = catalog_index(warehouse)
    need(index and all(archive_window(key, symbol=warehouse.symbol)[1] <= HOLDOUT_START_MS
                       for key in index), error)
    # Recheck after acquiring the shared writer lock. This also validates and
    # re-derives the pinned publisher bytes behind each documented ETH anomaly.
    census = quarantine_census(warehouse)
    need(not census['integrity_quarantine_records'], error)
    allowed = {'catalog/writer.lock', 'catalog/warehouse-policy.json'}
    raw = set()
    committed = {}
    for records in index.values():
        for record in records:
            source = record['source_zip_sha256']
            committed[source] = record
            allowed.add(f'catalog/{source}.json')
            raw.update((f'raw/{source}.zip', f"raw/{record['checksum_sha256']}.CHECKSUM"))
            if record.get('derivation') is not None:
                allowed.add(f"catalog/{seal(canonical(record['derivation']))}.derivation.json")
    if census['documented_eth_anomaly_records']:
        raw.update((f'raw/{ETH_ZIP_PIN}.zip', f'raw/{ETH_CHECKSUM_PIN}.CHECKSUM'))

    events = history(warehouse)
    for event in events:
        sequence = event['sequence']
        allowed.update((f'catalog/registry/event-{sequence:012d}.json',
                        f'catalog/registry/checkpoint-{sequence:012d}.json'))
        if event['event_type'] in {'SOURCE_REJECTED_QUARANTINED', 'REPAIR_RECOVERY'}:
            section = 'quarantine' if event['event_type'] == 'SOURCE_REJECTED_QUARANTINED' else 'receipts'
            allowed.add(f"{section}/{event['evidence_sha256']}.json")

    allowed.update(_pinned_legacy_eth_documents(warehouse, owned, committed, events))
    for name, path in owned.items():
        if name in allowed or name in raw:
            continue
        if re.fullmatch(r'bars/[0-9]{4}-[0-9]{2}-[0-9]{2}\.sqlite', name):
            continue  # The snapshot reconciles every shard against committed rows below.
        if re.fullmatch(r'receipts/[0-9a-f]{64}\.json', name):
            need(path.stat().st_size <= 8 * 1024 * 1024, error)
            payload = path.read_bytes()
            result = json.loads(payload)
            need(type(result) is dict and path.stem == seal(payload), error)
            source = committed.get(result.get('source_sha256'))
            need(source is not None and result.get('key') == source['key']
                 and result.get('status') == 'ARCHIVE_IMPORTED'
                 and result.get('source_rows') == source['rows']
                 and result.get('source_class') == 'RETROSPECTIVE_NON_PIT'
                 and result.get('trading_authority') == 'NONE', error)
            continue  # The source is reconciled to its registry event by snapshot.
        need(re.fullmatch(r'catalog/registry/snapshot-[0-9a-f]{64}\.json', name)
             and path.stat().st_size <= 8 * 1024 * 1024, error)
        record = json.loads(path.read_bytes())
        pin = record.pop('snapshot_sha256', None)
        watermark = record.get('event_watermark')
        need(type(watermark) is int and 0 <= watermark <= len(events)
             and record.get('dataset_id') == dataset_id(warehouse.symbol)
             and record.get('schema') == 'aql.warehouse.registry-snapshot.v1'
             and record.get('event_head_sha256') == (events[watermark-1]['event_sha256'] if watermark else ZERO)
             and pin == seal(canonical(record)) and path.stem == f'snapshot-{pin}', error)

    # Verify known candidate files against the committed evidence and exact
    # physical shard census. Never synchronize or repair the registry here.
    try:
        snapshot(warehouse, synchronize=False)
    except ValueError as exc:
        if str(exc) == 'REGISTRY_UNCOMMITTED_OR_MISSING_ROWS':
            raise ValueError(error) from exc
        raise
    return index


@contextmanager
def backfill_writer(warehouse, catalog_index, *, trial=False, admission_check=None, adopt_legacy_eth=False):
    if trial:
        marker, body = bootstrap_paths(warehouse)

    adopted_index = None

    def admit(exists, *, under_lock=False):
        nonlocal adopted_index
        if admission_check is not None:
            admission_check(warehouse)
        if warehouse.path(PROGRESS).exists():
            BackfillProgress(warehouse).validate(catalog_index(warehouse))
            return
        if not trial:
            return
        if marker.exists():
            need(read_state(marker, 'BACKFILL_BOOTSTRAP_INVALID') == body,
                 'BACKFILL_BOOTSTRAP_INVALID')
        elif exists:
            need(adopt_legacy_eth and warehouse.symbol == 'ETHUSDT'
                 and safe(warehouse.base_root / 'catalog/writer.lock').is_file(),
                 'BACKFILL_TRIAL_PROGRESS_REQUIRED')
            if under_lock:
                adopted_index = verified_legacy_eth_index(warehouse, catalog_index, marker)
            return
        else:
            prepare_bootstrap(marker, body)
        if exists:
            validate_bootstrap_layout(warehouse)
            if under_lock:
                remove_scratch(warehouse.path('catalog/warehouse-policy.json.pending'))
                remove_scratch(warehouse.path(PROGRESS + '.tmp'))

    with warehouse.writer(admission=admit):
        checkpoint = BackfillProgress(warehouse)
        index = adopted_index if adopted_index is not None else catalog_index(warehouse)
        checkpoint.refresh(index)
        if adopted_index is not None:
            BackfillProgress(warehouse).validate(index)
        if trial and marker.exists():
            need(read_state(marker, 'BACKFILL_BOOTSTRAP_INVALID') == body,
                 'BACKFILL_BOOTSTRAP_INVALID')
            remove_scratch(marker)
            sync_directory(marker.parent)
        yield checkpoint, index


def _verify_unavailable_nine_pin(warehouse, key, index):
    """Resolve local custody by sealed metadata before classifying a source failure."""
    from aql.holdout import HOLDOUT_START_MS
    from .native_anomaly import records

    bound = {receipt['source_zip_sha256']
             for receipts in index.values() for receipt in receipts}
    unmatched = {p.stem for p in warehouse.path('raw').glob('*.zip')} - bound
    for receipt in index.get(key, ()):
        verify_nine_retained(warehouse, receipt['source_zip_sha256'],
                             receipt['checksum_sha256'], required=True)
    if not unmatched:
        return
    unmatched.difference_update(record['zip_sha256'] for record in records(warehouse))
    if not unmatched:
        return
    for candidate in warehouse.path('raw').glob('*.CHECKSUM'):
        path = warehouse.path(f'raw/{candidate.name}')
        info = path.stat()
        if not path.is_file() or info.st_nlink != 1 or not 0 < info.st_size <= 512:
            continue
        raw = path.read_bytes()
        if seal(raw) != path.stem:
            continue
        match = re.fullmatch(rb'([a-fA-F0-9]{64})[ 	]+\*?([A-Za-z0-9-]+\.zip)\s*', raw)
        if match is None:
            continue
        pin, name = match[1].decode().lower(), match[2].decode()
        if pin not in unmatched:
            continue
        prefix = f'data/spot/{{}}/klines/{warehouse.symbol}/1m/{name}'
        for cadence in ('daily', 'monthly'):
            bound_key = prefix.format(cadence)
            try:
                _, end = archive_window(bound_key, symbol=warehouse.symbol)
            except ValueError:
                continue
            need(end <= HOLDOUT_START_MS, 'NINE_ARCHIVE_HOLDOUT')
            if bound_key == key:
                verify_nine_retained(warehouse, pin, path.stem, required=True)
            unmatched.remove(pin)
            break
    need(not unmatched, 'NINE_UNBOUND_RETAINED_RAW_CUSTODY')


def acquire_archive(source, warehouse, item, *, nine_index=None):
    options = dict(expected_size=item['size'])
    if isinstance(source, VisionHTTP):
        options['restart_incomplete'] = True
        if nine_index is not None:
            from .nine_obstacles import transport

            need(warehouse.locked, 'WRITER_LOCK_REQUIRED')
            key = item['key']
            if key not in source.checksums:
                try:
                    source.publisher_pin(key)
                except (OSError, ValueError, IncompleteRead) as exc:
                    if transport(exc):
                        try:
                            _verify_unavailable_nine_pin(warehouse, key, nine_index)
                        except (OSError, ValueError) as custody_error:
                            if str(custody_error) in {
                                'NINE_RETAINED_RAW_INTEGRITY_MISMATCH',
                                'NINE_RETAINED_CHECKSUM_INTEGRITY_MISMATCH',
                                'NINE_ARCHIVE_HOLDOUT',
                                'NINE_UNBOUND_RETAINED_RAW_CUSTODY',
                            }:
                                raise
                            raise ValueError('NINE_UNBOUND_RETAINED_RAW_CUSTODY') from custody_error
                    raise
            options['preserve_retained'] = True
    return source.acquire(warehouse, item['key'], **options)
