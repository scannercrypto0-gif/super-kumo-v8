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
        assert decision['planned_decision_ms'] > decision['fixture_commit_ms'] > decision['receipt_utc_ms']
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
    payload = {'signal': 'NO_SIGNAL', 'planned_decision_ms': 42}
    decision = chain.write('decision', payload)
    envelope = {'run_id': 'fixture', 'decision_sha256': decision, 'payload_sha256': plumbing.seal(payload), 'fixture_ack_ms': 43}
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
    with pytest.raises(ValueError, match='ARTIFACT_FORMAT'):
        plumbing.verify(root, spec, frames)
    file.unlink()
    with pytest.raises(ValueError, match='ARTIFACT_(INVENTORY|SEMANTICS)'):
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
path, root, implementation, runtime, fixture = sys.argv[1:]
sys.argv = [path, 'positive', root, '--implementation-sha256', implementation,
            '--runtime-sha256', runtime, '--fixture-sha256', fixture]
try:
    runpy.run_path(path, run_name='__main__')
except SystemExit as exc:
    assert exc.code == 0
import pathlib, sysconfig
stdlib = pathlib.Path(sysconfig.get_path('stdlib')).resolve()
extras = set(name.split('.')[0] for name in sys.modules) - sys.stdlib_module_names - {'__main__'}
assert all(name.startswith('_sysconfigdata_') and
           pathlib.Path(sys.modules[name].__file__).resolve().is_relative_to(stdlib)
           for name in extras), extras
try:
    socket.socket()
except PermissionError as exc:
    assert str(exc) == 'OFFLINE_PROCESS_ONLY'
else:
    raise AssertionError('socket unexpectedly available')
"""
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(runner),
                             str(tmp_path / 'isolated'), plumbing.implementation_pin(),
                             plumbing.runtime_pin(), plumbing.seal(plumbing.generated('positive'))],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.strip()) == 64


def test_lifecycle_refuses_invalid_transitions_without_mutation():
    chain = plumbing.Chain('fixture', plumbing.CONFIG['limit'])
    lifecycle = plumbing.Lifecycle(chain)
    with pytest.raises(ValueError, match='LIFECYCLE_TRANSITION'):
        lifecycle.advance('TRIGGERED', 'one')
    assert not chain.rows and lifecycle.state is None
    lifecycle.advance('WATCH', 'one')
    before = dict(chain.rows)
    for state, identity in [('WATCH', 'one'), ('ARMED', 'other'), ('CLOSED', 'one')]:
        with pytest.raises(ValueError, match='LIFECYCLE_TRANSITION'):
            lifecycle.advance(state, identity)
        assert chain.rows == before and lifecycle.state == 'WATCH' and lifecycle.identity == 'one'


@pytest.mark.parametrize('case', ['second_fill_position', 'second_fill_ack', 'same_time',
                                  'lifecycle_grade', 'exit_fee'])
def test_independent_reader_rejects_resealed_semantic_changes(tmp_path, case):
    root = tmp_path / 'fresh'
    chain, spec, frames = exercise('positive', root)
    previous, replacement = None, {}
    for name, raw in chain.rows.items():
        row = json.loads(raw)
        payload = row['payload']
        row['previous_sha256'] = previous
        if row['kind'] == 'event' and payload['side'] == 'EXIT_LONG':
            if case == 'second_fill_position':
                payload['position_id'] = 'f' * 64
            elif case == 'second_fill_ack':
                payload['ack_sha256'] = 'f' * 64
            elif case == 'same_time':
                payload['observation_utc_ms'] = 0
            elif case == 'exit_fee':
                payload['fee'] = 0
        if row['kind'] == 'manifest' and case == 'lifecycle_grade':
            payload['grades']['lifecycle'] = 'INCOMPLETE'
        replacement[name] = plumbing.canonical(row)
        previous = plumbing.digest(replacement[name])
    for name, raw in replacement.items():
        (root / name).write_bytes(raw)
    assert len(rows(chain, 'event')) == 2
    assert plumbing.read_ledger(root, spec['limit'])[-1][1]['kind'] == 'manifest'
    with pytest.raises(ValueError, match='ARTIFACT_SEMANTICS'):
        plumbing.verify(root, spec, frames)


@pytest.mark.parametrize(('scenario', 'grade'), [('flat', 'INCOMPLETE'), ('open', 'INCOMPLETE'),
                                                 ('positive', 'SYNTHETIC_TESTED')])
def test_verified_lifecycle_grade_and_no_writer_access(tmp_path, monkeypatch, scenario, grade):
    root = tmp_path / 'fresh'
    chain, spec, frames = exercise(scenario, root)

    def writer_forbidden(*args, **kwargs):
        pytest.fail('read-only verifier called writer')

    monkeypatch.setattr(plumbing, 'run', writer_forbidden)
    monkeypatch.setattr(plumbing.Chain, 'write', writer_forbidden)
    before = {file.name: file.read_bytes() for file in root.iterdir()}
    assert plumbing.verify(root, spec, frames) == chain.previous
    assert rows(chain, 'manifest')[0]['grades']['lifecycle'] == grade
    assert {file.name: file.read_bytes() for file in root.iterdir()} == before


def test_external_implementation_and_runtime_pins_refuse_mismatch():
    implementation, runtime = plumbing.implementation_pin(), plumbing.runtime_pin()
    plumbing.verify_handoff(implementation, runtime)
    with pytest.raises(ValueError, match='IMPLEMENTATION_PIN'):
        plumbing.verify_handoff('0' * 64, runtime)
    with pytest.raises(ValueError, match='RUNTIME_PIN'):
        plumbing.verify_handoff(implementation, '0' * 64)


def test_partial_terminal_and_unsafe_root_refused(tmp_path):
    root = tmp_path / 'fresh'
    chain, spec, frames = exercise('positive', root)
    manifest = root / next(reversed(chain.rows))
    manifest.write_bytes(manifest.read_bytes()[:60])
    with pytest.raises(ValueError):
        plumbing.verify(root, spec, frames)
    alias = tmp_path / 'alias'
    try:
        alias.symlink_to(root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('fixture symlinks unavailable')
    with pytest.raises(ValueError, match='PRIVATE_RUN_PATH'):
        plumbing.verify(alias, spec, frames)
    with pytest.raises(ValueError, match='PRIVATE_RUN_PATH'):
        plumbing.run(spec, frames, alias / 'nested')


@pytest.mark.parametrize('error', [PermissionError('denied'), OSError('quota'), KeyboardInterrupt()])
def test_io_failure_preserves_prior_evidence_and_publishes_stop(tmp_path, monkeypatch, error):
    root = tmp_path / 'fresh'
    original = plumbing.Chain.write

    def interrupted(chain, kind, payload, **kwargs):
        if kind == 'candle':
            raise error
        return original(chain, kind, payload, **kwargs)

    monkeypatch.setattr(plumbing.Chain, 'write', interrupted)
    chain, spec, frames = exercise('positive', root)
    assert rows(chain, 'manifest')[0]['status'] == 'STOP'
    assert rows(chain, 'manifest')[0]['terminal_position'] == 'UNKNOWN'
    assert (root / '0000-plan.json').read_bytes() == chain.rows['0000-plan.json']
    with pytest.raises(ValueError, match='ARTIFACT_SEMANTICS'):
        plumbing.verify(root, spec, frames)


def test_publication_failure_is_create_only_and_retains_diagnostic(tmp_path, monkeypatch):
    root = tmp_path / 'fresh'
    link = plumbing.os.link

    def fail_manifest(source, target):
        if target.name.endswith('-manifest.json'):
            raise PermissionError('fixture terminal publication failed')
        return link(source, target)

    monkeypatch.setattr(plumbing.os, 'link', fail_manifest)
    with pytest.raises(ValueError, match='PUBLICATION_FAILED_STOP_DIAGNOSTIC_SAVED'):
        exercise('positive', root)
    assert (root / 'publication-stop.json').exists()
    assert list(root.glob('*-manifest.pending'))
    assert not list(root.glob('*-manifest.json'))
    assert (root / '0000-plan.json').exists()


def test_unavailable_storage_does_not_claim_saved_manifest(tmp_path, monkeypatch):
    def refuse(*args):
        raise PermissionError('fixture storage unavailable')

    monkeypatch.setattr(plumbing.os, 'link', refuse)
    root = tmp_path / 'fresh'
    with pytest.raises(PermissionError, match='storage unavailable'):
        exercise('positive', root)
    assert not list(root.glob('*.json'))[-1].name.endswith('-manifest.json')
    assert not (root / 'publication-stop.json').exists()


def test_changed_helper_bytes_refused(tmp_path, monkeypatch):
    helper_dir = tmp_path / 'research_wp_r0'
    helper_dir.mkdir()
    for name in plumbing.HELPERS:
        source = plumbing.ROOT / 'research_wp_r0' / name
        (helper_dir / name).write_bytes(source.read_bytes())
    helper = helper_dir / 'indicator_library_v2.py'
    helper.write_bytes(helper.read_bytes() + b'\n')
    monkeypatch.setattr(plumbing, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='EMA_SOURCE_PIN'):
        plumbing.load_ema()


def test_cli_read_only_handoff_requires_external_fixture_pin(tmp_path):
    root = tmp_path / 'fresh'
    chain, _, frames = exercise('positive', root)
    runner = Path(plumbing.__file__).resolve()
    command = [sys.executable, '-I', '-B', str(runner), 'positive', str(root),
               '--verify-only', '--implementation-sha256', plumbing.implementation_pin(),
               '--runtime-sha256', plumbing.runtime_pin(), '--fixture-sha256']
    refused = subprocess.run([*command, '0' * 64], capture_output=True, text=True)
    assert refused.returncode == 2 and 'FIXTURE_PIN' in refused.stderr
    result = subprocess.run([*command, plumbing.seal(frames)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == chain.previous
