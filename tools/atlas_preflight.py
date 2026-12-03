"""Inspect local Saturday prerequisites. No downloads or file publication."""

import argparse
from importlib import import_module
import os
from pathlib import Path
import re
from shutil import disk_usage
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(REPO / 'src'), str(REPO)]

from aql.research_warehouse_plan import RESERVE_BYTES
from aql.warehouse.engine import HistoricalWarehouse
from aql.warehouse.storage import need, safe
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.merge_readiness.run_acceptance import verify_accepted_core_bytes


def local_main():
    result = subprocess.run(
        ['git', '--no-optional-locks', '-C', str(REPO), 'rev-parse', '--verify',
         'refs/remotes/origin/main^{commit}'], capture_output=True, text=True, timeout=10,
        env=dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL=''), check=False)
    head = result.stdout.strip()
    if result.returncode or not re.fullmatch(r'[a-f0-9]{40}', head):
        return 'UNKNOWN', 'cached origin/main unavailable'
    return 'PASS', f'cached origin/main {head}; remote freshness unverified offline'


def inventory(root):
    store = HistoricalWarehouse(root)
    need(store.root.is_dir(), "PREFLIGHT_WAREHOUSE_MISSING")
    count = sum(1 for _ in store._owned_paths())
    return 'PASS', f'{count} BTC-owned inventory paths readable as metadata'


def check(label, operation):
    try:
        status, reason = operation()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        status, reason = 'FAIL', str(exc).splitlines()[0]
    print(f'{status} {label}: {reason}')
    return status


def disk(atlas):
    free = disk_usage(atlas).free
    return ('PASS' if free > RESERVE_BYTES else 'FAIL'), f'{free} free bytes; reserve {RESERVE_BYTES}'


def presence(path, *, file=False):
    if path is None:
        return 'UNKNOWN', 'no collector evidence file supplied'
    exists = safe(path).is_file() if file else safe(path).is_dir()
    return ('PASS', 'present; contents not attested') if exists else ('UNKNOWN', 'path not found')


def imports():
    for module in ('tests.test_g1_completion', 'tests.test_research_warehouse_plan',
                   'tests.test_atlas_saturday_bundle'):
        try:
            import_module(module)
        except ImportError as exc:
            return 'FAIL', f'import failed: {exc.name}'
    return 'PASS', 'selected test modules imported; tests not executed'


def run(atlas, *, collector=None):
    if not atlas.is_dir():
        print('FAIL E: E_DRIVE_OR_ATLAS_MISSING')
        return 2
    checks = [
        ('E:', lambda: disk(atlas)),
        ('warehouse', lambda: inventory(atlas / 'DataWarehouse')),
        ('Holdout', lambda: ('PASS' if HOLDOUT_START_MS == 1795392000000 else 'FAIL',
                             str(HOLDOUT_START_MS))),
        ('pinned files', lambda: ('PASS', f"{verify_accepted_core_bytes()['exact_accepted_files']} accepted files matched")),
        ('collector evidence', lambda: presence(collector, file=True)),
        ('macro store', lambda: presence(atlas / 'MacroStore')),
        ('main SHA', local_main),
        ('test imports', imports),
    ]
    states = [check(label, operation) for label, operation in checks]
    return 2 if 'FAIL' in states else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collector-evidence', type=Path)
    args = parser.parse_args()
    if sys.platform != 'win32' or not Path('E:/').is_dir():
        print('STOP E_DRIVE_MISSING')
        return 2
    atlas = safe(Path('E:/ATLAS'))
    collector = safe(args.collector_evidence) if args.collector_evidence else None
    need(collector is None or (collector.resolve(strict=False) == collector
                              and collector.is_relative_to(atlas)
                              and not collector.is_relative_to(atlas / 'DataWarehouse')),
         'PREFLIGHT_COLLECTOR_E_PATH_REQUIRED')

    def deny_socket(event, _):
        if event.startswith('socket.'):
            raise RuntimeError('PREFLIGHT_SOCKET_DENIED')

    sys.addaudithook(deny_socket)
    return run(atlas, collector=collector)


if __name__ == '__main__':
    raise SystemExit(main())
