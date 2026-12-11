import ast
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools import btc_live_plumbing_test as plumbing


def rows(chain, kind):
    return [row['payload'] for raw in chain.rows.values()
            if (row := json.loads(raw))['kind'] == kind]


def exercise(scenario, root=None, limit=plumbing.CONFIG['limit']):
    frames = plumbing.generated(scenario)
    spec = plumbing.plan(scenario, frames, limit)
    return plumbing.run(spec, frames, root), spec, frames


def test_positive_fixture_readback_and_causality(tmp_path):
    root = tmp_path / 'fresh'
    chain, plan, frames = exercise('positive', root)
    assert plumbing.verify(root, plan, frames) == chain.previous
    assert exercise('positive')[0].rows == chain.rows
    events = rows(chain, 'event')
    assert [event['side'] for event in events] == ['ENTER_LONG', 'EXIT_LONG']
    assert all(event['status'] == 'MODELED_FILL' for event in events)
    assert events[-1]['outcome_net'] < 0
    assert len(rows(chain, 'ack')) == len(rows(chain, 'decision')) == 8
    decisions = {plumbing.digest(raw): json.loads(raw)['payload'] for name, raw in chain.rows.items()
                 if '-decision.' in name}
    for event in events:
        decision = decisions[event['decision_sha256']]
        assert event['observation_utc_ms'] > decision['planned_decision_ms']
        assert decision['planned_decision_ms'] > decision['committed_at_ms'] > decision['receipt_utc_ms']
    result, = rows(chain, 'manifest')
    assert result['status'] == 'SYNTHETIC_TESTED'
    assert result['orders'] == 0 and result['trading_authority'] == 'NONE'


@pytest.mark.parametrize(('scenario', 'reason'), [('gap', 'GAP'), ('clock', 'CLOCK'),
                                                   ('finality', 'FINALITY')])
def test_unavailable_remaining_slots_freeze(scenario, reason):
    chain, _, _ = exercise(scenario)
    result, = rows(chain, 'manifest')
    assert result['reason'] == reason and result['unavailable'] == 6
    assert [row['slot'] for row in rows(chain, 'decision') if row.get('status') == 'UNAVAILABLE'] == list(range(98, 104))
    assert len(rows(chain, 'ack')) == 2
    assert result['terminal_position'] == 'OPEN'
    assert result['modeled_fills'] == 1


def test_no_cross_is_acked_and_never_filled():
    chain, _, _ = exercise('flat')
    assert [row['signal'] for row in rows(chain, 'decision')] == ['NO_SIGNAL'] * 8
    assert len(rows(chain, 'ack')) == 8
    assert not rows(chain, 'event')


def test_open_position_is_not_forced_closed():
    chain, _, _ = exercise('open')
    assert [event['side'] for event in rows(chain, 'event')] == ['ENTER_LONG']
    assert rows(chain, 'manifest')[0]['terminal_position'] == 'OPEN'


def test_repeat_dedupe_and_conflict():
    repeated, _, _ = exercise('duplicate')
    clean, _, _ = exercise('positive')
    assert rows(repeated, 'manifest')[0]['duplicates'] == 1
    assert [row['execution_price'] for row in rows(repeated, 'event')] == [
        row['execution_price'] for row in rows(clean, 'event')]
    conflict, _, _ = exercise('conflict')
    assert rows(conflict, 'manifest')[0]['reason'] == 'CANDLE_CONFLICT'


@pytest.mark.parametrize('field', ['mode', 'source_sha256', 'fixture_sha256', 'clock_sha256',
                                   'config_sha256', 'runtime', 'commit'])
def test_reject_wrong_pins(field, tmp_path):
    frames = plumbing.generated('positive')
    spec = plumbing.plan('positive', frames, plumbing.CONFIG['limit'])
    root = tmp_path / 'fresh'
    with pytest.raises(ValueError, match='PLAN_PIN'):
        plumbing.run(spec | {field: 'wrong'}, frames, root)
    assert not root.exists()


def test_ack_idempotence_missing_conflict_and_wrong_run(tmp_path):
    chain = plumbing.Chain('fixture', plumbing.CONFIG['limit'], tmp_path)
    payload = {'signal': 'NO_SIGNAL'}
    decision = chain.write('decision', payload)
    envelope = {'run_id': 'fixture', 'decision_sha256': decision, 'payload_sha256': plumbing.seal(payload)}
    with pytest.raises(ValueError, match='ACK_BINDING'):
        plumbing.ack(chain, envelope | {'run_id': 'other'}, decision, payload)
    with pytest.raises(ValueError, match='ACK_DECISION_MISSING'):
        plumbing.ack(chain, envelope, '0' * 64, payload)
    with pytest.raises(ValueError, match='ACK_DECISION_BINDING'):
        plumbing.ack(chain, envelope, decision, {'signal': 'ENTER_LONG'})
    pin = plumbing.ack(chain, envelope, decision, payload)
    assert plumbing.ack(chain, envelope, decision, payload) == pin
    path = tmp_path / f'ack-{decision}.json'
    path.write_text(path.read_text().replace('fixture', 'other'))
    with pytest.raises(ValueError, match='ACK_CONFLICT'):
        plumbing.check_ack(chain, pin, decision, payload)
    path.unlink()
    with pytest.raises(ValueError, match='ACK_MISSING'):
        plumbing.check_ack(chain, pin, decision, payload)


def test_restart_partial_and_tampering(tmp_path):
    root = tmp_path / 'fresh'
    chain, spec, frames = exercise('positive', root)
    with pytest.raises(FileExistsError):
        plumbing.run(spec, frames, root)
    file = root / next(iter(chain.rows))
    file.write_bytes(b'{}')
    with pytest.raises(ValueError, match='ARTIFACT_REPLAY'):
        plumbing.verify(root, spec, frames)
    file.unlink()
    with pytest.raises(ValueError, match='ARTIFACT_INVENTORY'):
        plumbing.verify(root, spec, frames)


def test_resource_cap_reserves_stop_manifest(tmp_path):
    root = tmp_path / 'fresh'
    chain, spec, frames = exercise('positive', root, limit=8192)
    result, = rows(chain, 'manifest')
    assert result['reason'] == 'RESOURCE_CAP'
    assert sum(chain.bytes.values()) <= 8192
    assert plumbing.verify(root, spec, frames) == chain.previous


def test_isolated_process_import_inventory_and_socket_refusal(tmp_path):
    runner = Path(plumbing.__file__).resolve()
    source = ast.parse(runner.read_bytes())
    assert {alias.name for node in ast.walk(source) if isinstance(node, ast.Import) for alias in node.names} <= sys.stdlib_module_names
    assert {node.module for node in ast.walk(source) if isinstance(node, ast.ImportFrom)} <= sys.stdlib_module_names
    # Audit Python's module inventory after real calculations and all I/O.
    # The pinned nodes execute with restricted builtins and no import capability.
    code = """
import runpy, socket, sys
path, root = sys.argv[1:]
sys.argv = [path, 'positive', root]
try:
    runpy.run_path(path, run_name='__main__')
except SystemExit as exc:
    assert exc.code == 0
assert set(name.split('.')[0] for name in sys.modules) <= sys.stdlib_module_names | {'__main__'}
try:
    socket.socket()
except PermissionError as exc:
    assert str(exc) == 'OFFLINE_PROCESS_ONLY'
else:
    raise AssertionError('socket unexpectedly available')
"""
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(runner),
                             str(tmp_path / 'isolated')], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.strip()) == 64
