"""Native clock and bounded automatic segment rotation for the live collector."""

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import stat
import subprocess
import sys
import time
from uuid import uuid4

from aql.observation.btc_live_capture_session import capture_session
from aql.observation.btc_live_clock import Measurement, ObservationClock
from aql.observation.btc_live_retention import LEASE_NAME, restart_manifest
from aql.observation.btc_live_segment import _create, _safe_root
from aql.observation.btc_live_transport import connect_public_stream
from aql.observation.btc_live_windows_clock import acquire_windows_clock
from aql.warehouse.storage import canonical, need, seal

MAX_ROTATIONS = 24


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


def _rotate(root, *, history_root, prior_segments, prior_segments_pin,
            measure, connect, utc_ns, monotonic_ns, sleep, stop):
    need(seal(canonical(prior_segments)) == prior_segments_pin, 'LIVE_RESTART_INVENTORY_PIN')
    current = dict(prior_segments)
    attempts = deque()
    clock = ObservationClock()
    session = uuid4().hex
    for _ in range(MAX_ROTATIONS):
        if stop():
            return current
        identity = uuid4().hex
        try:
            record = measure(session)
            clock.check_measurement(Measurement(**record['measurement']))
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            previous = clock.measurement
            evidence = dict(status='INVALID_CLOCK', clock_session=session,
                            unverified_since_utc_ns=previous.utc_ns if previous is not None else None)
            _create(root / f'{identity}.clock-failure.json', canonical(evidence))
            raise
        manifest = capture_session(
            root, history_root=history_root, run_id=uuid4().hex, segment_id=identity,
            clock_record=record, clock_record_pin=seal(canonical(record)),
            approved_clock_source=record['source'], prior_segments=current,
            prior_segments_pin=seal(canonical(current)), started_utc=datetime.now(timezone.utc).isoformat(),
            connect=connect, utc_ns=utc_ns, monotonic_ns=monotonic_ns, sleep=sleep, stop=stop,
            attempt_history=attempts)
        current[identity] = manifest['segment_sha256']
    return current


def collect_windows(root, *, history_root, prior_segments, prior_segments_pin,
                    clock_executable, clock_executable_sha256, approved_clock_source, stop):
    """Rotate a bounded number of segments under native time and one writer lease."""
    need(sys.platform == 'win32', 'LIVE_WINDOWS_REQUIRED')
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
        restart_manifest(root, run_id='restart-check', prior_segments=prior_segments,
                         prior_segments_pin=prior_segments_pin,
                         started_utc=datetime.now(timezone.utc).isoformat())
        return _rotate(root, history_root=history, prior_segments=prior_segments,
                       prior_segments_pin=prior_segments_pin, measure=measure,
                       connect=connect_public_stream, utc_ns=time.time_ns,
                       monotonic_ns=time.monotonic_ns, sleep=time.sleep, stop=stop)
