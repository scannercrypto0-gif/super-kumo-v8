"""Verify the base requirements for the Saturday bundle without network or writes."""

import argparse
import ast
import os
from pathlib import Path, PureWindowsPath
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
from aql.warehouse.research_inventory import deny_socket, owner_path, refuse_pending_commit
from aql.warehouse.storage import need, safe
from tools.atlas_daily_health_evidence import verify_daily_success
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.btc_pipeline_proof import END, START, read_slice
from tools.btc_market_chunks import read_points
from tools.merge_readiness.run_acceptance import verify_accepted_core_bytes


def local_main(repo=REPO):
    command = ['git', '--no-optional-locks', '-C', str(repo), 'rev-parse']
    env = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    pins = []
    for ref in ('HEAD', 'refs/remotes/origin/main'):
        result = subprocess.run([*command, '--verify', ref + '^{commit}'], capture_output=True,
                                text=True, timeout=10, env=env, check=False)
        head = result.stdout.strip()
        if result.returncode or not re.fullmatch(r'[a-f0-9]{40}', head):
            return 'UNKNOWN', f'{ref} unavailable offline'
        pins.append(head)
    if pins[0] != pins[1]:
        return 'FAIL', f'checkout {pins[0]} differs from cached main {pins[1]}'
    return 'PASS', f'checkout matches cached main {pins[0]}; remote freshness unverified offline'


def inventory(store):
    refuse_pending_commit(store)
    try:
        bars, gaps = read_slice(store, START, END)
        need(not gaps and len(bars) == (END - START) // 60_000, 'PREFLIGHT_BTC_COVERAGE')
    finally:
        refuse_pending_commit(store)
    return 'PASS', f'{len(bars)} verified BTC minutes in the research window'


def check(label, operation):
    try:
        status, reason = operation()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, SyntaxError) as exc:
        status, reason = 'FAIL', (str(exc).splitlines() or [type(exc).__name__])[0]
    print(f'{status} {label}: {reason}')
    return status


def disk(atlas):
    free = disk_usage(atlas).free
    return ('PASS' if free > RESERVE_BYTES else 'FAIL'), f'{free} free bytes; reserve {RESERVE_BYTES}'


def collector_evidence(parameters):
    if not all(value is not None for value in parameters):
        return 'UNKNOWN', 'collector state, policy, policy pin, source day and receipt pin required'
    result = verify_daily_success(*parameters)
    need(result['status'] == 'VERIFIED', 'PREFLIGHT_COLLECTOR_UNVERIFIED')
    return 'PASS', f"verified collector receipt for {result['source_day_ms']}"


def macro_store(path):
    need(safe(path).is_dir(), 'PREFLIGHT_MACRO_STORE_MISSING')
    count = sum(1 for _ in read_points(path))
    need(count > 0, 'PREFLIGHT_MACRO_STORE_EMPTY')
    return 'PASS', f'{count} validated public observations'


def entrypoints(repo=REPO):
    for relative in ('tools/ATLAS-WAREHOUSE-NINE.ps1', 'tools/ATLAS-SATURDAY-BUNDLE.ps1'):
        need(safe(repo / relative).is_file(), f'PREFLIGHT_LAUNCHER_MISSING {relative}')
    for relative in ('tests/test_g1_completion.py', 'tests/test_research_warehouse_plan.py',
                     'tests/test_atlas_saturday_bundle.py', 'tools/btc_research_backtest.py',
                     'tools/warehouse_nine.py', 'tools/btc_market_capture.py'):
        path = safe(repo / relative)
        ast.parse(path.read_bytes(), filename=relative)
    return 'PASS', 'launchers present; selected Python entry points and tests parse without importing'


def run(atlas, *, collector=(None,) * 5):
    if not atlas.is_dir():
        print('FAIL E: E_DRIVE_OR_ATLAS_MISSING')
        return 2
    checks = [
        ('E:', lambda: disk(atlas)),
        ('warehouse', lambda: inventory(HistoricalWarehouse(atlas / 'DataWarehouse'))),
        ('Holdout', lambda: ('PASS' if HOLDOUT_START_MS == 1795392000000 else 'FAIL',
                             str(HOLDOUT_START_MS))),
        ('pinned files', lambda: ('PASS', f"{verify_accepted_core_bytes()['exact_accepted_files']} accepted files matched")),
        ('collector evidence', lambda: collector_evidence(collector)),
        ('macro store', lambda: macro_store(atlas / 'MacroStore')),
        ('main SHA', local_main),
        ('entry points', entrypoints),
    ]
    states = [check(label, operation) for label, operation in checks]
    if any(status != 'PASS' for status in states):
        print('STOP PREFLIGHT_BASE_REQUIREMENTS')
        return 2
    return 0


def atlas_path(value):
    path = owner_path(value)
    need(PureWindowsPath(path).is_relative_to(PureWindowsPath('E:/ATLAS')),
         'PREFLIGHT_ATLAS_PATH_REQUIRED')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collector-state')
    parser.add_argument('--collector-policy')
    parser.add_argument('--collector-policy-pin')
    parser.add_argument('--collector-source-day-ms', type=int)
    parser.add_argument('--collector-receipt-pin')
    args = parser.parse_args()
    if sys.platform != 'win32' or not Path('E:/').is_dir():
        print('STOP E_DRIVE_MISSING')
        return 2
    sys.addaudithook(deny_socket)
    try:
        atlas = atlas_path('E:/ATLAS')
        atlas_path(REPO)
        warehouse = atlas / 'DataWarehouse'
        paths = [atlas_path(value) if value else None
                 for value in (args.collector_state, args.collector_policy)]
        need(all(path is None or not path.is_relative_to(warehouse) for path in paths),
             'PREFLIGHT_COLLECTOR_INSIDE_WAREHOUSE')
        return run(atlas, collector=(*paths, args.collector_policy_pin,
                                    args.collector_source_day_ms, args.collector_receipt_pin))
    except (OSError, ValueError) as exc:
        print(f'STOP {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
