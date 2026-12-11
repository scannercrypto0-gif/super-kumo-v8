"""Isolated TEST_ONLY consumer for hash-pinned synthetic BTC envelopes."""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import sys
import sysconfig
import tempfile

POLICY = {'schema': 'aql.btc.test-consumer.v1', 'strategy': 'EMA_8_21_CROSS_LONG_ONLY_V1',
          'max_ack_age_ms': 50, 'decision_slots': 8, 'holdout_start_ms': 1795392000000,
          'fee_bps_per_side': 10, 'slippage_bps_per_side': 5,
          'orders': 0, 'trading_authority': 'NONE'}


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def no_network(event, _args):
    if event.startswith('socket.') or event == 'subprocess.Popen':
        raise PermissionError('TEST_ONLY_NO_NETWORK')


def scoped(path):
    temp = Path(tempfile.gettempdir()).resolve()
    require(path.is_absolute() and path != temp and path.is_relative_to(temp)
            and path.resolve() == path and not path.is_symlink(), 'PRIVATE_FIXTURE_SCOPE')
    return path


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
            and 0 < path.stat().st_size <= 1024 * 1024, 'FIXTURE_FILE_SCOPE')
    raw = path.read_bytes()
    body = json.loads(raw)
    require(raw == encode(body), 'NONCANONICAL_ARTIFACT')
    return raw, body


def write_once(path, value):
    raw = encode(value)
    partial = path.with_suffix('.pending')
    with partial.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(partial.read_bytes() == raw, 'RECEIPT_READBACK')
    os.link(partial, path)
    partial.unlink()
    require(path.read_bytes() == raw, 'RECEIPT_READBACK')
    return digest(raw)


def verify_row(row, pin, kind, run_id):
    require(type(row) is dict and set(row) == {'run_id', 'kind', 'previous_sha256', 'payload'}
            and row['run_id'] == run_id and row['kind'] == kind
            and digest(encode(row)) == pin, 'UPSTREAM_ROW_BINDING')
    return row['payload']


def decide(envelope, run_id, upstream, expected_slot):
    require(set(envelope) == {'schema', 'run_id', 'strategy', 'upstream_manifest_sha256',
                              'slot', 'arrival_ms', 'decision', 'decision_sha256',
                              'indicator', 'indicator_sha256', 'ack', 'ack_sha256'},
            'ENVELOPE_SCHEMA')
    require(envelope['schema'] == 'aql.btc.synthetic-handoff.v1'
            and envelope['run_id'] == run_id and envelope['strategy'] == POLICY['strategy']
            and envelope['upstream_manifest_sha256'] == upstream
            and envelope['slot'] == expected_slot, 'ENVELOPE_IDENTITY')
    decision = verify_row(envelope['decision'], envelope['decision_sha256'], 'decision', run_id)
    require(decision['slot'] == expected_slot, 'DECISION_SLOT')
    if decision.get('status') == 'UNAVAILABLE':
        require(decision.get('reason') in ('GAP', 'CLOCK', 'FINALITY')
                and all(envelope[key] is None for key in
                        ('arrival_ms', 'indicator', 'indicator_sha256', 'ack', 'ack_sha256')),
                'UNAVAILABLE_EVIDENCE')
        return 'UNAVAILABLE'
    indicator = verify_row(envelope['indicator'], envelope['indicator_sha256'], 'indicators', run_id)
    ack = verify_row(envelope['ack'], envelope['ack_sha256'], 'ack', run_id)
    signal = indicator['signal']
    require(decision['indicator_sha256'] == envelope['indicator_sha256']
            and envelope['decision']['previous_sha256'] == envelope['indicator_sha256']
            and envelope['ack']['previous_sha256'] == envelope['decision_sha256']
            and decision['signal'] == ('NO_SIGNAL' if signal == 'HOLD' else signal)
            and ack['run_id'] == run_id and ack['decision_sha256'] == envelope['decision_sha256']
            and ack['payload_sha256'] == digest(encode(decision)), 'DECISION_ACK_BINDING')
    arrival = envelope['arrival_ms']
    require(type(arrival) is int
            and indicator['grid_reference_ms'] <= decision['receipt_utc_ms']
            < decision['fixture_commit_ms'] < decision['planned_decision_ms']
            < ack['fixture_ack_ms'] < arrival < POLICY['holdout_start_ms']
            and arrival - ack['fixture_ack_ms'] <= POLICY['max_ack_age_ms'], 'ARRIVAL_CAUSALITY')
    return {'ENTER_LONG': 'SIM_ENTER', 'EXIT_LONG': 'SIM_EXIT', 'HOLD': 'NO_ACTION'}[signal]



RECEIPT_LIMIT = 4096
PUBLICATION_LIMIT = (8 + 1) * RECEIPT_LIMIT
STOP_RESERVE = RECEIPT_LIMIT


def publication_inventory(output):
    result = {}
    for path in sorted(output.iterdir()):
        require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
                and len(result) < 10 and path.stat().st_size <= RECEIPT_LIMIT,
                'PUBLICATION_INVENTORY_SCOPE')
        raw = path.read_bytes()
        result[path.name] = {'size': len(raw), 'sha256': digest(raw)}
    return result


def publish_receipts(output, receipts, anchor_pin):
    output.mkdir(mode=0o700)
    written = 0
    try:
        for receipt in receipts:
            size = len(encode(receipt))
            require(size <= RECEIPT_LIMIT and written + size <= PUBLICATION_LIMIT - STOP_RESERVE,
                    'RECEIPT_BUDGET')
            write_once(output / f"{receipt['slot']}.json", receipt)
            written += size
        terminal = {'schema': 'aql.btc.consumer-publication.v1', 'status': 'COMPLETE',
                    'handoff_anchor_sha256': anchor_pin, 'files': publication_inventory(output)}
        require(len(encode(terminal)) <= STOP_RESERVE, 'TERMINAL_BUDGET')
        write_once(output / 'terminal.json', terminal)
    except (OSError, ValueError, KeyboardInterrupt) as error:
        # Preserve any completed receipt and any staged bytes. A separate
        # create-only marker also fails closed if terminal.json already exists.
        try:
            files = publication_inventory(output)
            stop = {'schema': 'aql.btc.consumer-publication.v1', 'status': 'STOP',
                    'reason': ('INTERRUPTED' if isinstance(error, KeyboardInterrupt)
                               else 'STORAGE_IO' if isinstance(error, OSError) else 'INVALID_PUBLICATION'),
                    'handoff_anchor_sha256': anchor_pin, 'files': files}
            require(len(encode(stop)) <= STOP_RESERVE and
                    sum(row['size'] for row in files.values()) + len(encode(stop)) <= PUBLICATION_LIMIT,
                    'STOP_BUDGET')
            write_once(output / 'stop.json', stop)
        except (OSError, ValueError, KeyboardInterrupt) as stop_error:
            raise ValueError('STOP_NOT_PERSISTED') from stop_error
        raise ValueError('STOP_PERSISTED') from error


def runtime_pin():
    # Same inventory contract as the independently executed parent pin:
    # Python executable, stdlib code and extensions, and Python runtime libraries.
    # Isolated no-site execution excludes package/site customization.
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
    return digest(encode({'implementation': platform.python_implementation(),
                 'version': sys.version, 'platform': sys.platform,
                 'byteorder': sys.byteorder, 'float': list(sys.float_info),
                 'executable_sha256': digest(Path(sys.executable).read_bytes()),
                 'stdlib': inventory, 'runtime_libraries': libraries}))


def consume(batch_path, output, *, batch_pin, run_id, upstream, policy_pin, expected_runtime, anchor_pin):
    scoped(batch_path)
    scoped(output)
    require(batch_path.parent == output.parent and batch_path != output, 'FIXTURE_SIBLINGS')
    raw, batch = read(batch_path)
    require(digest(raw) == batch_pin and policy_pin == digest(encode(POLICY))
            and set(batch) == {'schema', 'envelopes'}
            and batch['schema'] == 'aql.btc.synthetic-handoff-batch.v1'
            and len(batch['envelopes']) == POLICY['decision_slots'], 'BATCH_PIN_OR_SCOPE')
    receipts, decisions, frozen = [], set(), False
    code_pin = digest(Path(__file__).read_bytes())
    require(runtime_pin() == expected_runtime, 'CONSUMER_RUNTIME_PIN')
    anchor = {'schema': 'aql.btc.handoff-anchor.v1', 'run_id': run_id,
              'upstream_manifest_sha256': upstream, 'batch_sha256': batch_pin,
              'consumer_code_sha256': code_pin, 'policy_sha256': policy_pin,
              'runtime_sha256': expected_runtime}
    require(digest(encode(anchor)) == anchor_pin, 'HANDOFF_ANCHOR_PIN')
    for slot, envelope in enumerate(batch['envelopes'], 96):
        action = decide(envelope, run_id, upstream, slot)
        decision = envelope['decision_sha256']
        require(decision not in decisions and (not frozen or action == 'UNAVAILABLE'),
                'DUPLICATE_OR_FROZEN_DECISION')
        decisions.add(decision)
        frozen |= action == 'UNAVAILABLE'
        receipts.append({'schema': 'aql.btc.test-consumer-receipt.v1', 'grade': 'SYNTHETIC_TESTED',
                         'run_id': run_id, 'batch_sha256': batch_pin, 'upstream_manifest_sha256': upstream,
                         'handoff_anchor_sha256': anchor_pin,
                         'consumer_code_sha256': code_pin, 'policy_sha256': policy_pin,
                         'envelope_sha256': digest(encode(envelope)), 'decision_sha256': decision,
                         'producer_ack_sha256': envelope['ack_sha256'], 'slot': slot,
                         'receipt_fixture_ms': envelope['arrival_ms'], 'action': action})
    # Validate the entire batch before creating a receipt. Replays refuse the
    # existing root, and a partial publication cannot pass downstream inventory.
    publish_receipts(output, receipts, anchor_pin)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('batch', type=Path)
    args.add_argument('output', type=Path)
    for name in ('batch-pin', 'run-id', 'upstream', 'policy-pin', 'runtime-pin', 'anchor-pin'):
        args.add_argument('--' + name, required=True)
    options = args.parse_args()
    require(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode, 'USE_PYTHON_I_B_S')
    sys.addaudithook(no_network)
    try:
        consume(options.batch, options.output, batch_pin=options.batch_pin, run_id=options.run_id,
                upstream=options.upstream, policy_pin=options.policy_pin,
                expected_runtime=options.runtime_pin, anchor_pin=options.anchor_pin)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f'CONSUMER_REFUSED {type(error).__name__}: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
