"""Metadata-first, Holdout-scoped census of committed daily warehouse shards."""

from contextlib import closing
from datetime import date
import re
import sqlite3

from .commit import INTENT, shard_digest
from .source import archive_window
from .storage import SHARD_CAP, canonical, need, safe, seal
from tools.atlas_holdout import HOLDOUT_START_MS

DAY = 86_400_000
MINUTE = 60_000
EPOCH = date(1970, 1, 1)


def request_window(start, end):
    need(type(start) is int and type(end) is int and 0 <= start < end <= HOLDOUT_START_MS
         and start % MINUTE == end % MINUTE == 0, 'GAP_REGISTRY_HOLDOUT_OR_WINDOW')


def scope(store, *, allow_later=False):
    """Complete the shard and source metadata census before any payload opens."""
    from .runner import catalog_index

    need(not store.path(INTENT).exists(), 'GAP_REGISTRY_PENDING_COMMIT')
    need(allow_later or not any(store.path('quarantine').glob('*.zip')),
         'GAP_REGISTRY_UNDATED_QUARANTINE')
    shards = []
    for candidate in sorted(store.path('bars').glob('*.sqlite')):
        path = safe(candidate)
        need(re.fullmatch(r'\d{4}-\d{2}-\d{2}\.sqlite', path.name) is not None,
             'GAP_REGISTRY_SHARD_DATE')
        day = (date.fromisoformat(path.stem) - EPOCH).days * DAY
        need(day >= 0 and path.is_file() and path.stat().st_nlink == 1
             and path.stat().st_size <= SHARD_CAP, 'GAP_REGISTRY_SHARD_SCOPE')
        if day + DAY > HOLDOUT_START_MS:
            need(allow_later, 'GAP_REGISTRY_SHARD_HOLDOUT')
        else:
            shards.append((day, path))
    index = {}
    for key, receipts in catalog_index(store).items():
        _, end = archive_window(key, symbol=store.symbol)
        if end > HOLDOUT_START_MS:
            need(allow_later, 'GAP_REGISTRY_HOLDOUT')
        else:
            index[key] = receipts
    return shards, index


def coverage(store, shards):
    first = last = None
    count = 0
    gaps, inventory = [], []
    for day, path in shards:
        digest = shard_digest(path)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)) as connection:
            keys = connection.execute(
                'SELECT symbol, interval, open_ms FROM finalized_bars ORDER BY open_ms').fetchall()
        need(len(keys) <= 1440 and len({key[2] for key in keys}) == len(keys),
             'GAP_REGISTRY_SHARD_CENSUS')
        for symbol, interval, opened in keys:
            need((symbol, interval) == (store.symbol, '1m') and type(opened) is int
                 and day <= opened < day + DAY and opened % MINUTE == 0,
                 'GAP_REGISTRY_SHARD_CENSUS')
            if last is not None and opened != last + MINUTE:
                gaps.append([last+MINUTE, opened])
            if first is None:
                first = opened
            last = opened
            count += 1
        inventory.append([path.name, digest])
        need(digest == shard_digest(path), 'GAP_REGISTRY_SHARD_CHANGED')
    return dict(stored_first_open_ms=first, stored_last_open_ms=last, one_minute_rows=count,
                internal_gaps=gaps, shard_inventory_sha256=seal(canonical(inventory)))
