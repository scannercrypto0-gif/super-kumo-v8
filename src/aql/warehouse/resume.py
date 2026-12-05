"""Per-symbol checkpoints derived from committed source receipts."""

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from .commit import INTENT, atomic_state, read_state, remove_scratch, state_bytes
from .source import VisionHTTP, archive_window
from .storage import LAYOUT, canonical, durable_replace, need, safe, seal, sync_directory

PROGRESS = 'catalog/backfill-progress.json'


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


def verified_legacy_eth_index(warehouse, catalog_index, marker):
    """Verify owner-approved legacy ETH custody without recovery or mutation."""
    from .registry import ZERO, dataset_id, history, snapshot
    from .september_correction import ETH_CHECKSUM_PIN, ETH_ZIP_PIN
    from tools.warehouse_nine import quarantine_census
    from tools.atlas_holdout import HOLDOUT_START_MS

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


def acquire_archive(source, warehouse, item):
    options = dict(expected_size=item['size'])
    if isinstance(source, VisionHTTP):
        options['restart_incomplete'] = True
    return source.acquire(warehouse, item['key'], **options)
