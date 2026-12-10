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

    def open_root(self, anchor):
        return os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def open_relative(self, parent, name, *, directory=False, create=False):
        if directory:
            flags = os.O_RDONLY | os.O_DIRECTORY
        elif create:
            self.before_create()
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        else:
            flags = os.O_RDONLY
        return os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)

    def information(self, handle):
        import stat

        info = os.fstat(handle)
        identity = info.st_dev, info.st_ino
        attributes = windows.DIRECTORY if stat.S_ISDIR(info.st_mode) else 0
        if identity in self.reparse:
            attributes |= windows.REPARSE_POINT
        return identity, attributes, info.st_nlink, info.st_size

    def into_fd(self, handle, *, create):
        return handle

    def close(self, handle):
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


@pytest.mark.parametrize('component', ['root', 'parent'])
def test_windows_refuses_component_swap_before_write(captured, tmp_path, component):
    api, store, prior = captured
    root = store.root
    moved = tmp_path / 'moved'
    victim = root if component == 'root' else root.parent
    previous = moved if component == 'root' else moved / root.name

    def swap():
        victim.rename(moved)
        root.mkdir(parents=True)

    api.before_create = swap
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        store.capture(b'must not enter replacement')
    assert not list(root.iterdir())
    assert (previous / (prior + '.obj')).read_bytes() == b'prior evidence'


def test_windows_refuses_reparse_component(captured):
    api, store, prior = captured
    parent = store.root.parent.stat()
    api.reparse.add((parent.st_dev, parent.st_ino))
    with pytest.raises(ValueError, match='WITNESS_WINDOWS_REPARSE_OR_NOT_DIRECTORY'):
        store.capture(b'blocked')
    assert {path.name for path in store.root.iterdir()} == {'witness-store', prior + '.obj'}
    assert (store.root / (prior + '.obj')).read_bytes() == b'prior evidence'


def test_windows_refuses_identity_mismatch_after_write(captured, tmp_path, monkeypatch):
    _, store, prior = captured
    root, moved = store.root, tmp_path / 'moved'
    fsync = os.fsync

    def sync_and_swap(fd):
        fsync(fd)
        root.rename(moved)
        root.mkdir()

    monkeypatch.setattr(windows.os, 'fsync', sync_and_swap)
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        store.capture(b'written only through the original handle')
    assert not list(root.iterdir())
    assert (moved / (prior + '.obj')).read_bytes() == b'prior evidence'


def test_windows_backup_refuses_replacement_destination(captured, tmp_path):
    api, source, prior = captured
    root, moved = tmp_path / 'backup', tmp_path / 'moved-backup'
    root.mkdir()
    backup = witness.WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)

    def swap():
        root.rename(moved)
        root.mkdir()

    api.before_create = swap
    inventory_pin = witness.digest(witness.canonical([prior]))
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        source.backup(backup, [prior], inventory_pin)
    assert not list(root.iterdir())
    assert source.read(prior) == b'prior evidence'
    assert (moved / 'witness-store').is_file()
