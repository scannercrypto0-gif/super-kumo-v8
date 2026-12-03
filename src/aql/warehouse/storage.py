"""Confined single-writer storage. Originals are content addressed and create-only.

All managed writes reserve their maximum possible disk footprint in advance.
Daily SQLite shards are rebuilt in bounded scratch files, then atomically
published. Writers sharing a base root serialize across symbols under its
legacy BTC writer lock. OS locks are released after process death.
"""
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat

from aql.research_warehouse_plan import CAP_BYTES, RESERVE_BYTES
from .symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS, require_symbol

_SYMBOL_DIRECTORY = "by-symbol"
LAYOUT = ('raw', 'catalog', 'bars', 'receipts', 'quarantine')
SHARD_CAP = 16 * 1024 * 1024


def need(ok, code):
    if not ok:
        raise ValueError(code)


def seal(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sync_directory(path):
    if os.name != 'nt':
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def durable_replace(source, target):
    if os.name == 'nt':
        # CPython's Windows replace primitive, with MOVEFILE_WRITE_THROUGH.
        import ctypes
        from ctypes import wintypes

        move = ctypes.WinDLL('kernel32', use_last_error=True).MoveFileExW
        move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move.restype = wintypes.BOOL
        if not move(str(source), str(target), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    os.replace(source, target)
    sync_directory(target.parent)


def safe(path):
    path = Path(path).absolute()
    for item in (path, *path.parents):
        try:
            s = item.lstat()
        except FileNotFoundError:
            continue
        need(not stat.S_ISLNK(s.st_mode) and not
             (getattr(s, 'st_file_attributes', 0) & 0x400), 'REPARSE_PATH_DENIED')
    return path


@contextmanager
def _writer_lock(target):
    target = safe(target)
    need(not target.exists() or target.stat().st_nlink == 1, 'LOCK_HARDLINK_DENIED')
    # Empty persistent lock file; kernel owns liveness, not stale PID text.
    with target.open('a+b') as stream:
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('WAREHOUSE_WRITER_BUSY') from exc
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class Warehouse:
    def __init__(self, root, *, cap=CAP_BYTES, reserve=RESERVE_BYTES, test_root=False,
                 symbol=DEFAULT_SYMBOL):
        self._symbol = require_symbol(symbol)
        self.base_root = safe(root)
        need(type(cap) is int and 0 < cap <= CAP_BYTES and type(reserve) is int
             and reserve >= 0, 'BUDGET_INVALID')
        if not test_root:
            need(os.name == 'nt' and str(self.base_root).casefold() ==
                 str(Path('E:/ATLAS/DataWarehouse')).casefold(), 'APPROVED_WINDOWS_ROOT_REQUIRED')
        self.root = (self.base_root if self.symbol == DEFAULT_SYMBOL
                     else safe(self._symbol_namespace() / self.symbol))
        self.cap, self.reserve = cap, reserve
        self.locked = False

    @property
    def symbol(self):
        return self._symbol

    def _symbol_namespace(self):
        path = safe(self.base_root / _SYMBOL_DIRECTORY)
        if not path.exists():
            return path
        need(path.is_dir(), 'WAREHOUSE_SYMBOL_NAMESPACE_NOT_DIRECTORY')
        for entry in path.iterdir():
            error = 'WAREHOUSE_SYMBOL_NAMESPACE_UNMANAGED_ENTRY'
            try:
                checked = safe(entry)
            except ValueError as exc:
                raise ValueError(error) from exc
            need(entry.name in SPOT_SYMBOLS and entry.name != DEFAULT_SYMBOL
                 and checked.is_dir(), error)
        return path

    def path(self, relative):
        p = Path(relative)
        need(not p.is_absolute() and p.parts and p.parts[0] in LAYOUT
             and all(x not in ('.', '..') and ':' not in x for x in p.parts), 'PATH_ESCAPE')
        target = safe(self.root / p)
        need(target.is_relative_to(self.root), 'PATH_ESCAPE')
        return target

    def _owned_paths(self):
        if self.symbol == DEFAULT_SYMBOL:
            self._symbol_namespace()
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            if self.symbol == DEFAULT_SYMBOL and Path(directory) == self.root:
                # The legacy BTC root owns its original files only.
                dirs[:] = [name for name in dirs if os.path.normcase(name) != _SYMBOL_DIRECTORY]
            for name in dirs + files:
                yield safe(Path(directory) / name)

    def used(self):
        total = 0
        for p in self._owned_paths():
            if p.is_file():
                # Hard links from outside the managed root are not owned.
                need(p.stat().st_nlink == 1, 'EXTERNAL_HARDLINK_DENIED')
                total += p.stat().st_size
        return total

    def budget(self, maximum):
        need(self.locked, 'WRITER_LOCK_REQUIRED')
        need(type(maximum) is int and maximum >= 0, 'RESERVATION_INVALID')
        used = self.used()
        need(used + maximum <= self.cap, 'WAREHOUSE_BUDGET_EXCEEDED')
        need(shutil.disk_usage(self.root).free - maximum >= self.reserve,
             'WAREHOUSE_FREE_RESERVE')

    @contextmanager
    def writer(self, *, admission=None):
        self._symbol_namespace()
        safe(self.root)
        if admission is not None:
            admission(self.root.exists())
        shared = safe(self.base_root / 'catalog' / 'writer.lock')
        shared.parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as locks:
            locks.enter_context(_writer_lock(shared))
            self._symbol_namespace()
            if admission is not None:
                admission(self.root.exists(), under_lock=True)
            target = self.path('catalog/writer.lock')
            if self.symbol != DEFAULT_SYMBOL:
                target.parent.mkdir(parents=True, exist_ok=True)
                locks.enter_context(_writer_lock(target))
            self.locked = True
            try:
                for d in LAYOUT:
                    self.path(d).mkdir(exist_ok=True)
                for directory in {self.root, self.root.parent, self.base_root,
                                  self.base_root.parent}:
                    sync_directory(directory)
                self.budget(0)
                policy = self.path('catalog/warehouse-policy.json')
                expected = canonical(dict(schema='aql.warehouse.policy.v1', root=str(self.root),
                                          cap=self.cap, reserve=self.reserve))
                if not policy.exists():
                    existing = [p for p in self._owned_paths() if p.is_file()
                                and p != target]
                    need(not existing, 'UNMANAGED_EXISTING_WAREHOUSE_REQUIRES_ADOPTION')
                    self.write_once('catalog/warehouse-policy.json', expected)
                else:
                    need(policy.read_bytes() == expected, 'WAREHOUSE_POLICY_DRIFT')
                from .commit import recover_archive, stop_if_pending
                try:
                    recover_archive(self)
                except (OSError, ValueError) as exc:
                    stop_if_pending(self, exc)
                    raise
                yield self
            finally:
                self.locked = False

    def write_once(self, relative, raw):
        p = self.path(relative)
        if p.exists():
            need(p.stat().st_nlink == 1 and p.read_bytes() == raw, 'IMMUTABLE_OBJECT_CONFLICT')
            return p
        self.budget(len(raw))
        # Incomplete object is never published under its final content identity.
        temp = self.path(str(relative) + '.pending')
        if temp.exists():
            need(temp.stat().st_nlink == 1, 'SCRATCH_HARDLINK_DENIED')
            temp.unlink()  # reserved scratch only; not an original
        with temp.open('xb') as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        durable_replace(temp, p)
        return p

    def document(self, section, body):
        raw = canonical(body)
        return self.write_once(f'{section}/{seal(raw)}.json', raw)
