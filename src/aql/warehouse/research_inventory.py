"""Local path and Holdout-safe warehouse fingerprint for research tools."""

from datetime import date
import hashlib
from pathlib import Path, PureWindowsPath
import re

from .storage import canonical, need, safe
from tools.atlas_holdout import HOLDOUT_START_MS

DAY_MS = 86_400_000
EPOCH = date(1970, 1, 1)


def owner_path(value):
    win = PureWindowsPath(value)
    path = Path(value)
    need(win.drive.casefold() == 'e:' and win.is_absolute() and path.is_absolute(),
         'RESEARCH_OWNER_PATH_REQUIRES_E_DRIVE')
    return safe(path)


def deny_socket(event, _args):
    if event.startswith('socket.'):
        raise RuntimeError('RESEARCH_SOCKET_DENIED')


def scoped_inventory(warehouse):
    """Census all BTC-owned paths; hash bytes only of dated pre-Holdout shards.

    Raw objects, undated files, SQLite sidecars and later shards are metadata
    only. A canonical daily shard's name determines its UTC partition.
    """
    need(warehouse.root.is_dir(), 'RESEARCH_WAREHOUSE_REQUIRED')
    digest = hashlib.sha256()
    for path in sorted(warehouse._owned_paths()):
        relative = path.relative_to(warehouse.root)
        if path.is_dir():
            item = [relative.as_posix(), 'directory']
        else:
            info = path.stat()
            need(path.is_file() and info.st_nlink == 1, 'RESEARCH_INVENTORY_FILE')
            item = [relative.as_posix(), info.st_size, 'metadata-only']
            if (len(relative.parts) == 2 and relative.parts[0] == 'bars'
                    and re.fullmatch(r'\d{4}-\d{2}-\d{2}\.sqlite', path.name)):
                day_end = ((date.fromisoformat(path.stem) - EPOCH).days + 1) * DAY_MS
                if day_end <= HOLDOUT_START_MS:
                    with path.open('rb') as stream:
                        item[-1] = hashlib.file_digest(stream, 'sha256').hexdigest()
        digest.update(canonical(item) + b'\n')
    return digest.hexdigest()
