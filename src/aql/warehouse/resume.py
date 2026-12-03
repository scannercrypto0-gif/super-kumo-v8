"""Per-symbol checkpoints derived from committed source receipts."""

import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from .commit import atomic_state, read_state, remove_scratch, state_bytes
from .source import VisionHTTP, archive_window
from .storage import LAYOUT, durable_replace, need, safe, sync_directory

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


@contextmanager
def backfill_writer(warehouse, catalog_index, *, trial=False, admission_check=None):
    if trial:
        marker, body = bootstrap_paths(warehouse)

    def admit(exists, *, under_lock=False):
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
        else:
            need(not exists, 'BACKFILL_TRIAL_PROGRESS_REQUIRED')
            prepare_bootstrap(marker, body)
        if exists:
            validate_bootstrap_layout(warehouse)
            if under_lock:
                remove_scratch(warehouse.path('catalog/warehouse-policy.json.pending'))
                remove_scratch(warehouse.path(PROGRESS + '.tmp'))

    with warehouse.writer(admission=admit):
        checkpoint = BackfillProgress(warehouse)
        index = catalog_index(warehouse)
        checkpoint.refresh(index)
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
