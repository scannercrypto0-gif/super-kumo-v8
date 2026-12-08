"""Bounded Binance Vision HTTPS metadata and resumable source acquisition.

No exchange REST/WS calls. A caller must supply scoped permission references.
Checksums establish integrity against the fetched publisher object, not a
third-party attestation or historical point-in-time availability.
"""
from datetime import date, datetime, timezone
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from xml.etree import ElementTree as ET
import os

from .symbols import DEFAULT_SYMBOL, require_symbol
from .storage import durable_replace, need, seal


class TransferBudget:
    """Cooperative acquisition deadline and strict received-body byte ceiling."""
    def __init__(self, *, max_seconds, max_bytes, clock=time.monotonic):
        need(type(max_seconds) is int and 1 <= max_seconds <= 86400, "SOURCE_TIME_BOUND")
        need(type(max_bytes) is int and 1 <= max_bytes <= 150000000000, "SOURCE_WIRE_BOUND")
        self.clock, self.deadline, self.maximum, self.received = clock, clock()+max_seconds, max_bytes, 0
        self.max_seconds = max_seconds

    def check(self):
        need(self.clock() < self.deadline, "SOURCE_RUN_DEADLINE")

    def read(self, response, maximum):
        self.check()
        need(self.received < self.maximum, "SOURCE_RUN_BYTES")
        raw = response.read(min(maximum, self.maximum-self.received))
        self.received += len(raw)
        self.check()
        return raw


HOST = 'https://data.binance.vision/'
LIST_HOST = 'https://s3-ap-northeast-1.amazonaws.com/data.binance.vision'


def archive_key_pattern(symbol=DEFAULT_SYMBOL):
    symbol = re.escape(require_symbol(symbol))
    return re.compile(
        rf'data/spot/(monthly|daily)/klines/{symbol}/1m/({symbol}-1m-(\d{{4}}-\d{{2}}(?:-\d{{2}})?)\.zip)'
    )


KEY = archive_key_pattern()
MAX_ZIP = 64 * 1024 * 1024
MAX_XML = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('SOURCE_REDIRECT_DENIED')


def verify_nine_retained(warehouse, zip_pin, checksum_pin, *, required=False):
    """Check only finalized, key-bound objects. Never open an unscoped ZIP."""
    for extension, maximum, expected, error in (
        ('zip', MAX_ZIP, zip_pin, 'NINE_RETAINED_RAW_INTEGRITY_MISMATCH'),
        ('CHECKSUM', 512, checksum_pin, 'NINE_RETAINED_CHECKSUM_INTEGRITY_MISMATCH'),
    ):
        need(isinstance(expected, str) and re.fullmatch(r'[0-9a-f]{64}', expected), error)
        target = warehouse.path(f'raw/{expected}.{extension}')
        if target.exists() or required:
            need(target.is_file(), error)
            info = target.stat()
            need(info.st_nlink == 1 and 0 < info.st_size <= maximum
                 and seal(target.read_bytes()) == expected, error)


class VisionHTTP:
    listing_host = LIST_HOST

    def __init__(self, *, authority, opener=None, budget=None, symbol=DEFAULT_SYMBOL):
        self._symbol = require_symbol(symbol)
        self._key_pattern = archive_key_pattern(self.symbol)
        need(type(authority) is dict and all(type(authority.get(k)) is str
             and authority[k].strip() for k in ('bulk_download_ref', 'source_rights_ref',
                                               'network_permission_ref')), 'SOURCE_AUTHORIZATION_REQUIRED')
        self.authority = dict(authority)
        self.opener = opener or build_opener(NoRedirect()).open
        self.last = 0.0
        self.budget = budget
        self.checksums = {}

    @property
    def symbol(self):
        return self._symbol

    def open(self, url, headers=None):
        need(url.startswith(HOST + 'data/spot/') or url.startswith(self.listing_host + '?'),
             'SOURCE_HOST_DENIED')
        if self.budget: self.budget.check()
        delay = max(0, 0.25 - (time.monotonic() - self.last))
        if delay:
            time.sleep(delay)
        self.last = time.monotonic()
        if self.budget: self.budget.check()
        timeout = min(30, max(0.001, self.budget.deadline-self.budget.clock())) if self.budget else 30
        return self.opener(Request(url, headers=headers or {}), timeout=timeout)

    def read(self, response, maximum):
        return self.budget.read(response, maximum) if self.budget else response.read(maximum)

    def publisher_pin(self, key):
        match = self._key_pattern.fullmatch(key)
        need(match is not None, "ARCHIVE_KEY_INVALID")
        name = match.group(2)
        checksum = self.small(HOST + key + ".CHECKSUM", 512)
        matched = re.fullmatch(rb"([a-fA-F0-9]{64})[ \t]+\*?" + re.escape(name.encode()) + rb"\s*", checksum)
        need(matched is not None, "PUBLISHER_CHECKSUM_SCHEMA")
        self.checksums[key] = checksum
        return matched.group(1).decode().lower()

    def small(self, url, maximum):
        if self.budget:
            # Small metadata requires its complete bounded read, never a prefix
            # clipped by the run ceiling and mistaken for the complete object.
            self.budget.check()
            need(self.budget.maximum-self.budget.received >= maximum+1, 'SOURCE_RUN_BYTES')
        with self.open(url) as response:
            need(response.status == 200, 'SOURCE_HTTP_STATUS')
            raw = self.read(response, maximum + 1)
        need(len(raw) <= maximum, 'SOURCE_RESPONSE_BOUND')
        return raw

    def discover(self, *, now_ms):
        """List all monthly and daily keys, keeping snapshot completeness explicit."""
        out = []
        for cadence in ('monthly', 'daily'):
            prefix = f'data/spot/{cadence}/klines/{self.symbol}/1m/'
            token = None
            seen = set()
            for _ in range(100):
                args = {'list-type': '2', 'prefix': prefix, 'max-keys': '1000'}
                if token:
                    args['continuation-token'] = token
                raw = self.small(self.listing_host + '?' + urlencode(args), MAX_XML)
                need(b'<!DOCTYPE' not in raw and b'<!ENTITY' not in raw, 'LIST_XML_UNSAFE')
                root = ET.fromstring(raw)
                def txt(node, key):
                    found = node.find('{*}' + key)
                    return None if found is None else found.text
                for item in root.findall('{*}Contents'):
                    key = txt(item, 'Key')
                    if not key or not self._key_pattern.fullmatch(key):
                        continue
                    start, end = archive_window(key, symbol=self.symbol)
                    if end <= now_ms:
                        size = int(txt(item, 'Size'))
                        need(0 < size <= MAX_ZIP, 'SOURCE_ZIP_BOUND')
                        out.append(dict(key=key, size=size, start_ms=start, end_ms=end,
                                        last_modified=txt(item, 'LastModified')))
                if txt(root, 'IsTruncated') == 'false':
                    break
                token = txt(root, 'NextContinuationToken')
                need(token and token not in seen, 'LIST_PAGINATION_INVALID')
                seen.add(token)
            else:
                raise ValueError('LIST_PAGE_BOUND')
        need(out and len({r['key'] for r in out}) == len(out), 'LIST_EMPTY_OR_DUPLICATE')
        return sorted(out, key=lambda r: (r['start_ms'], r['key']))

    def acquire(self, warehouse, key, *, expected_size=None, restart_incomplete=False, preserve_retained=False):
        need(warehouse.symbol == self.symbol, 'WAREHOUSE_SOURCE_SYMBOL_MISMATCH')
        match = self._key_pattern.fullmatch(key)
        need(match is not None, 'ARCHIVE_KEY_INVALID')
        name = match.group(2)
        if key not in self.checksums:
            self.publisher_pin(key)
        checksum = self.checksums.pop(key)
        matched = re.fullmatch(rb'([a-fA-F0-9]{64})[ \t]+\*?' + re.escape(name.encode()) + rb'\s*', checksum)
        need(matched is not None, 'PUBLISHER_CHECKSUM_SCHEMA')
        pin = matched.group(1).decode().lower()
        final = warehouse.path(f'raw/{pin}.zip')
        part = warehouse.path(f'raw/{pin}.part')
        checksum_relative = f'raw/{seal(checksum)}.CHECKSUM'
        if preserve_retained:
            need(warehouse.locked, 'WRITER_LOCK_REQUIRED')
            verify_nine_retained(warehouse, pin, seal(checksum))
        if restart_incomplete:
            from .commit import remove_scratch
            remove_scratch(part)
        may_discard = (restart_incomplete and not preserve_retained
                       and not warehouse.path(f'catalog/{pin}.json').exists())
        if final.exists():
            size = final.stat().st_size
            need(size <= MAX_ZIP, 'RETAINED_RAW_SIZE_CONFLICT')
            if seal(final.read_bytes()) == pin:
                need(size > 0 and (expected_size is None or size == expected_size),
                     'RETAINED_RAW_SIZE_CONFLICT')
            else:
                need(may_discard, 'RETAINED_RAW_CORRUPT')
                remove_scratch(final)
        if may_discard:
            retained_checksum = warehouse.path(checksum_relative)
            if retained_checksum.exists() and (
                retained_checksum.stat().st_size != len(checksum)
                or retained_checksum.read_bytes() != checksum
            ):
                remove_scratch(retained_checksum)
        if not final.exists():
            offset = part.stat().st_size if part.exists() else 0
            need(offset <= MAX_ZIP, 'PART_BOUND')
            headers = {'Range': f'bytes={offset}-'} if offset else {}
            try:
                response = self.open(HOST + key, headers)
            except HTTPError as exc:
                if exc.code == 416 and offset and seal(part.read_bytes()) == pin:
                    response = None
                else:
                    raise
            if response is not None:
                with response:
                    if response.status == 206:
                        m = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                        need(m is not None and int(m[1]) == offset
                             and int(m[2]) == int(m[3]) - 1, 'RANGE_IDENTITY_INVALID')
                        total = int(m[3])
                    else:
                        need(response.status == 200, 'SOURCE_HTTP_STATUS')
                        # Servers ignoring Range safely restart this private scratch.
                        offset = 0
                        total = int(response.headers.get('Content-Length', '0'))
                    need(0 < total <= MAX_ZIP and (expected_size is None or total == expected_size),
                         'SOURCE_LENGTH_INVALID')
                    warehouse.budget(total - offset)
                    with part.open('ab' if offset else 'wb') as stream:
                        remaining = total - offset
                        while remaining:
                            block = self.read(response, min(1024 * 1024, remaining))
                            need(block, 'DOWNLOAD_INTERRUPTED')
                            warehouse.budget(len(block))
                            stream.write(block)
                            stream.flush()
                            os.fsync(stream.fileno())
                            remaining -= len(block)
                        need(not self.read(response, 1), 'SOURCE_LENGTH_OVERFLOW')
            if seal(part.read_bytes()) != pin:
                destination = warehouse.path(f'quarantine/{pin}-{seal(part.read_bytes())}.zip')
                need(not destination.exists(), 'QUARANTINE_ALREADY_PRESENT')
                os.replace(part, destination)
                raise ValueError('PUBLISHER_CHECKSUM_MISMATCH')
            durable_replace(part, final)
        warehouse.write_once(checksum_relative, checksum)
        return final, checksum


def archive_window(key, *, symbol=DEFAULT_SYMBOL):
    m = archive_key_pattern(symbol).fullmatch(key)
    need(m is not None, 'ARCHIVE_KEY_INVALID')
    token = m.group(3)
    need((m.group(1) == 'daily') == (len(token) == 10), 'ARCHIVE_CADENCE_INVALID')
    start = date.fromisoformat(token if len(token) == 10 else token + '-01')
    if len(token) == 10:
        from datetime import timedelta
        end = start + timedelta(days=1)
    else:
        end = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    epoch = lambda x: int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp() * 1000)
    return epoch(start), epoch(end)
