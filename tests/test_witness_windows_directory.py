"""Exercise Windows backend control flow with Linux-backed fake Win32 handles."""

import os
from types import SimpleNamespace

import pytest

from aql.research import historical_availability_witness as witness
from aql.research import witness_windows_directory as windows


class FakeWindowsAPI:
    def __init__(self):
        self.before_create = lambda: None
        self.reparse = set()
        self.directories = {}
        self.blocked = set()
        self.changed = set()

    def _directory(self, handle, path):
        if path in self.blocked:
            os.close(handle)
            raise PermissionError('simulated sharing violation')
        self.directories[handle] = path
        return handle

    def open_root(self, anchor):
        return self._directory(os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW),
                               os.path.normpath(anchor))

    def open_relative(self, parent, name, *, directory=False, create=False):
        if directory:
            flags = os.O_RDONLY | os.O_DIRECTORY
        elif create:
            self.before_create()
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        else:
            flags = os.O_RDONLY
        handle = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        if directory:
            return self._directory(handle, os.path.join(self.directories[parent], name))
        return handle

    def information(self, handle):
        import stat

        info = os.fstat(handle)
        identity = info.st_dev, info.st_ino
        if self.directories.get(handle) in self.changed:
            identity = (0, 0)
        attributes = windows.DIRECTORY if stat.S_ISDIR(info.st_mode) else 0
        if identity in self.reparse:
            attributes |= windows.REPARSE_POINT
        return identity, attributes, info.st_nlink, info.st_size

    def into_fd(self, handle, *, create):
        return handle

    def close(self, handle):
        self.directories.pop(handle, None)
        os.close(handle)

    def names(self, handle):
        return set(os.listdir(handle))


@pytest.fixture
def captured(tmp_path, monkeypatch):
    if not witness._dirfd_supported():
        pytest.skip('fake Windows API uses POSIX dirfd primitives')
    api = FakeWindowsAPI()
    monkeypatch.setattr(windows, '_WindowsAPI', lambda: api)
    monkeypatch.setattr(witness, 'sys', SimpleNamespace(platform='win32'))
    parent = tmp_path / 'parent'
    parent.mkdir()
    root = parent / 'store'
    root.mkdir()
    store = witness.WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)
    assert isinstance(store._directory, windows.WindowsPinnedDirectory)
    prior = store.capture(b'prior evidence')
    return api, store, prior


def inventory(root):
    return {file.name: file.read_bytes() for file in root.iterdir()}


@pytest.mark.parametrize('component', ['root', 'parent', 'ancestor', 'volume'])
def test_windows_refuses_unprotected_component_before_write(captured, tmp_path, component):
    api, store, prior = captured
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'existing').write_bytes(b'unrelated')
    before = inventory(store.root), inventory(other)
    paths = dict(root=store.root, parent=store.root.parent, ancestor=tmp_path,
                 volume=store.root.anchor)
    api.blocked.add(str(paths[component]))
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED') as failure:
        store.capture(b'blocked')
    assert isinstance(failure.value.__cause__, PermissionError)
    assert not api.directories
    assert (inventory(store.root), inventory(other)) == before
    assert before[0][prior + '.obj'] == b'prior evidence'


def test_windows_keeps_all_ancestors_through_write_and_readback(captured, monkeypatch):
    api, store, prior = captured
    expected = {str(store.root), *(str(path) for path in store.root.parents)}
    sync = os.fsync

    def check_and_sync(fd):
        assert set(api.directories.values()) == expected
        sync(fd)

    def check_protection():
        assert set(api.directories.values()) == expected

    api.before_create = check_protection
    monkeypatch.setattr(windows.os, 'fsync', check_and_sync)
    new = store.capture(b'new evidence')
    assert store.read(new) == b'new evidence'
    assert store.read(prior) == b'prior evidence'
    assert not api.directories


def test_windows_refuses_reparse_component(captured):
    api, store, prior = captured
    parent = store.root.parent.stat()
    api.reparse.add((parent.st_dev, parent.st_ino))
    with pytest.raises(ValueError, match='WITNESS_WINDOWS_REPARSE_OR_NOT_DIRECTORY'):
        store.capture(b'blocked')
    assert {path.name for path in store.root.iterdir()} == {'witness-store', prior + '.obj'}
    assert (store.root / (prior + '.obj')).read_bytes() == b'prior evidence'


def test_windows_refuses_identity_mismatch_after_write(captured, tmp_path, monkeypatch):
    api, store, prior = captured
    other = tmp_path / 'other'
    other.mkdir()
    fsync = os.fsync

    def sync_and_change_identity(fd):
        fsync(fd)
        api.changed.add(str(store.root))

    monkeypatch.setattr(windows.os, 'fsync', sync_and_change_identity)
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        store.capture(b'written only through the original handle')
    assert not api.directories
    assert not list(other.iterdir())
    assert (store.root / (prior + '.obj')).read_bytes() == b'prior evidence'


@pytest.mark.parametrize('component', ['target', 'parent'])
def test_windows_backup_refuses_unprotected_destination(captured, tmp_path, component):
    api, source, prior = captured
    parent = tmp_path / 'destination'
    root = parent / 'backup'
    root.mkdir(parents=True)
    target = witness.WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'existing').write_bytes(b'unrelated')
    before = tuple(inventory(path) for path in (source.root, root, other))
    api.blocked.add(str(root if component == 'target' else parent))
    pin = witness.digest(witness.canonical([prior]))
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        source.backup(target, [prior], pin)
    assert not api.directories
    assert tuple(inventory(path) for path in (source.root, root, other)) == before
    assert source.read(prior) == b'prior evidence'


def test_windows_backup_keeps_both_chains_protected(captured, tmp_path):
    api, source, prior = captured
    root = tmp_path / 'destination' / 'backup'
    root.mkdir(parents=True)
    target = witness.WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)
    required = {str(path) for store in (source, target)
                for path in (store.root, *store.root.parents)}

    def check_protection():
        assert set(api.directories.values()) == required

    api.before_create = check_protection
    source.backup(target, [prior], witness.digest(witness.canonical([prior])))
    assert target.read(prior) == source.read(prior) == b'prior evidence'
    assert not api.directories


def test_windows_releases_protection_when_write_fails(captured, monkeypatch):
    api, store, prior = captured

    def fail_sync(fd):
        raise OSError('simulated flush failure')

    monkeypatch.setattr(windows.os, 'fsync', fail_sync)
    with pytest.raises(OSError, match='simulated flush failure'):
        store.capture(b'failed flush')
    assert not api.directories
    assert store.read(prior) == b'prior evidence'
