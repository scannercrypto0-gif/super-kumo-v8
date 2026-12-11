"""Offline synthetic plumbing exercise. This module has no live ingress."""
import argparse
import ast
import base64
from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import stat
import sys
import sysconfig
import tempfile

BASE = '746dcbf3aaff0fd3bd6640576d232f87d0c898b9'
LIVE_SCHEMA = 'PUBLIC_LIVE_OBSERVED_TEST_ONLY'
GRADE = 'SYNTHETIC_TESTED'
STEP = 900_000
START = 1_680_307_200_000
CLOCK = {'schema': 'aql.synthetic-clock.v1', 'session': 'fixture-session-1',
         'utc_anchor_ms': START, 'monotonic_anchor_ms': 0}
SOURCE = {'schema': 'aql.generated-closed-candle.v1', 'symbol': 'BTCUSDT',
          'market': 'SPOT', 'interval_ms': STEP, 'transport': 'SYNTHETIC_WEBSOCKET_FIXTURE'}
CONFIG = {'warmup': 96, 'slots': 8, 'outer_ms': 27 * 3_600_000,
          'window_ms': 2 * 3_600_000, 'limit': 32 * 1024 * 1024, 'reserve': 4096,
          'fee_bps_per_side': 10, 'slippage_bps_per_side': 5,
          'holdout_start_ms': 1795392000000, 'orders': 0, 'trading_authority': 'NONE'}
HELPERS = {
    'ema_first_backtest.py': 'b721f0e706be6376e597378fc23cd226fcd97975bece7d3f3450adc8c2044fcc',
    'indicator_library_v2.py': '351eb4e256ebd4ddee2031853ab2c93770897e6fbd14c9df0bef50cc72b0de99',
}
ROOT = Path(__file__).resolve().parents[1]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def seal(value):
    return digest(canonical(value))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def implementation_pin():
    return seal({'base': BASE, 'entrypoint_sha256': digest(Path(__file__).read_bytes()),
                 'calculation_sources': HELPERS, 'config_sha256': seal(CONFIG)})


@lru_cache(maxsize=1)
def runtime_pin():
    stdlib = Path(sysconfig.get_path('stdlib'))
    require(stdlib.is_dir(), 'RUNTIME_STDLIB_SCOPE')
    inventory = {}
    for directory, children, files in os.walk(stdlib):
        children[:] = [name for name in children if name not in ('site-packages', '__pycache__')]
        for name in files:
            path = Path(directory) / name
            if path.suffix in ('.py', '.pyc', '.so', '.pyd', '.dll'):
                inventory[path.relative_to(stdlib).as_posix()] = digest(path.read_bytes())
    require(bool(inventory), 'RUNTIME_STDLIB_SCOPE')
    libraries = {}
    candidates = [Path(sys.base_prefix) / 'DLLs', Path(sys.base_prefix),
                  Path(sysconfig.get_config_var('LIBDIR') or sys.base_prefix)]
    for directory in dict.fromkeys(candidates):
        for pattern in ('python*.dll', 'libpython*.so*', 'libpython*.dylib', '*.pyd'):
            for path in directory.glob(pattern):
                libraries[str(path)] = digest(path.read_bytes())
    return seal({'implementation': platform.python_implementation(),
                 'version': sys.version, 'platform': sys.platform,
                 'byteorder': sys.byteorder, 'float': list(sys.float_info),
                 'executable_sha256': digest(Path(sys.executable).read_bytes()),
                 'stdlib': inventory, 'runtime_libraries': libraries})


def verify_handoff(implementation, runtime):
    require(implementation == implementation_pin(), 'IMPLEMENTATION_PIN')
    require(runtime == runtime_pin(), 'RUNTIME_PIN')


def check_root(root):
    temp = Path(tempfile.gettempdir()).resolve()
    require(root.is_absolute() and root != temp and root.is_relative_to(temp)
            and root.parent.resolve() == root.parent
            and not root.is_symlink() and not getattr(root, 'is_junction', lambda: False)(), 'PRIVATE_RUN_PATH')


def publish_terminal(target, raw):
    scratch = target.with_suffix('.pending')
    with scratch.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(scratch.read_bytes() == raw, 'TERMINAL_STAGING_READBACK')
    os.link(scratch, target)
    scratch.unlink()


def deny_socket(event, _args):
    if event.startswith('socket.') or event == 'subprocess.Popen':
        raise PermissionError('OFFLINE_PROCESS_ONLY')


def load_ema():
    # Execute exact, hash-pinned calculation definitions in a closed namespace.
    # Importing indicator_library_v2 normally would load custody modules.
    namespace = {'math': math, 'dataclass': dataclass, '__name__': __name__,
                 '__builtins__': {name: getattr(sys.modules['builtins'], name) for name in
                                  ('__build_class__', 'int', 'float', 'str', 'type', 'len',
                                   'tuple', 'all', 'min', 'max', 'range', 'ValueError')}}
    closure = [
        ('indicator_library_v2.py', {'_ema'}),
        ('ema_first_backtest.py', {'EmaDecision', '_validated_closes', 'ema_crossover_decisions'}),
    ]
    for name, wanted in closure:
        raw = (ROOT / 'research_wp_r0' / name).read_bytes()
        require(digest(raw) == HELPERS[name], 'EMA_SOURCE_PIN')
        nodes = [node for node in ast.parse(raw).body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                 and node.name in wanted]
        require({node.name for node in nodes} == wanted, 'EMA_CLOSURE')
        exec(compile(ast.Module(body=nodes, type_ignores=[]), name, 'exec'), namespace)
    return namespace['ema_crossover_decisions']


def generated(scenario):
    frames = []
    for slot in range(CONFIG['warmup'] + CONFIG['slots']):
        if scenario == 'gap' and slot == 98:
            continue
        offset = slot - 96
        price = 100
        if offset >= 0 and scenario != 'flat':
            price = 200 if offset < 2 or scenario == 'open' else 60
        opening = START + slot * STEP
        body = {'source_sha256': seal(SOURCE), 'session': CLOCK['session'],
                'slot': slot, 'open_ms': opening, 'close_ms': opening + STEP - 1,
                'ohlcv': [price, price, price, price, 1], 'source_event_ms': opening + STEP + 20,
                'final': not (scenario == 'finality' and slot == 98)}
        utc = opening + STEP + 100
        frame = {'raw': canonical(body).decode(), 'receipt_utc_ms': utc,
                 'receipt_monotonic_ms': utc - START, 'clock_sha256': seal(CLOCK)}
        if scenario == 'clock' and slot == 98:
            frame['receipt_monotonic_ms'] += 1
        frames.append(frame)
        if scenario in ('duplicate', 'conflict') and slot == 97:
            repeated = dict(body)
            if scenario == 'conflict':
                repeated['ohlcv'] = [201, 201, 201, 201, 1]
            frames.append({**frame, 'raw': json.dumps(repeated), 'receipt_utc_ms': utc + 1,
                           'receipt_monotonic_ms': utc + 1 - START})
    return frames


class Chain:
    def __init__(self, run_id, limit, root=None):
        self.run_id, self.limit, self.root = run_id, limit, root
        self.rows, self.bytes, self.names_by_digest = {}, {}, {}
        self.previous = None

    def write(self, kind, payload, *, terminal=False, key=None):
        name = key or f'{len(self.rows):04d}-{kind}.json'
        if key in self.rows:
            old = json.loads(self.rows[key])
            require(old['payload'] == payload and old['kind'] == kind, 'ACK_CONFLICT')
            if self.root is not None:
                require((self.root / key).read_bytes() == self.rows[key], 'ACK_READBACK')
            return seal(old)
        body = {'run_id': self.run_id, 'kind': kind, 'previous_sha256': self.previous,
                'payload': payload}
        raw = canonical(body)
        limit = self.limit if terminal else self.limit - CONFIG['reserve']
        require(sum(self.bytes.values()) + len(raw) <= limit, 'RESOURCE_CAP')
        if self.root is not None:
            target = self.root / name
            if terminal:
                publish_terminal(target, raw)
            else:
                with target.open('xb') as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
            require(target.read_bytes() == raw, 'ARTIFACT_READBACK')
        self.rows[name] = raw
        self.bytes[kind] = self.bytes.get(kind, 0) + len(raw)
        self.previous = digest(raw)
        self.names_by_digest[self.previous] = name
        return self.previous


def ack(chain, envelope, decision, payload):
    name = chain.names_by_digest.get(decision)
    require(name is not None, 'ACK_DECISION_MISSING')
    raw = chain.rows[name] if chain.root is None else (chain.root / name).read_bytes()
    row = json.loads(raw)
    require(digest(raw) == decision and row['run_id'] == chain.run_id
            and row['kind'] == 'decision' and row['payload'] == payload, 'ACK_DECISION_BINDING')
    require(envelope == {'run_id': chain.run_id, 'decision_sha256': decision,
                         'payload_sha256': seal(payload),
                         'fixture_ack_ms': payload['planned_decision_ms'] + 1}, 'ACK_BINDING')
    return chain.write('ack', envelope, key=f'ack-{decision}.json')


def check_ack(chain, pin, decision, payload):
    path = f'ack-{decision}.json'
    require(path in chain.rows and (chain.root is None or (chain.root / path).is_file()),
            'ACK_MISSING')
    raw = chain.rows[path] if chain.root is None else (chain.root / path).read_bytes()
    row = json.loads(raw)
    require(digest(raw) == pin and row['payload'] == {
        'run_id': chain.run_id, 'decision_sha256': decision,
        'payload_sha256': seal(payload),
                         'fixture_ack_ms': payload['planned_decision_ms'] + 1}, 'ACK_CONFLICT')


class Lifecycle:
    def __init__(self, chain):
        self.chain = chain
        self.state, self.identity, self.tip = None, None, None
        self.position_ids = set()
        self.entry = self.exit = self.complete = False

    def advance(self, state, identity, **evidence):
        expected = {None: 'WATCH', 'CLOSED': 'WATCH', 'WATCH': 'ARMED',
                    'ARMED': 'TRIGGERED', 'TRIGGERED': 'CLOSED'}[self.state]
        require(state == expected and (identity not in self.position_ids if state == 'WATCH'
                                       else identity == self.identity),
                'LIFECYCLE_TRANSITION')
        row = {'state': state, 'position_id': identity, 'predecessor': self.tip, **evidence}
        tip = self.chain.write('transition', row)
        if self.chain.root is not None:
            stored = self.chain.root / self.chain.names_by_digest[tip]
            require(digest(stored.read_bytes()) == tip, 'TRANSITION_READBACK')
        if state == 'WATCH':
            self.position_ids.add(identity)
        self.state, self.identity, self.tip = state, identity, tip
        self.entry |= state == 'TRIGGERED'
        self.exit |= state == 'CLOSED'
        self.complete |= state == 'CLOSED'


def plan(scenario, frames, limit):
    return {'schema': 'aql.btc-live-plumbing.synthetic.v1', 'mode': 'OFFLINE_FIXTURE',
            'commit': BASE, 'runtime': platform.python_implementation() + ' ' + platform.python_version(),
            'implementation_sha256': implementation_pin(), 'runtime_sha256': runtime_pin(),
            'source_sha256': seal(SOURCE),
            'clock_sha256': seal(CLOCK), 'config_sha256': seal(CONFIG),
            'fixture_sha256': seal(frames), 'scenario': scenario, 'limit': limit,
            'helper_sha256': HELPERS, 'live_schema_reserved': LIVE_SCHEMA}


def run(spec, frames, root=None):
    require(spec == plan(spec.get('scenario'), frames, spec.get('limit')), 'PLAN_PIN')
    require(spec['scenario'] in SCENARIOS and frames == generated(spec['scenario']), 'FIXTURE_ONLY')
    limit = spec['limit']
    require(type(limit) is int and CONFIG['reserve'] * 2 <= limit <= CONFIG['limit'], 'RESOURCE_PLAN')
    run_id = seal(spec)
    if root is not None:
        check_root(root)
        root.mkdir(mode=0o700)
    chain = Chain(run_id, limit, root)
    lifecycle = Lifecycle(chain)
    bars, seen = [], {}
    cursor, last_receipt = 0, -1
    pending, position = None, None
    fills, good, unavailable, duplicates = 0, 0, 0, 0
    failure = None

    def unavailable_slot(slot, reason):
        nonlocal unavailable
        chain.write('decision', {'slot': slot, 'status': 'UNAVAILABLE', 'reason': reason})
        unavailable += 1

    try:
        ema = load_ema()
        chain.write('plan', spec)
        for frame in frames:
            raw = frame['raw'].encode()
            raw_pin = chain.write('raw', {
                'bytes_base64': base64.b64encode(raw).decode(), 'sha256': digest(raw),
                'receipt_utc_ms': frame['receipt_utc_ms'],
                'receipt_monotonic_ms': frame['receipt_monotonic_ms'],
                'clock_sha256': frame['clock_sha256'], 'session': CLOCK['session'],
            })
            body = json.loads(raw)
            slot = body['slot']
            opening, closing = body['open_ms'], body['close_ms']
            utc, mono = frame['receipt_utc_ms'], frame['receipt_monotonic_ms']
            require(body['source_sha256'] == seal(SOURCE) and body['session'] == CLOCK['session'],
                    'SOURCE_PIN')
            require(0 <= slot < 104 and opening == START + slot * STEP
                    and closing == opening + STEP - 1 and closing < CONFIG['holdout_start_ms'], 'CANDLE_GRID')
            record = [opening, closing, *body['ohlcv']]
            clock_ok = (frame['clock_sha256'] == seal(CLOCK) and utc == START + mono
                        and last_receipt < mono < CONFIG['outer_ms']
                        and closing < body['source_event_ms'] <= utc)
            last_receipt = mono
            if not clock_ok or body['final'] is not True:
                failure = 'CLOCK' if not clock_ok else 'FINALITY'
                break
            if slot in seen:
                require(record == seen[slot], 'CANDLE_CONFLICT')
                chain.write('duplicate', {'slot': slot, 'raw_sha256': raw_pin})
                duplicates += 1
                continue
            if slot != cursor:
                failure = 'GAP'
                break
            seen[slot] = record
            bars.append(record)
            cursor += 1
            committed_at = utc + 1  # Fixture evidence only.
            candle = chain.write('candle', {'record': record, 'raw_sha256': raw_pin,
                                            'grid_reference_ms': closing + 1, 'source_event_ms': body['source_event_ms'],
                                            'fixture_commit_ms': committed_at})
            if slot < 96:
                continue
            if pending is not None:
                direction, ack_at, prior_decision, prior_ack = pending
                require(utc > ack_at, 'FILL_NOT_LATER')
                require(lifecycle.state == ('ARMED' if direction == 'ENTER_LONG' else 'TRIGGERED'),
                        'FILL_POSITION_STATE')
                cost = CONFIG['slippage_bps_per_side'] * (1 if direction == 'ENTER_LONG' else -1)
                execution = body['ohlcv'][3] * (1 + cost / 10000)
                fee = execution * CONFIG['fee_bps_per_side'] / 10000
                fill = {'status': 'MODELED_FILL', 'side': direction, 'decision_sha256': prior_decision,
                        'observation_sha256': candle, 'observation_utc_ms': utc,
                        'ack_sha256': prior_ack, 'position_id': lifecycle.identity,
                        'execution_price': execution, 'fee': fee}
                if direction == 'ENTER_LONG':
                    position = execution + fee
                else:
                    fill['outcome_net'] = execution - fee - position
                    position = None
                fill_pin = chain.write('event', fill)
                lifecycle.advance('TRIGGERED' if direction == 'ENTER_LONG' else 'CLOSED',
                                  lifecycle.identity, event_sha256=fill_pin)
                fills += 1
                pending = None
            value = asdict(ema(bars, interval_ms=STEP)[-1])
            value['grid_reference_ms'] = value.pop('decision_cutoff_ms')
            indicator = chain.write('indicators', {**value, 'candle_sha256': candle})
            signal = value['signal']
            if signal == 'HOLD':
                signal = 'NO_SIGNAL'
            at = committed_at + 1
            payload = {'slot': slot, 'signal': signal, 'indicator_sha256': indicator,
                       'planned_decision_ms': at, 'fixture_commit_ms': committed_at,
                       'receipt_utc_ms': utc}
            decision = chain.write('decision', payload)
            envelope = {'run_id': run_id, 'decision_sha256': decision, 'payload_sha256': seal(payload),
                         'fixture_ack_ms': payload['planned_decision_ms'] + 1}
            receipt = ack(chain, envelope, decision, payload)
            check_ack(chain, receipt, decision, payload)
            good += 1
            if (signal == 'ENTER_LONG' and position is None or
                    signal == 'EXIT_LONG' and position is not None):
                if signal == 'ENTER_LONG':
                    identity = seal({'run_id': run_id, 'entry_decision_sha256': decision})
                    lifecycle.advance('WATCH', identity, decision_sha256=decision, ack_sha256=receipt)
                    lifecycle.advance('ARMED', identity, decision_sha256=decision, ack_sha256=receipt)
                pending = (signal, at + 1, decision, receipt)
        if cursor < 104:
            failure = failure or 'GAP'
            for slot in range(max(cursor, 96), 104):
                unavailable_slot(slot, failure)
    except ValueError as error:
        failure = str(error)
    except (OSError, KeyboardInterrupt) as error:
        failure = 'STORAGE_IO' if isinstance(error, OSError) else 'INTERRUPTED'
        # Leave any partial artifact in place. STOP is diagnostic only.

    manifest = {
        'status': 'STOP' if failure else GRADE, 'reason': failure,
        'data_grade': GRADE, 'native_transport': 'UNEXECUTED', 'native_clock': 'UNEXECUTED',
        'native_environment': 'UNEXECUTED', 'rest_warmup': 'OUT_OF_SCOPE',
        'warmup_finalized': min(cursor, 96), 'decision_slots': 8, 'acked': good,
        'unavailable': unavailable, 'duplicates': duplicates, 'modeled_fills': fills,
        'terminal_position': ('UNKNOWN' if failure in ('STORAGE_IO', 'INTERRUPTED') else
                              'OPEN' if position is not None else 'FLAT'),
        'terminal_transition_sha256': lifecycle.tip,
        'terminal_pending_signal': pending[0] if pending and failure is None else None,
        'grades': {'warmup': GRADE if cursor >= 96 else 'UNAVAILABLE',
                   'transport': 'UNEXECUTED', 'indicators': GRADE if good else 'UNAVAILABLE',
                   'handoff': GRADE if good else 'UNAVAILABLE',
                   'entry': GRADE if lifecycle.entry else 'INCOMPLETE',
                   'exit': GRADE if lifecycle.exit else 'INCOMPLETE',
                   'lifecycle': GRADE if lifecycle.complete else 'INCOMPLETE'},
        'bytes_by_type_before_manifest': dict(chain.bytes),
        'orders': 0, 'trading_authority': 'NONE',
    }
    try:
        chain.write('manifest', manifest, terminal=True)
    except (OSError, ValueError, KeyboardInterrupt) as error:
        if root is None:
            raise
        # A publication failure is never eligible for verification. Retain any
        # staging bytes and write a separate diagnostic only if space permits.
        raw = canonical({'schema': 'aql.btc-plumbing.publication-failure.v1',
                         'run_id': run_id, 'last_verified_sha256': chain.previous,
                         'status': 'STOP', 'reason': type(error).__name__})
        remaining = limit - sum(path.lstat().st_size for path in root.iterdir())
        require(len(raw) <= remaining, 'PUBLICATION_FAILED_NO_STOP_SPACE')
        publish_terminal(root / 'publication-stop.json', raw)
        raise ValueError('PUBLICATION_FAILED_STOP_DIAGNOSTIC_SAVED') from error

    return chain


def read_ledger(root, limit):
    check_root(root)
    require(root.is_dir() and root.resolve() == root, 'ARTIFACT_SCOPE')
    children = {}
    total = 0
    for path in root.iterdir():
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and re.fullmatch(r'(?:[0-9]{4}-[a-z]+|ack-[0-9a-f]{64})\.json', path.name),
                'ARTIFACT_SCOPE')
        total += info.st_size
        require(0 < info.st_size and total <= limit, 'ARTIFACT_RESOURCE')
        with path.open('rb') as stream:
            raw = stream.read(info.st_size + 1)
        require(len(raw) == info.st_size, 'ARTIFACT_INVENTORY')
        row = json.loads(raw)
        require(type(row) is dict and set(row) == {'kind', 'payload', 'run_id', 'previous_sha256'}
                and raw == canonical(row), 'ARTIFACT_FORMAT')
        previous = row['previous_sha256']
        require(previous not in children, 'ARTIFACT_FORK')
        children[previous] = (path.name, row, raw)
    ordered, previous = [], None
    while previous in children:
        item = children.pop(previous)
        ordered.append(item)
        previous = digest(item[2])
    require(not children and ordered and ordered[-1][1]['kind'] == 'manifest',
            'ARTIFACT_INVENTORY')
    return ordered


def verify(root, spec, frames):
    """Read the published chain and independently interpret its evidence."""
    require(spec == plan(spec.get('scenario'), frames, spec.get('limit')), 'PLAN_PIN')
    require(spec['scenario'] in SCENARIOS and frames == generated(spec['scenario']), 'FIXTURE_ONLY')
    limit = spec['limit']
    require(type(limit) is int and CONFIG['reserve'] * 2 <= limit <= CONFIG['limit'], 'RESOURCE_PLAN')
    run_id = seal(spec)
    ledger = read_ledger(root, limit)
    offset, tip, sizes = 0, None, {}

    def expect(kind, payload):
        nonlocal offset, tip
        body = {'kind': kind, 'payload': payload, 'run_id': run_id, 'previous_sha256': tip}
        raw = canonical(body)
        if kind != 'manifest' and sum(sizes.values()) + len(raw) > limit - CONFIG['reserve']:
            raise ResourceBoundary
        require(offset < len(ledger), 'ARTIFACT_INVENTORY')
        name, actual, stored = ledger[offset]
        expected_name = (f"ack-{payload['decision_sha256']}.json" if kind == 'ack'
                         else f'{offset:04d}-{kind}.json')
        require(name == expected_name and actual == body and stored == raw,
                'ARTIFACT_SEMANTICS:' + kind)
        offset += 1
        tip = digest(stored)
        sizes[kind] = sizes.get(kind, 0) + len(stored)
        return tip

    class ResourceBoundary(Exception):
        pass

    ema = load_ema()
    history, transition, purchased, pending = [], None, None, None
    entries, exits, complete, acknowledgments, unavailable, duplicates, warmup = 0, 0, 0, 0, 0, 0, 0
    reason, last_mono = None, -1

    def move(state, identity, **links):
        nonlocal transition
        row = {'state': state, 'position_id': identity, 'predecessor': transition, **links}
        transition = expect('transition', row)

    try:
        expect('plan', spec)
        for frame in frames:
            raw = frame['raw'].encode()
            data = json.loads(raw)
            observed, mono = frame['receipt_utc_ms'], frame['receipt_monotonic_ms']
            raw_pin = expect('raw', {
                'bytes_base64': base64.b64encode(raw).decode(), 'sha256': digest(raw),
                'receipt_utc_ms': observed, 'receipt_monotonic_ms': mono,
                'clock_sha256': frame['clock_sha256'], 'session': CLOCK['session'],
            })
            slot = data['slot']
            opened = START + slot * STEP
            closed = opened + STEP - 1
            require(data['source_sha256'] == seal(SOURCE) and data['session'] == CLOCK['session']
                    and 0 <= slot < 104 and (data['open_ms'], data['close_ms']) == (opened, closed)
                    and closed < CONFIG['holdout_start_ms'], 'ARTIFACT_SOURCE')
            if (frame['clock_sha256'] != seal(CLOCK) or not last_mono < mono < CONFIG['outer_ms']
                    or observed != START + mono or not closed < data['source_event_ms'] <= observed):
                reason = 'CLOCK'
                break
            last_mono = mono
            if data['final'] is not True:
                reason = 'FINALITY'
                break
            bar = [opened, closed, *data['ohlcv']]
            if slot < len(history):
                if history[slot] != bar:
                    reason = 'CANDLE_CONFLICT'
                    break
                expect('duplicate', {'slot': slot, 'raw_sha256': raw_pin})
                duplicates += 1
                continue
            if slot != len(history):
                reason = 'GAP'
                break
            history.append(bar)
            warmup = min(len(history), 96)
            candle = expect('candle', {
                'record': bar, 'raw_sha256': raw_pin, 'grid_reference_ms': opened + STEP,
                'source_event_ms': data['source_event_ms'], 'fixture_commit_ms': observed + 1,
            })
            if slot < 96:
                continue
            if pending is not None:
                side, decision, ack_pin, ack_ms, identity = pending
                require(observed > ack_ms, 'ARTIFACT_FILL_CAUSALITY')
                entering = side == 'ENTER_LONG'
                require((purchased is None) == entering, 'ARTIFACT_POSITION')
                multiplier = CONFIG['slippage_bps_per_side'] / 10000
                execution = bar[5] * (1 + multiplier if entering else 1 - multiplier)
                fee = execution * CONFIG['fee_bps_per_side'] / 10000
                event = {'status': 'MODELED_FILL', 'side': side, 'decision_sha256': decision,
                         'observation_sha256': candle, 'observation_utc_ms': observed,
                         'ack_sha256': ack_pin, 'position_id': identity,
                         'execution_price': execution, 'fee': fee}
                if not entering:
                    require(purchased[0] == identity, 'ARTIFACT_POSITION')
                    event['outcome_net'] = execution - fee - purchased[1]
                evidence = expect('event', event)
                if entering:
                    purchased = identity, execution + fee
                else:
                    purchased = None
                move('TRIGGERED' if entering else 'CLOSED', identity, event_sha256=evidence)
                entries += entering
                exits += not entering
                complete += not entering
                pending = None
            result = asdict(ema(history, interval_ms=STEP)[-1])
            result['grid_reference_ms'] = result.pop('decision_cutoff_ms')
            indicator = expect('indicators', {**result, 'candle_sha256': candle})
            signal = 'NO_SIGNAL' if result['signal'] == 'HOLD' else result['signal']
            decision_row = {'slot': slot, 'signal': signal, 'indicator_sha256': indicator,
                            'planned_decision_ms': observed + 2, 'fixture_commit_ms': observed + 1,
                            'receipt_utc_ms': observed}
            decision = expect('decision', decision_row)
            ack_ms = observed + 3
            receipt = expect('ack', {'run_id': run_id, 'decision_sha256': decision,
                                     'payload_sha256': seal(decision_row), 'fixture_ack_ms': ack_ms})
            acknowledgments += 1
            if signal == 'ENTER_LONG' and purchased is None:
                identity = seal({'run_id': run_id, 'entry_decision_sha256': decision})
                for state in ('WATCH', 'ARMED'):
                    move(state, identity, decision_sha256=decision, ack_sha256=receipt)
                pending = signal, decision, receipt, ack_ms, identity
            elif signal == 'EXIT_LONG' and purchased is not None:
                pending = signal, decision, receipt, ack_ms, purchased[0]
        if len(history) < 104 and reason != 'CANDLE_CONFLICT':
            reason = reason or 'GAP'
            for slot in range(max(len(history), 96), 104):
                expect('decision', {'slot': slot, 'status': 'UNAVAILABLE', 'reason': reason})
                unavailable += 1
    except ResourceBoundary:
        reason = 'RESOURCE_CAP'

    manifest = {
        'status': 'STOP' if reason else GRADE, 'reason': reason, 'data_grade': GRADE,
        'native_transport': 'UNEXECUTED', 'native_clock': 'UNEXECUTED',
        'native_environment': 'UNEXECUTED', 'rest_warmup': 'OUT_OF_SCOPE',
        'warmup_finalized': warmup, 'decision_slots': 8, 'acked': acknowledgments,
        'unavailable': unavailable, 'duplicates': duplicates, 'modeled_fills': entries + exits,
        'terminal_position': 'OPEN' if purchased else 'FLAT', 'terminal_transition_sha256': transition,
        'terminal_pending_signal': pending[0] if pending and reason is None else None,
        'grades': {'warmup': GRADE if warmup == 96 else 'UNAVAILABLE',
                   'transport': 'UNEXECUTED', 'indicators': GRADE if acknowledgments else 'UNAVAILABLE',
                   'handoff': GRADE if acknowledgments else 'UNAVAILABLE',
                   'entry': GRADE if entries else 'INCOMPLETE',
                   'exit': GRADE if exits else 'INCOMPLETE',
                   'lifecycle': GRADE if complete else 'INCOMPLETE'},
        'bytes_by_type_before_manifest': dict(sizes), 'orders': 0, 'trading_authority': 'NONE',
    }
    expect('manifest', manifest)
    require(offset == len(ledger), 'ARTIFACT_INVENTORY')
    return tip


SCENARIOS = ('positive', 'flat', 'gap', 'clock', 'finality', 'duplicate', 'conflict', 'open')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=SCENARIOS)
    parser.add_argument('root', type=Path)
    parser.add_argument('--implementation-sha256', required=True)
    parser.add_argument('--runtime-sha256', required=True)
    parser.add_argument('--fixture-sha256', required=True)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    require(sys.flags.isolated and sys.dont_write_bytecode, 'USE_PYTHON_I_B')
    sys.addaudithook(deny_socket)
    try:
        verify_handoff(args.implementation_sha256, args.runtime_sha256)
        frames = generated(args.scenario)
        require(seal(frames) == args.fixture_sha256, 'FIXTURE_PIN')
        spec = plan(args.scenario, frames, CONFIG['limit'])
        if not args.verify_only:
            chain = run(spec, frames, args.root)
            terminal = json.loads(next(reversed(chain.rows.values())))['payload']
            if terminal['reason'] in ('STORAGE_IO', 'INTERRUPTED'):
                print('STOP ' + terminal['reason'] + ' FAILURE_MANIFEST_SAVED_UNVERIFIED', file=sys.stderr)
                return 2
        print(verify(args.root, spec, frames))
        terminal = read_ledger(args.root, spec['limit'])[-1][1]['payload']
        return 2 if terminal['status'] == 'STOP' else 0
    except (OSError, ValueError, KeyboardInterrupt) as error:
        print(f'STOP {type(error).__name__}: {error} NO_VERIFIED_TERMINAL', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
