"""Per-symbol checkpoints derived from committed source receipts."""

from contextlib import contextmanager

from .commit import atomic_state, read_state
from .source import VisionHTTP, archive_window
from .storage import need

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


@contextmanager
def backfill_writer(warehouse, catalog_index, *, trial=False):
    initially_exists = warehouse.root.exists()

    def admit(exists):
        if not exists:
            return
        if warehouse.path(PROGRESS).exists():
            BackfillProgress(warehouse).validate(catalog_index(warehouse))
            return
        if not trial:
            return
        # On the initial BTC run, taking the shared lock creates its parent.
        catalog = warehouse.path('catalog')
        only_new_lock = not initially_exists and set(warehouse.root.iterdir()) == {catalog} and (
            set(catalog.iterdir()) == {warehouse.path('catalog/writer.lock')})
        need(only_new_lock, 'BACKFILL_TRIAL_PROGRESS_REQUIRED')

    with warehouse.writer(admission=admit):
        checkpoint = BackfillProgress(warehouse)
        index = catalog_index(warehouse)
        checkpoint.refresh(index)
        yield checkpoint, index


def acquire_archive(source, warehouse, item):
    options = dict(expected_size=item['size'])
    if isinstance(source, VisionHTTP):
        options['restart_incomplete'] = True
    return source.acquire(warehouse, item['key'], **options)
