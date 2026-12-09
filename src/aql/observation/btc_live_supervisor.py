"""Native clock and bounded automatic segment rotation for the live collector."""

from contextlib import contextmanager
from pathlib import Path
import stat
import sys
import time

from aql.observation.btc_live_continuous import collect_stream
from aql.observation.btc_live_retention import LEASE_NAME
from aql.observation.btc_live_segment import _safe_root
from aql.observation.btc_live_transport import connect_public_stream
from aql.observation.btc_live_windows_clock import acquire_windows_clock
from aql.warehouse.storage import need


@contextmanager
def _exclusive(root):
    import msvcrt

    path = root / LEASE_NAME
    if path.exists() or path.is_symlink():
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and not getattr(info, 'st_file_attributes', 0) & 0x400, 'LIVE_LEASE_SCOPE')
    # Lock an agreed byte even if the file is empty. The OS releases the lock
    # on process death. The lease file itself remains and is never removed.
    with path.open('a+b') as file:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def collect_windows(root, *, history_root, prior_segments, prior_segments_pin,
                    clock_executable, clock_executable_sha256, approved_clock_source, plan, plan_pin, stop):
    """Rotate a bounded number of segments under native time and one writer lease."""
    need(sys.platform == 'win32', 'LIVE_WINDOWS_REQUIRED')
    need(type(plan) is dict and 'backup_root' in plan and plan.get('dated_layout') is True, 'LIVE_BACKUP_AND_LAYOUT_REQUIRED')
    candidate, history = Path(root), Path(history_root)
    need(candidate.is_absolute() and history.is_absolute()
         and '..' not in candidate.parts and '..' not in history.parts
         and not candidate.is_relative_to(history) and not history.is_relative_to(candidate),
         'LIVE_WAREHOUSE_OVERLAP')
    root = _safe_root(candidate)

    def measure(session):
        return acquire_windows_clock(clock_executable, executable_sha256=clock_executable_sha256,
                                     approved_source=approved_clock_source, session=session)

    with _exclusive(root):
        return collect_stream(root, history_root=history, prior_segments=prior_segments,
                              prior_segments_pin=prior_segments_pin, plan=plan, plan_pin=plan_pin,
                              measure=measure, connect=connect_public_stream, utc_ns=time.time_ns,
                              monotonic_ns=time.monotonic_ns, sleep=time.sleep, stop=stop)
