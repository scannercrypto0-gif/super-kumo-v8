"""One approved Windows 016 handoff; foreground, no scheduler or warehouse imports.

Waits for old feed processes, consumes one durable source authorization, starts
one bounded NEW 24h feed, observes two native monitor cycles, then restarts only
the monitor. Three metadata observations maximum; later staleness is preserved.
No 24h, live Registry, worker-health or operational-audit acceptance is implied.
"""
import argparse
import json
import importlib.util
import zipfile
import math
import os
from pathlib import Path
import re
import stat
import queue
import threading
import shutil
import subprocess
import sys
import time
import uuid

import atlas_daily_status as daily_status
import atlas_early_observation as early
import atlas_operational_016 as operational
import atlas_ops_watchdog as wd
from atlas_producer_report_adapter import realtime

BASE = Path('E:/ATLAS/MCP/operational-016')
WAREHOUSE = Path('E:/ATLAS/DataWarehouse')
OLD_CAPTURE = Path('E:/ATLAS/realtime-market-feed-24h-eab5-20261128-085213')
AUTH = 'https://github.com/scannercrypto0-gif/super-kumo-v8/issues/205#issuecomment-7240554291'
SOURCE_AUTH = 'https://github.com/scannercrypto0-gif/super-kumo-v8/issues/205#issuecomment-7239944212'
HISTORY = 'fa6aa2ca76dfc04199326cf877311ce94674874f4b4887dc064053cc184f5a64'
ORIGINAL = '26cc88f3021b93cbf6e00ca7b30beab076d84452858e4b54b63cec9fd70c8992'
CATALOG = '2686d50c7c2b79e1018ae3a23d2720e8960f131c13a2d516f8a8419eac525f44'
WAREHOUSE_RECEIPT = '35a90e373d20be9c14e82fc940fd7b26e02114e9f6df240e4ab550002f014364'
REGISTRY = '02116d447e4eb47d85e256f1b24f398f60702c2ca66661b02d37702206a24a40'
ZIP = '84817af9170419ca0b7e48128069e2afbe64b01db00aedc3c6cac3944b849039'
DAILY_CODE = 'a83a6f780e151dbd93a63b93e19a38be5a82665dfa1a38888add4a8695b04274'
DAILY_CONFIG = 'a52ede38c0378d24e3531dcce5fe7999245895e0581aed22acd3b20d1e2cdfcb'
STATUS_CONFIG = 'cc8d5ef5a36761d5f29469f7b74f8d255803af8c9d90942e360ada78ad9e53bc'
STATUS_ID = 'aba58539c7ffc6e6'


def utc_ms():
    return time.time_ns() // 1_000_000


def run_checked(args, *, cwd=None, env=None, timeout=30, bound=65536):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                            text=True, timeout=timeout, check=False)
    early.require(result.returncode == 0 and len(result.stdout) <= bound
                  and len(result.stderr) <= bound, 'HOST_CHILD_PREFLIGHT_FAILED')
    return result.stdout


def feed_processes():
    # Static read-only CIM query; never echo private command lines.
    command = r"""$ErrorActionPreference='Stop'; $p=@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {$_.Name -match '^(python[0-9.]*|pythonw|py)\.exe$'} | ForEach-Object {if(-not $_.CommandLine){throw 'PROCESS_ARGUMENTS_UNAVAILABLE'}; if($_.CommandLine -match 'tools\.realtime_market_feed\.service'){[int]$_.ProcessId}}); ConvertTo-Json -InputObject $p -Compress"""
    raw = run_checked(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command])
    value = json.loads(raw)
    early.require(type(value) is list and all(type(p) is int and p > 0 for p in value),
                  'HOST_CIM_RESULT_INVALID')
    return value


def parse_clock(text):
    # Exact four-sample formula from atlas_ws_resilience_windows.ps1 Measure-ClockSamples.
    lines = [line.strip() for line in text.splitlines()]
    offsets = [abs(float(m[2])) + abs(float(m[1])) / 2 for line in lines
               if (m := re.search(r'd:([+-][0-9.]+)s\s+o:([+-][0-9.]+)s', line))]
    delays = [abs(float(m[1])) / 2 for line in lines
              if (m := re.search(r'^Root Delay:.*\(([+-]?[0-9.]+)s\)', line))]
    dispersion = [abs(float(m[1])) for line in lines
                  if (m := re.search(r'^Root Dispersion:.*\(([+-]?[0-9.]+)s\)', line))]
    leap = sum(bool(re.search(r'^Leap Indicator: 0(?:\D|$)', line)) for line in lines)
    early.require(len(offsets) == len(delays) == len(dispersion) == leap == 4,
                  'HOST_CLOCK_SAMPLE_INVALID')
    uncertainty = math.ceil(20 + 1000 * (max(offsets) + max(delays) + max(dispersion)))
    early.require(uncertainty <= 250, 'HOST_CLOCK_UNCERTAINTY')
    return dict(checked_ms=utc_ms(), uncertainty_ms=uncertainty, scope='STARTUP_ONLY')


def qualified_clock(notify):
    for attempt in range(1, 4):
        try:
            try:
                raw = run_checked(['w32tm.exe', '/stripchart', '/computer:time.cloudflare.com',
                                   '/samples:4', '/period:1', '/packetinfo'], timeout=15)
            except subprocess.TimeoutExpired: raise ValueError('HOST_CLOCK_PROBE_TIMEOUT')
            except (OSError, ValueError): raise ValueError('HOST_CLOCK_PROBE_FAILED')
            return dict(parse_clock(raw), attempts=attempt, raw_samples=raw,
                        raw_sha256=wd.digest(raw.encode('utf-8')), transcript_encoding='UTF8_CAPTURED_TEXT')
        except ValueError as exc:
            reason = str(exc)
            notify(dict(status='CLOCK_PREFLIGHT_FAILED', attempt=attempt, reason=reason))
            if reason not in {'HOST_CLOCK_SAMPLE_INVALID', 'HOST_CLOCK_PROBE_FAILED', 'HOST_CLOCK_PROBE_TIMEOUT'}:
                raise
            if attempt == 3: raise ValueError('HOST_CLOCK_PREFLIGHT_BLOCKED')
            time.sleep(.5)


def bounded_stderr(stream, path, state, limit=65536):
    # Retain the first bounded diagnostics only; always drain the child pipe.
    with Path(path).open('xb') as target:
        while True:
            raw = stream.read(4096)
            if not raw: break
            raw = raw.encode() if type(raw) is str else raw
            state['observed_bytes'] += len(raw)
            keep = raw[:max(0, limit - state['retained_bytes'])]
            target.write(keep); target.flush(); state['retained_bytes'] += len(keep)
    stream.close()


def new_json(path, value):
    with Path(path).open('xb') as stream:
        stream.write(wd.canonical(value)); stream.flush(); os.fsync(stream.fileno())


def direct_inventory(root):
    entries = []
    for path in Path(root).iterdir():
        early.require(len(entries) < 512, 'HOST_REPORT_ENTRY_BOUND')
        entries.append(path)
    return entries


def evidence_budget(root, reserve=0):
    total = 0; files = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        early.checked_root(directory, 'HOST_EVIDENCE_ROOT')
        early.require(len(dirs) <= 4, 'HOST_EVIDENCE_DIRECTORY_BOUND')
        for name in names:
            try: bits = (Path(directory) / name).lstat()
            except FileNotFoundError: continue  # Concurrent native retention lowers usage.
            files += 1; total += bits.st_size
            early.require(stat.S_ISREG(bits.st_mode) and not (getattr(bits, 'st_file_attributes', 0) & 1024),
                          'HOST_EVIDENCE_LINK')
            early.require(files <= 128 and total + reserve <= 8 * 1024 * 1024, 'HOST_EVIDENCE_BUDGET')
    return total


def exact_bytes(path, expected, bound):
    # Existing JSON reader rejects duplicate keys, links/reparse points and races.
    doc, actual, size = early.read_bounded(path, bound)
    early.require(actual == expected, 'HOST_FREEZE_PIN')
    target = Path(path); early.checked_root(target.parent, 'HOST_FREEZE_PARENT')
    before = target.lstat()
    early.require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                  and not (getattr(before, 'st_file_attributes', 0) & 1024), 'HOST_FREEZE_LINK')
    with target.open('rb') as stream:
        opened = os.fstat(stream.fileno())
        early.require(early._identity(opened) == early._identity(before), 'HOST_FREEZE_REPLACED')
        raw = stream.read(bound + 1)
    early.require(early._identity(target.lstat()) == early._identity(before)
                  and len(raw) == size <= bound and wd.digest(raw) == expected, 'HOST_FREEZE_REPLACED')
    return doc, raw


def freeze_acceptance(evidence, output, inputs, config, result):
    """Freeze three actual native pairs and exact pinned JSON proofs, never DBs."""
    root = Path(evidence) / 'acceptance'; root.mkdir(exist_ok=True)
    early.checked_root(root, 'HOST_ACCEPTANCE_ROOT')
    owned = list(root.iterdir()); pair_name = f"pair-{result['sequence']:012d}.json"
    early.require(not (root / pair_name).exists() and len(list(root.glob('pair-*.json'))) < 3,
                  'HOST_ACCEPTANCE_PAIR_BOUND')
    early.require(len(owned) <= 64 and all(p.is_file() and not p.is_symlink()
                  and p.stat().st_nlink == 1 for p in owned), 'HOST_ACCEPTANCE_FILE_BOUND')
    early.require(sum(p.stat().st_size for p in owned) <= 3 * 1024 * 1024, 'HOST_ACCEPTANCE_BYTE_BOUND')
    out = early.checked_root(output, 'HOST_FREEZE_OUTPUT_ROOT')
    inp = early.checked_root(inputs, 'HOST_FREEZE_INPUT_ROOT')
    early.require(config['input_root'] == str(inp) and config['output_root'] == str(out), 'HOST_FREEZE_CONFIG_ROOT')
    planned = {}; references = {}
    def collect(role, path, pin, bound):
        doc, raw = exact_bytes(path, pin, bound)
        planned[pin] = raw; references[role] = dict(file=pin + '.json', sha256=pin, bytes=len(raw))
        return doc
    names = {}
    for key in ('snapshot_name', 'manifest_name'):
        expected_name = f"early-{result['sequence']:012d}" + ('.json' if key == 'snapshot_name' else '.manifest.json')
        early.require(result[key] == expected_name, 'HOST_FREEZE_NATIVE_NAME'); names[key] = expected_name
    snap = collect('snapshot', out / names['snapshot_name'], result['snapshot_sha256'], early.MAX_FILE_BYTES)
    manifest = collect('manifest', out / names['manifest_name'], result['manifest_sha256'], early.MAX_FILE_BYTES)
    wd.sealed_hash(snap, 'sha256', 'HOST_FREEZE_SNAPSHOT_SEAL')
    wd.sealed_hash(manifest, 'manifest_sha256', 'HOST_FREEZE_MANIFEST_SEAL')
    early.require(snap.get('schema') == early.SCHEMA
                  and manifest.get('schema') == 'atlas.mcp.early-source-manifest.v1'
                  and manifest.get('snapshot_file_sha256') == result['snapshot_sha256']
                  and manifest.get('snapshot_path') == str((out / names['snapshot_name']).absolute()), 'HOST_FREEZE_MANIFEST_BINDING')
    entries = direct_inventory(inp)
    fixed = dict(history=inp / (HISTORY + '.json'), registry=inp / ('snapshot-' + REGISTRY + '.json'))
    for lane in ('history', 'registry', 'daily_source', 'live'):
        item = snap.get('inputs', {}).get(lane, {})
        early.require(item.get('present') is True and type(item.get('file_sha256')) is str
                      and wd.HEX64.fullmatch(item['file_sha256']), 'HOST_FREEZE_INPUT_MISSING')
        pin = item['file_sha256']; bound = early.MAX_HISTORY_TERMINAL_BYTES if lane == 'history' else early.MAX_FILE_BYTES if lane == 'registry' else 8192
        if lane in fixed:
            early.require(config.get('paths', {}).get(lane) == str(fixed[lane]), 'HOST_FREEZE_FIXED_INPUT')
            candidates = [fixed[lane]]
        else:
            prefix = config.get('producer_selectors', {}).get(lane)
            expected = 'daily-' + STATUS_ID + '-' if lane == 'daily_source' else 'realtime-' + config['producer_pins']['live']['run_id'] + '-'
            early.require(prefix == expected, 'HOST_FREEZE_SELECTOR_SCOPE')
            candidates = [p for p in entries if re.fullmatch(re.escape(prefix) + r'[0-9]{1,16}\.json', p.name)]
        matches = []
        for path in candidates:
            _, actual, _ = early.read_bounded(path, bound)
            if actual == pin: matches.append(path)
        early.require(len(matches) == 1, 'HOST_FREEZE_SOURCE_NOT_FOUND')
        collect(lane, matches[0], pin, bound)
        early.require(item.get('bytes') == len(planned[pin]), 'HOST_FREEZE_INPUT_SIZE')
    collect('original_daily', inp / 'daily-38cd0008a93fca70-001795651200000.json', ORIGINAL, 8192)
    collect('source_catalog', WAREHOUSE / 'catalog' / (ZIP + '.json'), CATALOG, 8192)
    collect('warehouse_receipt', WAREHOUSE / 'receipts' / (WAREHOUSE_RECEIPT + '.json'), WAREHOUSE_RECEIPT, 1024 * 1024)
    index = dict(schema='atlas.operational016.acceptance-freeze.v1', sequence=result['sequence'],
        native_snapshot_name=names['snapshot_name'], native_manifest_name=names['manifest_name'],
        config_sha256=wd.digest(wd.canonical(config)), references=references,
        operational_accepted=False, frozen_ms=utc_ms(), trading_authority='NONE')
    index['sha256'] = wd.digest(wd.canonical(index)); index_raw = wd.canonical(index)
    new = {pin: raw for pin, raw in planned.items() if not (root / (pin + '.json')).exists()}
    early.require(len(owned) + len(new) + 1 <= 64
                  and sum(p.stat().st_size for p in owned) + sum(map(len, new.values())) + len(index_raw) <= 3 * 1024 * 1024,
                  'HOST_ACCEPTANCE_BUDGET')
    evidence_budget(evidence, sum(map(len, new.values())) + len(index_raw))
    for pin, raw in planned.items():
        target = root / (pin + '.json')
        if target.exists(): exact_bytes(target, pin, 1024 * 1024)
        else:
            with target.open('xb') as stream: stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    new_json(root / pair_name, index)
    return dict(pair_file=pair_name, pair_sha256=wd.digest(index_raw), frozen_files=len(references))


def source_file_state(capture):
    root = early.checked_root(capture, 'HOST_FINAL_CAPTURE_ROOT'); state = {}
    for name in ('market-feed.sqlite', 'market-feed.sqlite-wal', 'market-feed.sqlite-shm'):
        path = root / name
        if path.exists() or path.is_symlink():
            bits = path.lstat()
            early.require(stat.S_ISREG(bits.st_mode) and bits.st_nlink == 1
                          and not (getattr(bits, 'st_file_attributes', 0) & 1024), 'HOST_FINAL_SOURCE_LINK')
            state[name] = early._identity(bits)
    early.require('market-feed.sqlite' in state and sum(v[2] for v in state.values()) <= 64*1024*1024,
                  'HOST_FINAL_SOURCE_SIZE')
    return state


def load_final_verifier(repo):
    path = Path(repo) / 'tools/realtime_market_feed/observation_evidence.py'
    early.checked_root(path.parent, 'HOST_FINAL_VERIFIER_ROOT')
    spec = importlib.util.spec_from_file_location('atlas_owned_016_final_verifier', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    early.require(Path(module.__file__).resolve() == path.resolve()
                  and module.VERIFIER_CODE_SHA256 == wd.digest(path.read_bytes()), 'HOST_FINAL_VERIFIER_PIN')
    return module


def collect_final_source(capture, repo, run_id, pins, exit_code, expected_commit):
    """Caller has just observed own child exit and an empty read-only CIM result."""
    validate_checkout(repo, expected_commit)
    before = source_file_state(capture); verifier = load_final_verifier(repo)
    body = verifier.build_observation_evidence(Path(capture)/'market-feed.sqlite', run_id)
    early.require(source_file_state(capture) == before, 'HOST_FINAL_SOURCE_CHANGED')
    run = body.get('run', {}); verification = body.get('verification', {})
    early.require(body.get('schema') == 'atlas.realtime-market-feed.observation-evidence.v2'
        and run.get('run_id') == run_id and run.get('producer_code_sha256') == pins['code_sha256']
        and run.get('config_sha256') == pins['config_sha256'] and run.get('symbols') == ['btcusdt']
        and run.get('requested_observe_seconds') == 86400
        and run.get('source_id') == 'BINANCE_SPOT_PUBLIC_WEBSOCKET'
        and type(body.get('orders')) is int and body['orders'] == 0 and body.get('trading_authority') == 'NONE'
        and verification.get('run_id') == run_id
        and verification.get('verifier_code_sha256') == verifier.VERIFIER_CODE_SHA256
        and verification.get('method') == 'READ_ONLY_SQLITE_REOPEN_AND_RECOMPUTE'
        and type(verification.get('verified_at_ms')) is int, 'HOST_FINAL_EVIDENCE_BINDING')
    core = {k:v for k,v in body.items() if k != 'verification'}
    early.require(verification.get('evidence_sha256') == wd.digest(wd.canonical(core)), 'HOST_FINAL_EVIDENCE_SEAL')
    raw = wd.canonical(body); early.require(len(raw) <= 8*1024*1024, 'HOST_FINAL_EVIDENCE_SIZE')
    pin = wd.digest(raw); path = Path(capture)/('source-final-' + pin + '.json'); new_json(path, body)
    return dict(status='SOURCE_FINAL_EVIDENCE_COLLECTED', source_final_evidence_collected=True,
        path=str(path), sha256=pin, bytes=len(raw), source_exit_code=exit_code,
        verified_at_ms=verification['verified_at_ms'], operational_accepted=False,
        operational_24h='NOT_ATTESTED_PENDING_AUDIT', trading_authority='NONE')


def finalize_source_once(state, child, capture, repo, run_id, pins, commit, notify):
    if state.get('attempted') or child.poll() is None: return
    try:
        if feed_processes():
            notify(dict(status='SOURCE_FINAL_WAIT_FOR_CIM_QUIESCENCE')); return
    except (ValueError, OSError, subprocess.SubprocessError):
        notify(dict(status='SOURCE_FINAL_WAIT_CIM_UNAVAILABLE')); return
    state['attempted'] = True
    try: result = collect_final_source(capture, repo, run_id, pins, child.poll(), commit)
    except Exception as exc:
        reason = str(exc) if re.fullmatch('[A-Z0-9_]+', str(exc)) else type(exc).__name__
        result = dict(status='SOURCE_FINAL_EVIDENCE_BLOCKED', reason=reason,
            source_exit_code=child.poll(), operational_accepted=False, trading_authority='NONE')
    state['result'] = result
    new_json(Path(capture)/'final-source-result.json', result); notify(result)


def fixed_final_bundle(evidence, capture, source_result, claim):
    """Only fixed/frozen JSON evidence; no active monitor files, logs or SQLite."""
    evidence = early.checked_root(evidence, 'HOST_BUNDLE_EVIDENCE_ROOT')
    capture = early.checked_root(capture, 'HOST_BUNDLE_CAPTURE_ROOT'); planned = {}
    def add(name, path, bound, pin=None):
        if pin is None: _, pin, _ = early.read_bounded(path, bound)
        _, raw = exact_bytes(path, pin, bound); planned[name] = raw
    native = Path(source_result['path'])
    early.require(native.parent.resolve() == capture, 'HOST_BUNDLE_SOURCE_SCOPE')
    add('source/native-observation.json', native, 8*1024*1024, source_result['sha256'])
    for name in ('deployment.json','monitor-config.json','two-cycles.json','first-resumed-readback.json','current-status.json'):
        add('host/'+name, evidence/name, early.MAX_FILE_BYTES)
    add('host/source-claim.json', claim, 65536)
    add('source/final-source-result.json', capture/'final-source-result.json', 65536)
    acceptance = early.checked_root(evidence/'acceptance', 'HOST_BUNDLE_ACCEPTANCE_ROOT')
    files = list(acceptance.iterdir())
    early.require(len(files) <= 64 and len(list(acceptance.glob('pair-*.json'))) == 3, 'HOST_BUNDLE_FROZEN_PAIRS')
    for path in files:
        early.require(re.fullmatch(r'(?:[a-f0-9]{64}|pair-[0-9]{12})\.json', path.name), 'HOST_BUNDLE_ACCEPTANCE_NAME')
        add('acceptance/'+path.name, path, 1024*1024)
    manifest = dict(schema='atlas.operational016.final-private-bundle.v1',
        files=[dict(name=name,sha256=wd.digest(raw),bytes=len(raw)) for name,raw in sorted(planned.items())],
        operational_accepted=False, operational_24h='NOT_ATTESTED_PENDING_AUDIT', trading_authority='NONE')
    planned['bundle-manifest.json'] = wd.canonical(manifest)
    early.require(sum(map(len,planned.values())) + len(planned)*4096 <= 128*1024*1024, 'HOST_BUNDLE_SIZE')
    target = capture/'ATLAS-016-private-audit-evidence.zip'
    with zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_STORED) as archive:
        for name,raw in planned.items(): archive.writestr(name,raw)
    early.require(target.stat().st_size <= 128*1024*1024, 'HOST_BUNDLE_SIZE')
    return dict(status='FINAL_PRIVATE_BUNDLE_READY', path=str(target), sha256=wd.digest(target.read_bytes()),
        bytes=target.stat().st_size, operational_accepted=False, trading_authority='NONE')


def validate_checkout(repo, expected):
    early.require(re.fullmatch(r'[0-9a-f]{40}', expected) is not None, 'HOST_COMMIT_REQUIRED')
    early.require(run_checked(['git', '-C', str(repo), 'rev-parse', 'HEAD']).strip() == expected,
                  'HOST_COMMIT_MISMATCH')
    early.require(not run_checked(['git', '-C', str(repo), 'status', '--porcelain',
                                  '--untracked-files=normal', '--', 'tools', 'src']).strip(),
                  'HOST_CODE_NOT_CLEAN')


def runtime_pins(python, repo, environment):
    script = """import json,sys; from pathlib import Path; from tools.realtime_market_feed import service as s
assert sys.version_info[:3] == (3,14,3)
assert s.websocket.__version__ == '1.9.2'
assert Path(s.__file__).resolve() == Path(sys.argv[1]).resolve()
c=dict(schema='atlas.realtime-market-feed.run-config.v1',source_id='BINANCE_SPOT_PUBLIC_WEBSOCKET',symbols=s.normalize_symbols('BTCUSDT'),requested_observe_seconds=86400,interval='1m',protocol='atlas.realtime-market-feed.observation.v2')
print(json.dumps(dict(code_sha256=s.PRODUCER_CODE_SHA256,config_sha256=s._sha256(s._canonical(c)))))"""
    value = json.loads(run_checked([str(python), '-B', '-c', script,
                                  str(repo / 'tools/realtime_market_feed/service.py')],
                                  cwd=repo, env=environment))
    early.require(value['code_sha256'] == wd.digest((repo / 'tools/realtime_market_feed/service.py').read_bytes()),
                  'HOST_REALTIME_CODE_PIN')
    return value


def startup_report(root, pins, started, child, notify):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        matches = []
        for path in direct_inventory(root):
            if re.fullmatch(r'realtime-[a-f0-9]{32}-000000\.json', path.name):
                doc, digest, _ = early.read_bounded(path, 8192)
                early.require(type(doc.get('observation_ms')) is int, 'HOST_STARTUP_CLOCK')
                if started <= doc['observation_ms'] <= utc_ms():
                    proof = realtime(doc, pins, utc_ms())
                    early.require(doc['sequence'] == 0 and not doc['run_stopped']
                                  and path.name == 'realtime-' + doc['run_id'] + '-000000.json', 'HOST_STARTUP_SCOPE')
                    matches.append((proof, digest))
        early.require(len(matches) <= 1, 'HOST_MULTIPLE_NEW_RUNS')
        if matches:
            return matches[0]
        early.require(child.poll() is None, 'HOST_SOURCE_EXITED_BEFORE_REPORT')
        notify(dict(status='WAITING_NEW_SOURCE_REPORT', source_pid=child.pid)); time.sleep(5)
    raise ValueError('HOST_NEW_SOURCE_REPORT_TIMEOUT')


def execute(args):
    early.require(os.name == 'nt' and sys.version_info[:2] in {(3, 12), (3, 13)}, 'HOST_WINDOWS_MCP_RUNTIME_REQUIRED')
    early.require(args.execute_approved, 'HOST_EXPLICIT_ACTIVATION_REQUIRED')
    base = early.checked_root(BASE, 'HOST_APPROVED_BASE_REQUIRED')
    # One waiting controller as well as one source claim; never parallel hosts.
    with operational.exclusive(base):
        return execute_locked(args)


def execute_locked(args):
    early.require(os.name == 'nt' and sys.version_info[:2] in {(3, 12), (3, 13)}, 'HOST_WINDOWS_MCP_RUNTIME_REQUIRED')
    early.require(args.execute_approved, 'HOST_EXPLICIT_ACTIVATION_REQUIRED')
    repo = Path(__file__).resolve().parents[1]
    validate_checkout(repo, args.expected_commit)
    python_mcp = Path(args.python_mcp).absolute(); python_realtime = Path(args.python_realtime).absolute()
    early.require(os.path.samefile(sys.executable, python_mcp), 'HOST_MCP_INTERPRETER_MISMATCH')
    for path in (python_mcp, python_realtime):
        early.checked_root(path.parent, 'HOST_RUNTIME_PARENT')
        bits = path.lstat()
        early.require(stat.S_ISREG(bits.st_mode) and not path.is_symlink() and bits.st_nlink == 1
                      and not (getattr(bits, 'st_file_attributes', 0) & 1024), 'HOST_RUNTIME_FILE')
    base = early.checked_root(BASE, 'HOST_APPROVED_BASE_REQUIRED')
    inp = early.checked_root(base / 'input', 'HOST_EXISTING_INPUT_REQUIRED')
    early.require(len(direct_inventory(inp)) + 293 <= 512, 'HOST_REPORT_CAPACITY_RESERVATION')
    early.require(shutil.disk_usage(base).free >= 50_000_000_000 + 268_435_456, 'HOST_FREE_RESERVE')
    claim = base / 'source-authorization-7239944212.claim.json'
    early.require(not claim.exists(), 'HOST_SOURCE_AUTHORIZATION_ALREADY_CONSUMED')
    history = inp / (HISTORY + '.json')
    _, history_sha, _ = early.read_bounded(history, early.MAX_HISTORY_TERMINAL_BYTES)
    early.require(history_sha == HISTORY, 'HOST_HISTORY_PIN')
    registry = inp / ('snapshot-' + REGISTRY + '.json')
    evidence = base / ('host-proof-' + uuid.uuid4().hex); evidence.mkdir(); args.proof_directory = str(evidence)
    output = evidence / 'monitor'; output.mkdir()
    capture = Path('E:/ATLAS') / ('realtime-market-feed-016-' + uuid.uuid4().hex)
    protected = [WAREHOUSE, OLD_CAPTURE, repo, capture, python_mcp.parent.parent,
                 python_realtime.parent.parent, Path('E:/ATLAS/Runtime'),
                 Path('E:/ATLAS/Code'), Path('E:/ATLAS/Environments')]
    for path in protected:
        p = path.absolute()
        early.require(all(r != p and r not in p.parents and p not in r.parents for r in (inp, output)),
                      'HOST_PROTECTED_ROOT_OVERLAP')
    log = evidence / 'host-events.jsonl'
    def notify(value):
        value = dict(value, host_observed_ms=utc_ms(), operational_accepted=False, trading_authority='NONE')
        evidence_budget(evidence, 65536)
        current = evidence / 'current-status.json'; pending = evidence / '.status.pending'
        pending.write_bytes(wd.canonical(value)); os.replace(pending, current)
        raw = wd.canonical(value) + b'\n'
        if not log.exists() or log.stat().st_size + len(raw) <= 262144:
            with log.open('ab') as stream: stream.write(raw); stream.flush()
        print(json.dumps(value, sort_keys=True), flush=True)
    notify(dict(status='WAITING_EXISTING_FEED_NATURAL_EXIT', source_launches=0, proof_directory=str(evidence)))
    while feed_processes():
        notify(dict(status='WAITING_EXISTING_FEED_NATURAL_EXIT', source_launches=0)); time.sleep(30)
    clock = qualified_clock(notify)
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join([str(repo), str(repo / 'src')]), PYTHONDONTWRITEBYTECODE='1')
    live_pins = runtime_pins(python_realtime, repo, environment)
    existing = [int(m[1]) for p in direct_inventory(inp)
                if (m := re.fullmatch(r'daily-' + STATUS_ID + r'-([0-9]{15})\.json', p.name))]
    sequence = max([int(time.time()), *existing]) + 1
    early.require(sequence + 2 < 10**12, 'HOST_DAILY_SEQUENCE_BOUND')
    def revalidate(number):
        result = daily_status.publish_observation(original_path=inp / 'daily-38cd0008a93fca70-001795651200000.json',
            original_sha256=ORIGINAL, catalog_path=WAREHOUSE / 'catalog' / (ZIP + '.json'), catalog_sha256=CATALOG,
            warehouse_path=WAREHOUSE / 'receipts' / (WAREHOUSE_RECEIPT + '.json'), warehouse_sha256=WAREHOUSE_RECEIPT,
            registry_path=registry, registry_sha256=REGISTRY, source_code_sha256=DAILY_CODE,
            source_config_sha256=DAILY_CONFIG, output_root=inp, protected_roots=protected, sequence=number)
        early.require(result['producer_pins']['code_sha256'] == wd.digest(Path(daily_status.__file__).read_bytes())
                      and result['producer_pins']['config_sha256'] == STATUS_CONFIG
                      and result['producer_identity'] == STATUS_ID, 'HOST_DAILY_EXTERNAL_PINS')
        notify(dict(status='DAILY_METADATA_REVALIDATED', result=result)); return result
    daily = revalidate(sequence)
    preflight = early.build(dict(history=history, registry=registry, daily_source=inp / daily['name']),
        now_ms=utc_ms(), monotonic_ns=time.monotonic_ns(), boot_id=wd.host_boot_id(),
        clock_uncertainty_ms=clock['uncertainty_ms'], producer_pins=dict(daily=daily['producer_pins']),
        history_terminal_sha256=HISTORY)
    new_json(evidence / 'preflight-snapshot.json', preflight)
    early.require(not feed_processes(), 'HOST_FEED_STARTED_DURING_PREFLIGHT')
    # Natural waiting may be long: recheck the release and reserve at launch.
    validate_checkout(repo, args.expected_commit)
    early.require(shutil.disk_usage(base).free >= 50_000_000_000 + 268_435_456, 'HOST_FREE_RESERVE')
    started = utc_ms()
    new_json(claim, dict(schema='atlas.operational016.source-claim.v1', authorization_ref=SOURCE_AUTH,
                         commit=args.expected_commit, capture_root=str(capture), issued_ms=started,
                         parent_pid=os.getpid(), policy='ONE_NEW_SESSION_NO_AUTOMATIC_RELAUNCH'))
    capture.mkdir()
    child = subprocess.Popen([str(python_realtime), '-B', '-u', '-m', 'tools.realtime_market_feed.service',
        '--root', str(capture), '--symbols', 'BTCUSDT', '--observe-seconds', '86400',
        '--bounded-report-root', str(inp)], cwd=repo, env=environment,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    notify(dict(status='ONE_SOURCE_SESSION_STARTED', source_pid=child.pid, source_authorization_consumed=True))
    live, startup_sha = startup_report(inp, live_pins, started, child, notify)
    live_pins['run_id'] = live['run_id']
    final_state = {}
    def final_tick():
        finalize_source_once(final_state, child, capture, repo, live['run_id'], live_pins, args.expected_commit, notify)
    final_tick()
    config = dict(schema='atlas.operational016.config.v1', input_root=str(inp), output_root=str(output),
        protected_roots=[str(p) for p in protected], activation_ref=AUTH, retention_authorization_ref=AUTH,
        clock_uncertainty_ms=clock['uncertainty_ms'], history_terminal_sha256=HISTORY,
        paths=dict(history=str(history), registry=str(registry)),
        producer_selectors=dict(daily_source='daily-' + STATUS_ID + '-', live='realtime-' + live['run_id'] + '-'),
        producer_pins=dict(daily=daily['producer_pins'], live=live_pins))
    config_path = evidence / 'monitor-config.json'; new_json(config_path, config)
    new_json(evidence / 'deployment.json', dict(commit=args.expected_commit,
        config_file_sha256=wd.digest(config_path.read_bytes()), clock=clock, source_pid=child.pid,
        runtime_file_sha256=dict(mcp=wd.digest(python_mcp.read_bytes()), realtime=wd.digest(python_realtime.read_bytes())),
        startup_report_sha256=startup_sha, source_run_id=live['run_id'], source_launches=1,
        source_authorization_ref=SOURCE_AUTH, monitor_authorization_ref=AUTH,
        source_console_retained=False, source_evidence='NATIVE_CAPTURE_AND_BOUNDED_PRODUCER_REPORTS',
        operational_24h_accepted=False, operational_audit='NOT_PERFORMED', trading_authority='NONE'))
    def automatic_wait(seconds):
        early.require(seconds == 300, 'HOST_MONITOR_CADENCE')
        for _ in range(10):
            time.sleep(30); final_tick(); notify(dict(status='AUTOMATIC_CADENCE_WAIT', source_running=child.poll() is None))
        revalidate(sequence + 1)
    first = time.monotonic()
    results = operational.monitor(config, cycles=2, wait=automatic_wait, notify=notify)
    early.require(len(results) == 2 and time.monotonic() - first >= 300
                  and all(r.get('status') == 'REFRESH_PUBLISHED_REPORT_ONLY' for r in results)
                  and results[1]['sequence'] > results[0]['sequence'], 'HOST_TWO_CYCLES_NOT_PROVEN')
    frozen = [freeze_acceptance(evidence, output, inp, config, result) for result in results]
    new_json(evidence / 'two-cycles.json', dict(results=results, frozen_acceptance=frozen, elapsed_seconds=time.monotonic()-first,
        source_running=child.poll() is None, audit='NOT_PERFORMED', real_24h='NOT_ATTESTED'))
    for _ in range(10):
        time.sleep(30); final_tick(); notify(dict(status='WAITING_MONITOR_ONLY_RESTART', source_running=child.poll() is None))
    revalidate(sequence + 2)
    # A NEW native monitor process proves lock release and durable-state resume.
    monitor = subprocess.Popen([str(python_mcp), '-B', str(repo / 'tools/atlas_operational_016.py'),
        '--config', str(config_path), '--continuous'], cwd=repo, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    diagnostics = dict(observed_bytes=0, retained_bytes=0)
    threading.Thread(target=bounded_stderr, args=(monitor.stderr, evidence / 'monitor.stderr', diagnostics), daemon=True).start()
    notify(dict(status='MONITOR_ONLY_RESTARTED_CONTINUOUS', monitor_pid=monitor.pid,
                source_pid=child.pid, source_restarted=False, metadata_observations=3))
    messages = queue.Queue(maxsize=4)
    def read_lines():
        for line in iter(lambda: monitor.stdout.readline(65537), ''): messages.put(line)
        messages.put(None)
    threading.Thread(target=read_lines, daemon=True).start()
    readbacks = 0; bundle_attempted = False
    while True:
        final_tick()
        if readbacks and not bundle_attempted and final_state.get('result', {}).get('status') == 'SOURCE_FINAL_EVIDENCE_COLLECTED':
            bundle_attempted = True
            try: notify(fixed_final_bundle(evidence, capture, final_state['result'], claim))
            except (ValueError, OSError) as exc:
                notify(dict(status='FINAL_PRIVATE_BUNDLE_BLOCKED', reason=type(exc).__name__))
        try: line = messages.get(timeout=30)
        except queue.Empty:
            if monitor.poll() is not None: break
            notify(dict(status='CONTINUOUS_PROCESS_OBSERVED', monitor_running=monitor.poll() is None,
                        monitor_pid=monitor.pid, source_running=child.poll() is None, clock_scope='STARTUP_ONLY',
                        readback_count=readbacks, stderr_observed_bytes=diagnostics['observed_bytes'])); continue
        if line is None: break
        early.require(len(line) <= 65536, 'HOST_MONITOR_STDOUT_BOUND')
        value = json.loads(line); readbacks += 1
        if readbacks == 1:
            early.require(value.get('status') == 'REFRESH_PUBLISHED_REPORT_ONLY'
                          and type(value.get('sequence')) is int and value['sequence'] > results[-1]['sequence']
                          and value.get('mcp_readback', {}).get('writes_refused') is True, 'HOST_MONITOR_RESUME_NOT_PROVEN')
            frozen_resume = freeze_acceptance(evidence, output, inp, config, value)
            new_json(evidence / 'first-resumed-readback.json', dict(result=value, frozen_acceptance=frozen_resume, observed_ms=utc_ms(),
                monitor_pid=monitor.pid, source_running=child.poll() is None))
        notify(dict(status='CONTINUOUS_READBACK', monitor_result=value, monitor_pid=monitor.pid,
                    source_running=child.poll() is None, clock_scope='STARTUP_ONLY', readback_count=readbacks))
    raise ValueError('HOST_CONTINUOUS_MONITOR_EXITED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-commit', required=True)
    parser.add_argument('--python-mcp', required=True)
    parser.add_argument('--python-realtime', required=True)
    parser.add_argument('--execute-approved', action='store_true')
    args = parser.parse_args()
    try:
        execute(args)
    except (ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch('[A-Z0-9_]+', str(exc)) else type(exc).__name__
        try: claim_present = (BASE / 'source-authorization-7239944212.claim.json').exists()
        except OSError: claim_present = None
        result = dict(status='HOST_HANDOFF_BLOCKED', reason=reason, source_claim_present=claim_present,
            sources_not_relaunched=True, operational_accepted=False, trading_authority='NONE')
        if getattr(args, 'proof_directory', None):
            result['proof_directory'] = args.proof_directory
            try: new_json(Path(args.proof_directory) / 'blocked.json', result)
            except OSError: pass
        print(json.dumps(result), flush=True)
        raise SystemExit(2)


if __name__ == '__main__':
    main()
