"""Content-addressed operational evidence for the Nine acquisition lane."""

import json
from pathlib import Path
import re
import traceback
from urllib.error import HTTPError, URLError
from http.client import IncompleteRead

from aql.holdout import HOLDOUT_START_MS
from .source import archive_window, verify_nine_retained
from .storage import canonical, need, safe, seal

SCHEMA = 'aql.warehouse.nine-obstacle.v1'
DIRECTORY = 'warehouse-nine-obstacles'
MAX_REPORT = 128 * 1024


def transport(exc):
    if isinstance(exc, HTTPError):
        return exc.code in (404, 408, 410, 429) or 500 <= exc.code <= 599
    if isinstance(exc, URLError):
        return isinstance(exc.reason, (TimeoutError, ConnectionError))
    return isinstance(exc, (TimeoutError, ConnectionError, IncompleteRead)) or (
        isinstance(exc, ValueError) and str(exc) == 'DOWNLOAD_INTERRUPTED')


def safe_message(exc):
    message = str(exc)
    if isinstance(exc, HTTPError):
        return f'HTTP {exc.code}'
    if isinstance(exc, URLError):
        return f'URL error ({type(exc.reason).__name__})'
    if isinstance(exc, OSError):
        return (message if message == 'DOWNLOAD_INTERRUPTED'
                else f'{type(exc).__name__} errno={exc.errno}')
    if re.fullmatch(r'[A-Z][A-Z0-9_]*(?: [A-Z0-9_:-]+)?', message):
        return message
    return 'Unstructured exception message withheld'


def error_details(exc):
    chain, seen = [], set()
    pending = [(exc, 'raised')]
    while pending and len(chain) < 32:
        current, relation = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        chain.append(dict(relation=relation, error_type=type(current).__name__,
                          message=safe_message(current), traceback_tail=[
                              dict(file=Path(frame.filename).name, line=frame.lineno,
                                   function=frame.name)
                              for frame in traceback.extract_tb(current.__traceback__)[-8:]
                          ]))
        if current.__context__ is not None:
            pending.append((current.__context__, 'context'))
        if current.__cause__ is not None:
            pending.append((current.__cause__, 'cause'))
    return chain


def report_path(store, pin):
    need(isinstance(pin, str) and re.fullmatch(r'[0-9a-f]{64}', pin),
         'NINE_OBSTACLE_PIN_INVALID')
    return safe(store.base_root.parent / 'reports' / DIRECTORY / f'{pin}.json')


def verify(store, pin, *, key, listing_pin):
    path = report_path(store, pin)
    info = path.stat()
    need(path.is_file() and info.st_nlink == 1 and 0 < info.st_size <= MAX_REPORT,
         'NINE_OBSTACLE_BOUND')
    raw = path.read_bytes()
    need(seal(raw) == pin, 'NINE_OBSTACLE_HASH_MISMATCH')
    envelope = json.loads(raw)
    body = envelope['body']
    need(raw == canonical(envelope) and envelope['report_sha256'] == seal(canonical(body))
         and body['schema'] == SCHEMA and body['symbol'] == store.symbol
         and body['archive_key'] == key and body['listing_sha256'] == listing_pin
         and body['status'] == 'DEFERRED_SOURCE' and body['stage'] == 'ACQUIRE'
         and type(body['attempt_count']) is int and 1 <= body['attempt_count'] <= 6
         and bool(body['error_chain']), 'NINE_OBSTACLE_IDENTITY')
    start, end = archive_window(key, symbol=store.symbol)
    need(body['period'] == [start, end] and end <= HOLDOUT_START_MS,
         'NINE_OBSTACLE_SCOPE')
    return body


def verify_unavailable_pin(warehouse, key, index):
    """Resolve local custody by sealed metadata before classifying a source failure."""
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
