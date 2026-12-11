"""Obtain a bounded measurement from an authorized Windows domain time client."""

from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from aql.observation.btc_live_segment import _safe_root
from aql.warehouse.storage import need

MAX_STATUS_BYTES = 16 * 1024
MAX_SYNC_AGE_S = Decimal(300)
SECONDS = re.compile(r'[+-]?\d{1,4}(?:\.\d{1,12})?s')


def _field(text, name):
    fields = re.findall(r'^' + re.escape(name) + r':\s+([^\r\n]+)$', text, re.MULTILINE)
    need(len(fields) == 1, 'INVALID CLOCK')
    return fields[0].strip()


def _seconds(text, name):
    value = _field(text, name)
    need(SECONDS.fullmatch(value), 'INVALID CLOCK')
    return Decimal(value[:-1])


def _record(configuration, status, source, session, utc_ns, monotonic_ns, elapsed_ns):
    need(re.search(r'^Type:\s+NT5DS\s+\(Policy\)$', configuration, re.M) is not None
         and _field(status, 'Source') == source
         and _field(status, 'Leap Indicator') == '0(no warning)'
         and _field(status, 'Last Sync Error').split()[0] == '0'
         and 1 <= int(_field(status, 'Stratum').split()[0]) <= 15, 'INVALID CLOCK')
    root_delay = _seconds(status, 'Root Delay')
    dispersion = _seconds(status, 'Root Dispersion')
    age = _seconds(status, 'Time since Last Good Sync Time')
    need(root_delay >= 0 and dispersion >= 0 and 0 <= age <= MAX_SYNC_AGE_S
         and 0 <= elapsed_ns <= 250_000_000, 'INVALID CLOCK')
    offset = _seconds(status, 'Phase Offset') * 1_000_000
    # Include the entire local acquisition interval, root uncertainty and
    # up to the allowed clock drift over the reported time since last sync.
    uncertainty = (dispersion + root_delay / 2) * 1_000_000
    uncertainty += Decimal(elapsed_ns) / 1000 + age * Decimal(100_000) / 300
    return dict(source=source, synchronized=True, measurement=dict(
        session=session, utc_ns=utc_ns, monotonic_ns=monotonic_ns,
        offset_us=int(offset), uncertainty_us=int(uncertainty.to_integral_value(rounding=ROUND_CEILING)) + 1))


def acquire_windows_clock(executable, *, executable_sha256, approved_source, session):
    """Use the pinned OS tool; accept only policy-managed domain time evidence."""
    need(sys.platform == 'win32' and type(approved_source) is str
         and re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+', approved_source), 'INVALID CLOCK')
    executable = Path(executable)
    _safe_root(executable.parent)
    info = executable.lstat()
    need(executable.name.lower() == 'w32tm.exe' and stat.S_ISREG(info.st_mode)
         and not getattr(info, 'st_file_attributes', 0) & 0x400
         and 0 < info.st_size < 4 * 1024 * 1024
         and sha256(executable.read_bytes()).hexdigest() == executable_sha256, 'INVALID CLOCK')

    def query(*args):
        result = subprocess.run([str(executable), '/query', *args], capture_output=True,
                                check=True, timeout=2)
        need(0 < len(result.stdout) <= MAX_STATUS_BYTES, 'INVALID CLOCK')
        return result.stdout.decode('ascii').replace('\r\n', '\n')

    configuration = query('/configuration')
    beginning = time.monotonic_ns()
    status = query('/status', '/verbose')
    utc = time.time_ns()
    finished = time.monotonic_ns()
    return _record(configuration, status, approved_source, session, utc, finished, finished - beginning)
