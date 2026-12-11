"""Standalone synthetic integration. The previous GATE-01 fixture is immutable."""
import json
from pathlib import Path
import subprocess
import sys

from tools import btc_live_plumbing_test as upstream

CONSUMER = Path(__file__).with_name('btc_plumbing_test_consumer.py').resolve()
STRATEGY = 'EMA_8_21_CROSS_LONG_ONLY_V1'
POLICY = {'schema': 'aql.btc.test-consumer.v1', 'strategy': STRATEGY,
          'max_ack_age_ms': 50, 'decision_slots': 8, 'holdout_start_ms': 1795392000000,
          'fee_bps_per_side': 10, 'slippage_bps_per_side': 5,
          'orders': 0, 'trading_authority': 'NONE'}
ACTIONS = {'ENTER_LONG': 'SIM_ENTER', 'EXIT_LONG': 'SIM_EXIT', 'NO_SIGNAL': 'NO_ACTION'}
require, encode, digest, seal = upstream.require, upstream.canonical, upstream.digest, upstream.seal


def read_artifact(path, limit):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
            and 0 < path.stat().st_size <= limit, 'MODEL_ARTIFACT_SCOPE')
    return path.read_bytes()


def snapshot(root):
    return {file.name: digest(file.read_bytes()) for file in root.iterdir()}


def fresh_runtime_pin():
    # Keep the frozen upstream producer intact, but read the inventory afresh
    # for each downstream evidence check.
    return upstream.runtime_pin.__wrapped__()


def upstream_projection(root, scenario):
    frames = upstream.generated(scenario)
    spec = upstream.plan(scenario, frames, upstream.CONFIG['limit'])
    require(spec['runtime_sha256'] == fresh_runtime_pin(), 'UPSTREAM_RUNTIME_PIN')
    upstream_pin = upstream.verify(root, spec, frames)
    rows = upstream.read_ledger(root, spec['limit'])
    run_id = seal(spec)
    by_pin = {digest(raw): entry for _, entry, raw in rows}
    acks = {entry['payload']['decision_sha256']: (entry, digest(raw))
            for _, entry, raw in rows if entry['kind'] == 'ack'}
    envelopes, observations = [], {}
    for _, decision, raw in rows:
        if decision['kind'] != 'decision':
            continue
        value = decision['payload']
        decision_pin = digest(raw)
        ack, ack_pin = acks.get(decision_pin, (None, None))
        indicator_pin = value.get('indicator_sha256')
        indicator = by_pin.get(indicator_pin)
        if indicator is not None:
            candle_pin = indicator['payload']['candle_sha256']
            observations[value['slot']] = (
                candle_pin, by_pin[candle_pin]['payload']['record'][5], value['receipt_utc_ms'])
        envelopes.append({'schema': 'aql.btc.synthetic-handoff.v1', 'run_id': run_id,
                          'strategy': STRATEGY, 'upstream_manifest_sha256': upstream_pin,
                          'slot': value['slot'], 'arrival_ms': ack['payload']['fixture_ack_ms'] + 1 if ack else None,
                          'decision': decision, 'decision_sha256': decision_pin,
                          'indicator': indicator, 'indicator_sha256': indicator_pin,
                          'ack': ack, 'ack_sha256': ack_pin})
    require([row['slot'] for row in envelopes] == list(range(96, 104)), 'HANDOFF_SCOPE')
    return {'schema': 'aql.btc.synthetic-handoff-batch.v1', 'envelopes': envelopes}, observations, run_id, upstream_pin


def handoff_anchor(batch_pin, run_id, upstream_pin, consumer_pin):
    return {'schema': 'aql.btc.handoff-anchor.v1', 'run_id': run_id,
            'upstream_manifest_sha256': upstream_pin, 'batch_sha256': batch_pin,
            'consumer_code_sha256': consumer_pin, 'policy_sha256': seal(POLICY),
            'runtime_sha256': fresh_runtime_pin()}


def consumer_command(root, batch_pin, run_id, upstream_pin, consumer_pin):
    anchor = handoff_anchor(batch_pin, run_id, upstream_pin, consumer_pin)
    return [sys.executable, '-I', '-B', '-S', str(CONSUMER), str(root / 'handoff.json'),
            str(root / 'receipts'), '--batch-pin', batch_pin, '--run-id', run_id,
            '--upstream', upstream_pin, '--policy-pin', seal(POLICY),
            '--runtime-pin', anchor['runtime_sha256'], '--anchor-pin', seal(anchor)]


def verified_receipts(root, batch, run_id, upstream_pin, consumer_pin):
    """Read and bind every immutable consumer receipt before model consumption."""
    require(digest(CONSUMER.read_bytes()) == consumer_pin, 'CONSUMER_CODE_PIN')
    path = root / 'receipts'
    require(path.is_dir() and not path.is_symlink(), 'CONSUMER_RECEIPTS_MISSING')
    anchor_pin = seal(handoff_anchor(seal(batch), run_id, upstream_pin, consumer_pin))
    require({item.name for item in path.iterdir()} ==
            {f'{slot}.json' for slot in range(96, 104)} | {'terminal.json'},
            'CONSUMER_RECEIPT_INVENTORY')
    result, files = [], {}
    for envelope in batch['envelopes']:
        slot, value = envelope['slot'], envelope['decision']['payload']
        action = 'UNAVAILABLE' if value.get('status') == 'UNAVAILABLE' else ACTIONS[value['signal']]
        expected = {'schema': 'aql.btc.test-consumer-receipt.v1', 'grade': 'SYNTHETIC_TESTED',
                    'run_id': run_id, 'batch_sha256': seal(batch), 'upstream_manifest_sha256': upstream_pin,
                    'handoff_anchor_sha256': anchor_pin,
                    'consumer_code_sha256': consumer_pin, 'policy_sha256': seal(POLICY),
                    'envelope_sha256': seal(envelope), 'decision_sha256': envelope['decision_sha256'],
                    'producer_ack_sha256': envelope['ack_sha256'], 'slot': slot,
                    'receipt_fixture_ms': envelope['arrival_ms'], 'action': action}
        item = path / f'{slot}.json'
        require(item.is_file() and not item.is_symlink() and item.stat().st_nlink == 1
                and item.stat().st_size <= 4096, 'CONSUMER_RECEIPT_SCOPE')
        raw = item.read_bytes()
        require(raw == encode(expected), 'CONSUMER_RECEIPT_BINDING')
        result.append((expected, digest(raw)))
        files[item.name] = {'size': len(raw), 'sha256': digest(raw)}
    terminal = {'schema': 'aql.btc.consumer-publication.v1', 'status': 'COMPLETE',
                'handoff_anchor_sha256': anchor_pin, 'files': files}
    require(read_artifact(path / 'terminal.json', 4096) == encode(terminal),
            'CONSUMER_TERMINAL_BINDING')
    return result


def verify_consumer_stop(root, anchor_pin):
    """Verify a diagnostic publication independently of the child exit text."""
    directory = root / 'receipts'
    require(directory.is_dir() and not directory.is_symlink(), 'STOP_SCOPE')
    raw = read_artifact(directory / 'stop.json', 4096)
    stop = json.loads(raw)
    files = {}
    used = len(raw)
    allowed = {f'{slot}.{suffix}' for slot in range(96, 104) for suffix in ('json', 'pending')}
    allowed.update(('terminal.json', 'terminal.pending'))
    for path in directory.iterdir():
        if path.name == 'stop.json':
            continue
        require(path.name in allowed and len(files) < 9, 'STOP_SCOPE')
        content = read_artifact(path, 4096) if path.stat().st_size else b''
        require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, 'STOP_SCOPE')
        used += len(content)
        files[path.name] = {'size': len(content), 'sha256': digest(content)}
    require(used <= 9 * 4096 and stop.get('reason') in
            ('INTERRUPTED', 'STORAGE_IO', 'INVALID_PUBLICATION'), 'STOP_SCOPE')
    expected = {'schema': 'aql.btc.consumer-publication.v1', 'status': 'STOP',
                'reason': stop['reason'], 'handoff_anchor_sha256': anchor_pin, 'files': files}
    require(raw == encode(expected), 'STOP_BINDING')
    return digest(raw)


def handoff(root, source, scenario, consumer_pin):
    upstream.check_root(root)
    require(not root.is_relative_to(source) and not source.is_relative_to(root), 'FIXTURE_ROOT_OVERLAP')
    require(digest(CONSUMER.read_bytes()) == consumer_pin, 'CONSUMER_CODE_PIN')
    batch, _, run_id, upstream_pin = upstream_projection(source, scenario)
    before = snapshot(source)
    root.mkdir(mode=0o700)
    upstream.publish_terminal(root / 'handoff.json', encode(batch))
    anchor = handoff_anchor(seal(batch), run_id, upstream_pin, consumer_pin)
    upstream.publish_terminal(root / 'anchor.json', encode(anchor))
    child = subprocess.run(consumer_command(root, seal(batch), run_id, upstream_pin, consumer_pin),
                           capture_output=True, text=True, timeout=30)
    require(snapshot(source) == before, 'UPSTREAM_EVIDENCE_CHANGED')
    if child.returncode:
        try:
            stop_pin = verify_consumer_stop(root, seal(anchor))
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise ValueError('CONSUMER_PROCESS_REFUSED_NO_VERIFIED_STOP') from error
        raise ValueError('CONSUMER_PROCESS_REFUSED_VERIFIED_STOP:' + stop_pin)
    verified_receipts(root, batch, run_id, upstream_pin, consumer_pin)
    process = {'interpreter_sha256': digest(Path(sys.executable).read_bytes()),
               'consumer_sha256': consumer_pin, 'isolated': True, 'no_bytecode': True, 'no_site': True,
               'handoff_anchor_sha256': seal(anchor),
               'exit_code': child.returncode, 'stdout_sha256': digest(child.stdout.encode()),
               'stderr_sha256': digest(child.stderr.encode()), 'batch_sha256': seal(batch),
               'policy_sha256': seal(POLICY), 'upstream_pre': before, 'upstream_post': snapshot(source)}
    upstream.publish_terminal(root / 'process.json', encode(process))
    return seal(process)


def consume_into_model(root, source, scenario, consumer_pin):
    batch, observed, run_id, source_pin = upstream_projection(source, scenario)
    require(read_artifact(root / 'handoff.json', 1024 * 1024) == encode(batch), 'SEALED_HANDOFF_MISMATCH')
    process = check_process(root, source, batch, consumer_pin)
    receipts = verified_receipts(root, batch, run_id, source_pin, consumer_pin)
    # The model has no direct signal input. It processes only receipts verified
    # against the isolated child's batch and the immutable upstream evidence.
    results = upstream.Chain(run_id, upstream.CONFIG['limit'], root)
    results.write('handoff', {'process_sha256': seal(process), 'batch_sha256': seal(batch)})
    pending = position = lifecycle_tip = None
    frozen = False
    for receipt, pin in receipts:
        action, slot = receipt['action'], receipt['slot']
        results.write('consumed', {'slot': slot, 'receipt_sha256': pin, 'action': action})
        if action == 'UNAVAILABLE':
            frozen = True
            pending = None
            continue
        require(not frozen, 'CONSUMER_FROZEN')
        if pending:
            prior, prior_pin, position_id = pending
            candle, price, seen = observed[slot]
            enter = prior['action'] == 'SIM_ENTER'
            require(seen > prior['receipt_fixture_ms'] and (position is None if enter else
                    position is not None and position['position_id'] == position_id), 'FILL_CAUSALITY')
            slippage = POLICY['slippage_bps_per_side'] / 10_000
            execution = price * (1 + slippage if enter else 1 - slippage)
            fee = execution * POLICY['fee_bps_per_side'] / 10_000
            event = {'status': 'MODELED_FILL', 'transition': 'TRIGGERED' if enter else 'CLOSED',
                     'position_id': position_id, 'side': prior['action'],
                     'lifecycle_predecessor': lifecycle_tip, 'receipt_sha256': prior_pin,
                     'decision_sha256': prior['decision_sha256'], 'ack_sha256': prior['producer_ack_sha256'],
                     'observation_sha256': candle, 'observation_receipt_ms': seen,
                     'execution_price': execution, 'fee': fee}
            if enter:
                position = {'position_id': position_id, 'cost': execution + fee}
            else:
                event['net_outcome'] = execution - fee - position['cost']
                position = None
            lifecycle_tip = results.write('event', event)
            pending = None
        if action == 'SIM_ENTER' and position is None:
            identity = seal({'run_id': run_id, 'entry_receipt_sha256': pin})
            for state in ('WATCH', 'ARMED'):
                lifecycle_tip = results.write('transition', {
                    'state': state, 'position_id': identity, 'receipt_sha256': pin,
                    'lifecycle_predecessor': lifecycle_tip})
            pending = receipt, pin, identity
        elif action == 'SIM_EXIT' and position is not None:
            pending = receipt, pin, position['position_id']
    events = [json.loads(raw)['payload'] for raw in results.rows.values() if json.loads(raw)['kind'] == 'event']
    complete = any(entry['transition'] == 'TRIGGERED' and exit['transition'] == 'CLOSED'
                   and entry['position_id'] == exit['position_id']
                   for index, entry in enumerate(events) for exit in events[index + 1:])
    results.write('manifest', terminal(frozen, position is not None, complete,
                                      sum(r['producer_ack_sha256'] is not None for r, _ in receipts)),
                  terminal=True)
    return results.previous


def terminal(frozen, position_open, complete, acks):
    return {'grade': 'SYNTHETIC_TESTED', 'producer_ack_grade': 'SYNTHETIC_TESTED' if acks else 'UNAVAILABLE',
            'producer_ack_count': acks, 'consumer_receipt_count': 8, 'consumer_consumed_count': 8,
            'consumer_grade': 'SYNTHETIC_TESTED', 'lifecycle_grade': 'SYNTHETIC_TESTED' if complete else 'INCOMPLETE',
            'status': 'UNAVAILABLE' if frozen else 'SYNTHETIC_TESTED',
            'terminal_position': 'OPEN' if position_open else 'FLAT',
            'native_live': 'UNEXECUTED', 'orders': 0, 'trading_authority': 'NONE'}


def check_process(root, source, batch, consumer_pin):
    first = batch['envelopes'][0]
    anchor = handoff_anchor(seal(batch), first['run_id'], first['upstream_manifest_sha256'],
                            consumer_pin)
    require(read_artifact(root / 'anchor.json', 4096) == encode(anchor), 'HANDOFF_ANCHOR_BINDING')
    expected = {'interpreter_sha256': digest(Path(sys.executable).read_bytes()),
                'consumer_sha256': consumer_pin, 'isolated': True, 'no_bytecode': True, 'no_site': True,
               'handoff_anchor_sha256': seal(anchor),
                'exit_code': 0, 'stdout_sha256': digest(b''), 'stderr_sha256': digest(b''),
                'batch_sha256': seal(batch), 'policy_sha256': seal(POLICY),
                'upstream_pre': snapshot(source), 'upstream_post': snapshot(source)}
    require(read_artifact(root / 'process.json', 128 * 1024) == encode(expected), 'PROCESS_OR_UPSTREAM_BINDING')
    return expected


def verify_model(root, source, scenario, consumer_pin):
    """Independently interpret downstream rows against verified receipts and source."""
    upstream.check_root(root)
    require(root.resolve() == root, 'MODEL_ROOT_SCOPE')
    batch, observed, run_id, source_pin = upstream_projection(source, scenario)
    require(read_artifact(root / 'handoff.json', 1024 * 1024) == encode(batch), 'SEALED_HANDOFF_MISMATCH')
    process = check_process(root, source, batch, consumer_pin)
    receipts = verified_receipts(root, batch, run_id, source_pin, consumer_pin)
    items = iter(sorted(item for item in root.iterdir()
                        if item.name not in ('handoff.json', 'process.json', 'anchor.json', 'receipts')))
    previous = None
    ordinal = 0

    def next_row(kind, expected):
        nonlocal ordinal, previous
        path = next(items, None)
        require(path is not None and path.name == f'{ordinal:04d}-{kind}.json'
                and path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
                and path.stat().st_size <= 16384, 'MODEL_LEDGER_SCOPE')
        raw = path.read_bytes()
        row = {'run_id': run_id, 'kind': kind, 'previous_sha256': previous, 'payload': expected}
        require(raw == encode(row), 'MODEL_LEDGER_SEMANTICS:' + kind)
        previous = digest(raw)
        ordinal += 1

    next_row('handoff', {'process_sha256': seal(process), 'batch_sha256': seal(batch)})
    held = waiting = lifecycle_tip = None
    closed_positions = set()
    unavailable = False
    for current, receipt_pin in receipts:
        slot, action = current['slot'], current['action']
        next_row('consumed', {'slot': slot, 'receipt_sha256': receipt_pin, 'action': action})
        if action == 'UNAVAILABLE':
            waiting = None
            unavailable = True
            continue
        require(not unavailable, 'MODEL_FROZEN')
        if waiting is not None:
            prior_receipt, prior_pin, identity = waiting
            observation, quote, arrived = observed[slot]
            direction = prior_receipt['action']
            buying = direction == 'SIM_ENTER'
            require(arrived > prior_receipt['receipt_fixture_ms']
                    and (held is None if buying else held is not None and held[0] == identity),
                    'INVALID_MODEL_POSITION_OR_TIMING')
            slippage = POLICY['slippage_bps_per_side']
            execution = quote * (1 + (slippage if buying else -slippage) / 10_000)
            fee = execution * POLICY['fee_bps_per_side'] / 10_000
            payload = {'status': 'MODELED_FILL', 'position_id': identity, 'side': direction,
                       'transition': 'TRIGGERED' if buying else 'CLOSED', 'receipt_sha256': prior_pin,
                       'lifecycle_predecessor': lifecycle_tip,
                       'ack_sha256': prior_receipt['producer_ack_sha256'],
                       'decision_sha256': prior_receipt['decision_sha256'],
                       'observation_sha256': observation, 'observation_receipt_ms': arrived,
                       'execution_price': execution, 'fee': fee}
            if buying:
                held = (identity, execution + fee)
            else:
                payload['net_outcome'] = execution - fee - held[1]
                closed_positions.add(identity)
                held = None
            next_row('event', payload)
            lifecycle_tip = previous
            waiting = None
        if action == 'SIM_ENTER' and held is None:
            identity = seal({'run_id': run_id, 'entry_receipt_sha256': receipt_pin})
            for state in ('WATCH', 'ARMED'):
                next_row('transition', {'state': state, 'position_id': identity,
                                        'receipt_sha256': receipt_pin, 'lifecycle_predecessor': lifecycle_tip})
                lifecycle_tip = previous
            waiting = current, receipt_pin, identity
        elif action == 'SIM_EXIT' and held is not None:
            waiting = current, receipt_pin, held[0]
    next_row('manifest', terminal(unavailable, held is not None, bool(closed_positions),
                                  sum(receipt['producer_ack_sha256'] is not None
                                      for receipt, _ in receipts)))
    require(next(items, None) is None, 'MODEL_LEDGER_EXTRA')
    return previous
