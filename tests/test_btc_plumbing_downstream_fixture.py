import ast
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools import btc_plumbing_downstream_fixture as fixture

upstream = fixture.upstream
PIN = fixture.digest(fixture.CONSUMER.read_bytes())


def produce(tmp_path, scenario):
    source = tmp_path / 'source'
    frames = upstream.generated(scenario)
    run = upstream.plan(scenario, frames, upstream.CONFIG['limit'])
    upstream.run(run, frames, source)
    return source


def model_rows(root, kind):
    return [json.loads(path.read_bytes())['payload'] for path in sorted(root.glob(f'*-{kind}.json'))]


@pytest.mark.parametrize(('scenario', 'actions', 'fills', 'terminal'), [
    ('positive', {'SIM_ENTER', 'SIM_EXIT', 'NO_ACTION'}, 2, 'FLAT'),
    ('flat', {'NO_ACTION'}, 0, 'FLAT'),
    ('gap', {'SIM_ENTER', 'NO_ACTION', 'UNAVAILABLE'}, 1, 'OPEN'),
    ('clock', {'SIM_ENTER', 'NO_ACTION', 'UNAVAILABLE'}, 1, 'OPEN'),
    ('finality', {'SIM_ENTER', 'NO_ACTION', 'UNAVAILABLE'}, 1, 'OPEN'),
])
def test_interprocess_fixture(tmp_path, monkeypatch, scenario, actions, fills, terminal):
    source = produce(tmp_path, scenario)
    before = fixture.snapshot(source)
    root = tmp_path / 'model'
    fixture.handoff(root, source, scenario, PIN)
    assert not model_rows(root, 'consumed')  # Receipt creation is not consumption.
    manifest = fixture.consume_into_model(root, source, scenario, PIN)
    assert fixture.snapshot(source) == before
    monkeypatch.setattr(fixture, 'consume_into_model', lambda *_: pytest.fail('verification used writer'))
    assert fixture.verify_model(root, source, scenario, PIN) == manifest
    consumed = model_rows(root, 'consumed')
    assert len(consumed) == 8 and {row['action'] for row in consumed} == actions
    events = model_rows(root, 'event')
    assert len(events) == fills
    for event in events:
        match, = (row for row in consumed if row['receipt_sha256'] == event['receipt_sha256'])
        assert match['action'] == event['side']
    report, = model_rows(root, 'manifest')
    assert report['terminal_position'] == terminal
    assert report['status'] == ('UNAVAILABLE' if 'UNAVAILABLE' in actions else 'SYNTHETIC_TESTED')
    if fills == 2:
        entry, exit = events
        assert entry['position_id'] == exit['position_id'] and exit['net_outcome'] < 0
    assert report['lifecycle_grade'] == ('SYNTHETIC_TESTED' if fills == 2 else 'INCOMPLETE')


@pytest.mark.parametrize('fault', ['tampered', 'wrong_run', 'wrong_strategy', 'missing_ack',
                                   'wrong_payload', 'wrong_indicator', 'wrong_decision',
                                   'late', 'duplicate'])
def test_consumer_refuses_invalid_envelopes(tmp_path, fault):
    source = produce(tmp_path, 'positive')
    batch, _, run_id, upstream_pin = fixture.upstream_projection(source, 'positive')
    input_pin = fixture.seal(batch)
    first = batch['envelopes'][0]
    if fault == 'tampered':
        first['arrival_ms'] += 1
    elif fault == 'wrong_run':
        first['run_id'] = '0' * 64
    elif fault == 'wrong_strategy':
        first['strategy'] = 'OTHER'
    elif fault == 'missing_ack':
        first['ack'] = None
    elif fault == 'wrong_payload':
        first['ack']['payload']['payload_sha256'] = '0' * 64
        first['ack_sha256'] = fixture.seal(first['ack'])
    elif fault == 'wrong_indicator':
        first['indicator_sha256'] = '0' * 64
    elif fault == 'wrong_decision':
        first['decision_sha256'] = '0' * 64
    elif fault == 'late':
        first['arrival_ms'] += 50
    else:
        batch['envelopes'][1] = first
    (tmp_path / 'handoff.json').write_bytes(fixture.encode(batch))
    pin = input_pin if fault == 'tampered' else fixture.seal(batch)
    result = subprocess.run(fixture.consumer_command(tmp_path, pin, run_id, upstream_pin),
                            capture_output=True, text=True)
    assert result.returncode == 2, result.stderr
    assert not (tmp_path / 'receipts').exists()


@pytest.mark.parametrize('fault', ['missing', 'altered'])
def test_model_requires_verified_consumer_receipts(tmp_path, fault):
    source = produce(tmp_path, 'positive')
    root = tmp_path / 'model'
    fixture.handoff(root, source, 'positive', PIN)
    path = root / 'receipts/96.json'
    if fault == 'missing':
        path.unlink()
    else:
        receipt = json.loads(path.read_bytes())
        receipt['action'] = 'NO_ACTION'
        path.write_bytes(fixture.encode(receipt))
    with pytest.raises(ValueError, match='CONSUMER_RECEIPT'):
        fixture.consume_into_model(root, source, 'positive', PIN)
    assert not model_rows(root, 'event')


def test_duplicate_interprocess_run_preserves_receipts(tmp_path):
    source = produce(tmp_path, 'positive')
    root = tmp_path / 'model'
    fixture.handoff(root, source, 'positive', PIN)
    batch, _, run_id, upstream_pin = fixture.upstream_projection(source, 'positive')
    before = fixture.snapshot(root / 'receipts')
    result = subprocess.run(fixture.consumer_command(root, fixture.seal(batch), run_id, upstream_pin),
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert fixture.snapshot(root / 'receipts') == before
    assert not model_rows(root, 'consumed')


def test_consumer_isolated_import_inventory_and_socket_denial(tmp_path):
    source = produce(tmp_path, 'positive')
    batch, _, run_id, upstream_pin = fixture.upstream_projection(source, 'positive')
    (tmp_path / 'handoff.json').write_bytes(fixture.encode(batch))
    command = fixture.consumer_command(tmp_path, fixture.seal(batch), run_id, upstream_pin)
    # Probe the very same entrypoint in the child process, without importing
    # it into the model or adding any fixture calls to its CLI.
    probe = """
import runpy, socket, sys
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
except SystemExit as exc:
    assert exc.code == 0
extras = set(name.split('.')[0] for name in sys.modules) - sys.stdlib_module_names - {'__main__'}
assert not extras, extras
try:
    socket.socket()
except PermissionError as exc:
    assert str(exc) == 'TEST_ONLY_NO_NETWORK'
else:
    raise AssertionError('socket permitted')
"""
    parsed = ast.parse(Path(command[3]).read_bytes())
    assert all(alias.name in sys.stdlib_module_names for node in ast.walk(parsed)
               if isinstance(node, ast.Import) for alias in node.names)
    assert all(node.module in sys.stdlib_module_names for node in ast.walk(parsed)
               if isinstance(node, ast.ImportFrom))
    result = subprocess.run([*command[:3], '-c', probe, *command[3:]], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_independent_verifier_rejects_resealed_consumer_event(tmp_path):
    source = produce(tmp_path, 'positive')
    root = tmp_path / 'model'
    fixture.handoff(root, source, 'positive', PIN)
    fixture.consume_into_model(root, source, 'positive', PIN)
    previous = None
    for path in sorted(root.glob('[0-9]*.json')):
        row = json.loads(path.read_bytes())
        row['previous_sha256'] = previous
        if row['kind'] == 'event' and row['payload']['transition'] == 'CLOSED':
            row['payload']['receipt_sha256'] = 'f' * 64
        raw = fixture.encode(row)
        path.write_bytes(raw)
        previous = fixture.digest(raw)
    with pytest.raises(ValueError, match='MODEL_LEDGER_SEMANTICS:event'):
        fixture.verify_model(root, source, 'positive', PIN)


def test_readonly_verifier_rechecks_upstream_and_consumer_artifacts(tmp_path):
    source = produce(tmp_path, 'positive')
    root = tmp_path / 'model'
    fixture.handoff(root, source, 'positive', PIN)
    fixture.consume_into_model(root, source, 'positive', PIN)
    receipt = root / 'receipts/96.json'
    original = receipt.read_bytes()
    receipt.unlink()
    with pytest.raises(ValueError, match='CONSUMER_RECEIPT_INVENTORY'):
        fixture.verify_model(root, source, 'positive', PIN)
    receipt.write_bytes(original)
    input_path = next(source.glob('*-raw.json'))
    input_path.write_bytes(input_path.read_bytes() + b' ')
    with pytest.raises(ValueError, match='ARTIFACT_FORMAT'):
        fixture.verify_model(root, source, 'positive', PIN)
