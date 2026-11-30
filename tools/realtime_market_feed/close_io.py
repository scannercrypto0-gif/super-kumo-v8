"""Minimal pinned I/O for the forward launcher, with no research imports."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile

from tools.realtime_market_feed.native_consumers import _safe_generated_path


def read(path, pin):
    path = _safe_generated_path(path, generated=False)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("FORWARD_FILE_SCOPE")
    with path.open("rb") as handle:
        raw = handle.read(65537)
    if not 0 < len(raw) <= 65536 or sha256(raw).hexdigest() != pin:
        raise ValueError("FORWARD_FILE_PIN")
    return json.loads(raw)


def write_immutable(path, raw):
    path = _safe_generated_path(path, generated=False)
    fd, temporary = tempfile.mkstemp(prefix=".close-pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            path = _safe_generated_path(path, generated=False)
            if not path.is_file() or path.stat().st_size != len(raw) or path.read_bytes() != raw:
                raise ValueError("FORWARD_OUTPUT_CONFLICT")
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def exclusive(root):
    path = _safe_generated_path(root / "forward.lock", generated=False)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, path.lstat()):
            raise ValueError("FORWARD_LOCK_SCOPE")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
