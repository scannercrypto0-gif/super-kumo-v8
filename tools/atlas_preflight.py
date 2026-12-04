"""Verify the base requirements for the Saturday bundle without network or writes."""

import argparse
import ast
from hashlib import file_digest
import os
from pathlib import Path, PureWindowsPath
import re
from shutil import disk_usage
import subprocess
import sys

NINE_STEPS = {'trial': ('trial', ()), 'full-eth': ('backfill', ('ETHUSDT',)),
              'continue': ('continue', ())}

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
from tools.warehouse_nine import check_prerequisites


def local_checkout(repo, expected_head):
    need(isinstance(expected_head, str) and re.fullmatch(r'[a-f0-9]{40}', expected_head),
         'PREFLIGHT_RELEASE_PIN_REQUIRED')
    command = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', str(repo)]
    env = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
    env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')

    def git(*args):
        result = subprocess.run([*command, *args], capture_output=True, text=True, timeout=30,
                                env=env, check=False)
        need(result.returncode == 0, 'PREFLIGHT_CHECKOUT_UNAVAILABLE')
        return result.stdout.strip()

    need(Path(git('rev-parse', '--show-toplevel')).resolve() == repo.resolve(),
         'PREFLIGHT_CHECKOUT_ROOT_MISMATCH')
    need(git('rev-parse', '--verify', 'HEAD') == expected_head, 'PREFLIGHT_CHECKOUT_HEAD_MISMATCH')
    need(not re.search(r'^[a-zS] ', git('ls-files', '-v'), re.M),
         'PREFLIGHT_CHECKOUT_INDEX_FLAGS')
    need(not git('status', '--porcelain=v1', '--untracked-files=all', '--ignored'),
         'PREFLIGHT_CHECKOUT_DIRTY')
    return 'PASS', f'clean checkout matches owner-supplied release {expected_head}'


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


def macro_capture_destination(path):
    path = safe(path)
    if not path.exists():
        return 'PASS', 'MacroStore will be created by the opted-in capture'
    need(path.is_dir(), 'PREFLIGHT_MACRO_STORE_NOT_DIRECTORY')
    count = sum(1 for _ in read_points(path))
    return 'PASS', f'{count} validated existing observations; empty is eligible for initial capture'


def entrypoints(repo, steps):
    launchers = ['tools/ATLAS-SATURDAY-BUNDLE.ps1', 'tools/atlas-owner-runtime.ps1']
    modules = ['tools/atlas_preflight.py', 'tools/atlas_holdout.py',
               'tools/merge_readiness/run_acceptance.py']
    if NINE_STEPS.keys() & set(steps):
        launchers += ['tools/ATLAS-WAREHOUSE-AUTH.ps1', 'tools/ATLAS-WAREHOUSE-NINE.ps1']
        modules += ['tools/warehouse_nine.py', 'src/aql/warehouse/runner.py',
                    'src/aql/warehouse/resume.py', 'src/aql/warehouse/source.py',
                    'src/aql/warehouse/gap_registry.py', 'src/aql/warehouse/september_correction.py']
    if 'backtest' in steps:
        modules += ['tools/atlas_daily_health_evidence.py', 'tools/btc_pipeline_proof.py',
                    'tools/btc_research_backtest.py', 'src/aql/warehouse/research_inventory.py']
    if 'fred' in steps:
        modules += ['tools/btc_market_capture.py', 'tools/btc_market_chunks.py',
                    'src/aql/observation/market_state.py']
    for relative in launchers:
        need(safe(repo / relative).is_file(), f'PREFLIGHT_LAUNCHER_MISSING {relative}')
    for relative in modules:
        ast.parse(safe(repo / relative).read_bytes(), filename=relative)
    return 'PASS', 'selected launchers and Python dependencies present'


def nine_prerequisites(atlas, step):
    mode, symbols = NINE_STEPS[step]
    check_prerequisites(atlas, mode, symbols=symbols)
    return 'PASS', 'scoped authority, required ETH evidence and retained archive census verified'


def run(atlas, *, steps, expected_head, repo=REPO, collector=(None,) * 5):
    if not atlas.is_dir():
        print('FAIL E: E_DRIVE_OR_ATLAS_MISSING')
        return 2
    need(steps and set(steps) <= {'backtest', 'fred', *NINE_STEPS}
         and len(NINE_STEPS.keys() & set(steps)) <= 1, 'PREFLIGHT_STEP_SCOPE')
    checks = [
        ('E:', lambda: disk(atlas)),
        ('Holdout', lambda: ('PASS' if HOLDOUT_START_MS == 1795392000000 else 'FAIL',
                             str(HOLDOUT_START_MS))),
        ('checkout', lambda: local_checkout(repo, expected_head)),
        ('pinned files', lambda: ('PASS', f"{verify_accepted_core_bytes()['exact_accepted_files']} accepted files matched")),
        ('entry points', lambda: entrypoints(repo, steps)),
    ]
    for step in NINE_STEPS.keys() & set(steps):
        label = 'ETH trial' if step == 'trial' else step
        checks.append((label, lambda: nine_prerequisites(atlas, step)))
    if 'backtest' in steps:
        checks.extend([
            ('collector evidence', lambda: collector_evidence(collector)),
            ('warehouse', lambda: inventory(HistoricalWarehouse(atlas / 'DataWarehouse'))),
        ])
    if 'fred' in steps:
        checks.append(('FRED destination', lambda: macro_capture_destination(atlas / 'MacroStore')))
    for label, operation in checks:
        if check(label, operation) != 'PASS':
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
    parser.add_argument('--step', action='append', required=True, choices=(*NINE_STEPS, 'backtest', 'fred'))
    parser.add_argument('--expected-head', required=True)
    parser.add_argument('--python-sha256', required=True)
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
        need(atlas_path(REPO) == atlas / 'super-kumo-v8', 'PREFLIGHT_CHECKOUT_PATH')
        python = atlas_path(sys.executable)
        need(python == Path(sys._base_executable) and re.fullmatch(r'[0-9a-fA-F]{64}', args.python_sha256),
             'PREFLIGHT_PYTHON_PIN_REQUIRED')
        with python.open('rb') as stream:
            need(file_digest(stream, 'sha256').hexdigest() == args.python_sha256.lower(),
                 'PREFLIGHT_PYTHON_HASH_MISMATCH')
        warehouse = atlas / 'DataWarehouse'
        values = (args.collector_state, args.collector_policy) if 'backtest' in args.step else (None, None)
        paths = [atlas_path(value) if value else None for value in values]
        need(all(path is None or not path.is_relative_to(warehouse) for path in paths),
             'PREFLIGHT_COLLECTOR_INSIDE_WAREHOUSE')
        return run(atlas, steps=args.step, expected_head=args.expected_head,
                   collector=(*paths, args.collector_policy_pin,
                                    args.collector_source_day_ms, args.collector_receipt_pin))
    except (OSError, ValueError) as exc:
        print(f'STOP {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
