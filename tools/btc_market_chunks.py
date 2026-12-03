"""Local MacroStore chunk codec and publication. No network clients."""

import csv
from datetime import date, timedelta
import hashlib
import io
import json
import os
import re
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from aql.observation.contracts import canonical, digest
from aql.observation.market_state import DAY_MS, EPOCH, SERIES, source_url, validate_point
from aql.warehouse.storage import _writer_lock, durable_replace, safe, sync_directory
from tools.atlas_holdout import HOLDOUT_START_MS

MACRO_STORE = PureWindowsPath('E:/ATLAS/MacroStore')
WAREHOUSE = PureWindowsPath('E:/ATLAS/DataWarehouse')
CHUNK_SCHEMA = 'aql.market-state.capture.v1'
MAX_RESPONSE_BYTES = 65536
CAPTURE_SCRATCH = re.compile(r'\.atlas-market-(?:capture-)?[a-z0-9_]{8}')


def _windows_path(value, *, store=False):
    """Check the owner boundary before resolving or accessing the filesystem."""
    path = PureWindowsPath(value)
    if (path.drive.casefold() != 'e:' or not path.is_absolute()
            or any(part.endswith(('.', ' ')) or ':' in part
                   for part in path.parts[1:])):
        raise ValueError('MARKET_E_DRIVE_REQUIRED')
    if path.is_relative_to(WAREHOUSE):
        raise ValueError('MARKET_WAREHOUSE_PATH_REFUSED')
    if store and path != MACRO_STORE:
        raise ValueError('MARKET_MACROSTORE_PATH_REQUIRED')
    if not store and (path.is_relative_to(MACRO_STORE) or MACRO_STORE.is_relative_to(path)
                      or WAREHOUSE.is_relative_to(path)):
        raise ValueError('MARKET_REPORT_PATH_REFUSED')
    if path.is_reserved():
        raise ValueError('MARKET_RESERVED_PATH_REFUSED')
    return path


def owner_path(value, *, store=False):
    path = _windows_path(value, store=store)
    if os.name != 'nt':
        raise ValueError('MARKET_WINDOWS_E_DRIVE_REQUIRED')
    resolved = safe(Path(path)).resolve()
    _windows_path(resolved, store=store)
    return resolved


def day_ms(day):
    return (day - EPOCH).days * DAY_MS


def _directory(path):
    if not path.exists():
        if path == path.parent:
            raise FileNotFoundError(path)
        _directory(path.parent)
        path.mkdir(exist_ok=True)
        sync_directory(path.parent)


def publish_json(path, body, *, create_only=False):
    path = safe(path)
    _directory(path.parent)
    scratch = None
    try:
        prefix = '.atlas-market-capture-' if create_only else '.atlas-market-report-'
        with NamedTemporaryFile(dir=path.parent, prefix=prefix, delete=False) as handle:
            scratch = Path(handle.name)
            handle.write((canonical(body) + '\n').encode('utf-8'))
            handle.flush()
            os.fsync(handle.fileno())
        if create_only:
            os.link(scratch, path)
            sync_directory(path.parent)
        else:
            durable_replace(scratch, path)
    finally:
        if scratch is not None:
            scratch.unlink(missing_ok=True)
            sync_directory(path.parent)


def make_capture(field, day, raw, ingested_ms):
    if not 0 <= day_ms(day) < HOLDOUT_START_MS:
        raise ValueError('MARKET_CAPTURE_WINDOW')
    if type(ingested_ms) is not int or ingested_ms < day_ms(day):
        raise ValueError('MARKET_POINT_CLOCK')
    if not 0 < len(raw) <= MAX_RESPONSE_BYTES:
        raise ValueError('MARKET_RESPONSE_SIZE')
    source, series = source_url(field, day), SERIES[field]
    text = raw.decode('utf-8', errors='strict')
    rows = list(csv.reader(io.StringIO(text, newline=''), strict=True))
    if (not rows or rows[0] not in (['observation_date', series], ['DATE', series]) or len(rows) > 2
            or (len(rows) == 2 and (len(rows[1]) != 2 or rows[1][0] != day.isoformat()))):
        raise ValueError('MARKET_CSV_SHAPE')
    points = []
    if len(rows) == 2 and rows[1][1] not in ('', '.'):
        point = dict(field=field, source=source, observation_ms=day_ms(day),
                     publication_ms=None, ingested_ms=ingested_ms,
                     available_at_ms=ingested_ms, value=rows[1][1])
        validate_point(point)
        points.append(point)
    body = dict(schema=CHUNK_SCHEMA, field=field, day=day.isoformat(), source=source,
                ingested_ms=ingested_ms, csv_sha256=hashlib.sha256(raw).hexdigest(),
                csv_text=text, points=points)
    return dict(body, capture_sha256=digest(body))


def read_capture(path, field, day):
    with safe(path).open('rb') as stream:
        raw = stream.read(MAX_RESPONSE_BYTES * 8 + 1)
    if len(raw) > MAX_RESPONSE_BYTES * 8:
        raise ValueError('MARKET_CAPTURE_SIZE')
    doc = json.loads(raw)
    expected = make_capture(field, day, doc['csv_text'].encode('utf-8'), doc['ingested_ms'])
    if doc != expected:
        raise ValueError('MARKET_CAPTURE_CHECKSUM')
    return expected


def capture_days(store, start, end, *, fetch, now_ms):
    """Resume completed and verified daily chunks with an injected byte reader."""
    if not EPOCH <= start < end or day_ms(end) > HOLDOUT_START_MS:
        raise ValueError('MARKET_CAPTURE_WINDOW')
    if day_ms(end) > now_ms():
        raise ValueError('MARKET_CAPTURE_INCOMPLETE_DAY')
    store = safe(store)
    _directory(store)
    # Serialize capture and cleanup inside MacroStore. Offline readers only
    # open published .json chunks; they do not need the writer lock.
    with _writer_lock(safe(store / '.atlas-market-capture.lock')):
        stale = _clean_capture_scratch(store)
        saved = reused = 0
        for delta in range((end - start).days):
            day = start + timedelta(days=delta)
            for field in SERIES:
                path = safe(store / field / (day.isoformat() + '.json'))
                if path.exists():
                    read_capture(path, field, day)
                    reused += 1
                    continue
                raw = fetch(source_url(field, day))
                publish_json(path, make_capture(field, day, raw, now_ms()), create_only=True)
                saved += 1
    return dict(saved=saved, reused=reused, stale_scratch_removed=stale, orders=0,
                trading_authority='NONE',
                directory_durability='DEGRADED' if os.name == 'nt' else 'FSYNC')


def _clean_capture_scratch(store):
    removed = 0
    for field in SERIES:
        directory = safe(store / field)
        changed = False
        for candidate in directory.glob('.atlas-market-*'):
            if CAPTURE_SCRATCH.fullmatch(candidate.name) and safe(candidate).is_file():
                candidate.unlink()
                changed = True
                removed += 1
        if changed:
            sync_directory(directory)
    return removed


def read_points(store):
    for field in sorted(SERIES):
        for path in sorted(safe(store / field).glob('*.json')):
            day = date.fromisoformat(path.stem)
            if not 0 <= day_ms(day) < HOLDOUT_START_MS:
                raise ValueError('MARKET_CAPTURE_WINDOW')
            yield from read_capture(path, field, day)['points']
