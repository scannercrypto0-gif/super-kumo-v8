"""Offline synthetic plumbing exercise. This module has no live ingress."""
import argparse
import ast
import base64
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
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
                'ohlcv': [price, price, price, price, 1],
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
                         'payload_sha256': seal(payload)}, 'ACK_BINDING')
    return chain.write('ack', envelope, key=f'ack-{decision}.json')


def check_ack(chain, pin, decision, payload):
    path = f'ack-{decision}.json'
    require(path in chain.rows and (chain.root is None or (chain.root / path).is_file()),
            'ACK_MISSING')
    raw = chain.rows[path] if chain.root is None else (chain.root / path).read_bytes()
    row = json.loads(raw)
    require(digest(raw) == pin and row['payload'] == {
        'run_id': chain.run_id, 'decision_sha256': decision,
        'payload_sha256': seal(payload)}, 'ACK_CONFLICT')


def plan(scenario, frames, limit):
    return {'schema': 'aql.btc-live-plumbing.synthetic.v1', 'mode': 'OFFLINE_FIXTURE',
            'commit': BASE, 'runtime': platform.python_implementation() + ' ' + platform.python_version(),
            'runner_sha256': digest(Path(__file__).read_bytes()), 'source_sha256': seal(SOURCE),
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
        temp = Path(tempfile.gettempdir()).resolve()
        require(root.is_absolute() and root != temp and root.is_relative_to(temp)
                and root.parent.resolve() == root.parent, 'PRIVATE_RUN_PATH')
        root.mkdir(mode=0o700)
    chain = Chain(run_id, limit, root)
    ema = load_ema()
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
                        and last_receipt < mono < CONFIG['outer_ms'] and utc > closing)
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
                                            'grid_reference_ms': closing + 1,
                                            'committed_at_ms': committed_at})
            if slot < 96:
                continue
            if pending is not None:
                direction, decided_at, prior_decision = pending
                require(utc > decided_at, 'FILL_NOT_LATER')
                cost = CONFIG['slippage_bps_per_side'] * (1 if direction == 'ENTER_LONG' else -1)
                execution = body['ohlcv'][3] * (1 + cost / 10000)
                fee = execution * CONFIG['fee_bps_per_side'] / 10000
                fill = {'status': 'MODELED_FILL', 'side': direction, 'decision_sha256': prior_decision,
                        'observation_sha256': candle, 'observation_utc_ms': utc,
                        'execution_price': execution, 'fee': fee}
                if direction == 'ENTER_LONG':
                    position = execution + fee
                else:
                    fill['outcome_net'] = execution - fee - position
                    position = None
                chain.write('event', fill)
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
                       'planned_decision_ms': at, 'committed_at_ms': committed_at,
                       'receipt_utc_ms': utc}
            decision = chain.write('decision', payload)
            envelope = {'run_id': run_id, 'decision_sha256': decision, 'payload_sha256': seal(payload)}
            receipt = ack(chain, envelope, decision, payload)
            check_ack(chain, receipt, decision, payload)
            good += 1
            if (signal == 'ENTER_LONG' and position is None or
                    signal == 'EXIT_LONG' and position is not None):
                pending = (signal, at, decision)
        if cursor < 104:
            failure = failure or 'GAP'
            for slot in range(max(cursor, 96), 104):
                unavailable_slot(slot, failure)
    except ValueError as error:
        failure = str(error)
    chain.write('manifest', {
        'status': 'STOP' if failure else GRADE, 'reason': failure,
        'data_grade': GRADE, 'native_transport': 'UNEXECUTED', 'native_clock': 'UNEXECUTED',
        'native_environment': 'UNEXECUTED', 'rest_warmup': 'OUT_OF_SCOPE',
        'warmup_finalized': min(cursor, 96), 'decision_slots': 8, 'acked': good,
        'unavailable': unavailable, 'duplicates': duplicates, 'modeled_fills': fills,
        'terminal_position': 'OPEN' if position is not None else 'FLAT',
        'terminal_pending_signal': pending[0] if pending and failure is None else None,
        'grades': {'warmup': GRADE if cursor >= 96 else 'UNAVAILABLE',
                   'transport': 'UNEXECUTED', 'indicators': GRADE if good else 'UNAVAILABLE',
                   'handoff': GRADE if good else 'UNAVAILABLE',
                   'entry_exit': GRADE if fills == 2 else 'INCOMPLETE'},
        'bytes_by_type_before_manifest': dict(chain.bytes),
        'orders': 0, 'trading_authority': 'NONE',
    }, terminal=True)
    return chain


def verify(root, spec, frames):
    replay = run(spec, frames)
    observed = {path.name for path in root.iterdir()}
    require(observed == set(replay.rows), 'ARTIFACT_INVENTORY')
    previous = None
    for name, expected in replay.rows.items():
        path = root / name
        require(path.is_file() and not path.is_symlink(), 'ARTIFACT_SCOPE')
        raw = path.read_bytes()
        require(raw == expected and json.loads(raw)['previous_sha256'] == previous, 'ARTIFACT_REPLAY')
        previous = digest(raw)
    return previous


SCENARIOS = ('positive', 'flat', 'gap', 'clock', 'finality', 'duplicate', 'conflict', 'open')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=SCENARIOS)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    require(sys.flags.isolated and sys.dont_write_bytecode, 'USE_PYTHON_I_B')
    sys.addaudithook(deny_socket)
    frames = generated(args.scenario)
    spec = plan(args.scenario, frames, CONFIG['limit'])
    chain = run(spec, frames, args.root)
    print(verify(args.root, spec, frames))
    return 2 if json.loads(next(reversed(chain.rows.values())))['payload']['status'] == 'STOP' else 0


if __name__ == '__main__':
    sys.exit(main())
