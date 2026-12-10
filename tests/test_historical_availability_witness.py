from copy import deepcopy
import json
import os

import pytest

from aql.research.historical_availability_witness import (
    FixtureFactory, WitnessStore, _dirfd_supported, canonical, digest, verify_fixture,
)


@pytest.fixture
def evidence(tmp_path):
    if os.name != 'nt' and not _dirfd_supported():
        pytest.skip('secure directory handles required')
    root = tmp_path / 'witness'
    root.mkdir()
    history = tmp_path / 'untouched-history'
    return WitnessStore(root, excluded_roots=[history], initialize=True), history


def build(store, *, cutoff=101, clock_changes=None, witness_changes=None, anchor_changes=None, boundary='RECEIPT'):
    def retain(value):
        return store.capture(canonical(value))

    source_pin = store.capture(b'original fixture bytes')
    constituent = store.capture(b'fixture constituent')
    observation = dict(schema='aql.witness.observation.v1', observation_id='candle',
                       source_id='fixture-feed', source_version='1', event_time=80, final=True,
                       original_sha256=source_pin, ordered_constituents=[constituent])
    scope = dict(source_id='fixture-feed', source_version='1', market='SPOT', symbol='BTCUSDT',
                 interval='15m', observation_id='candle', observation_sha256=retain(observation),
                 boundary=boundary)
    recorder = dict(recorder_id='recorder', deployment_id='run',
                    recorder_code_sha256=digest(b'code'), recorder_config_sha256=digest(b'config'))
    timing = dict(schema='aql.witness.clock.v1', session='clock-a', time_source='fixture-time',
                  synchronized=True, calibrated_utc_ms=80, calibrated_monotonic_ms=0,
                  offset_ms=0, drift_ppm=0, uncertainty_ms=0, precision_ms=1)
    timing.update(clock_changes or {})
    clock = dict(timing, calibration_sha256=retain(timing))
    boundary_record = dict(schema='aql.witness.boundary.v1', scope=scope, available_at=100,
                           recorder=recorder, clock_session='clock-a')
    witness = dict(schema='aql.witness.record.v1', evidence_class='SYNTHETIC_FIXTURE',
                   source_kind='CONTEMPORANEOUS_CAPTURE', scope=scope, recorder=recorder,
                   event_time=80, available_at=100, receipt_ms=100, persist_ms=None,
                   availability_monotonic_ms=20, clock_session='clock-a', clock_sha256=retain(clock),
                   boundary_evidence_sha256=retain(boundary_record), original_sha256=source_pin,
                   constituents=[constituent], correction_of=None)
    witness.update(witness_changes or {})
    anchor = dict(schema='aql.witness.fixture-checkpoint.v1', custodian='independent-fixture-custodian',
                  trust_root='fixture-trust', trust_root_version='1', witness_sha256=retain(witness),
                  committed_ms=101)
    anchor.update(anchor_changes or {})
    return dict(schema='aql.witness.synthetic-plan.v1', decision_input_id='decision',
                start_ms=0, end_ms=90, cutoff_ms=cutoff, scope=scope, recorder=recorder,
                clock_policy=dict(time_source='fixture-time', max_age_ms=30, max_offset_ms=5,
                                  max_drift_ppm=100, max_uncertainty_ms=5),
                witness_sha256=witness_pin(store, witness), anchor_sha256=retain(anchor),
                anchor_committed_ms=101, custodian='independent-fixture-custodian',
                trust_root='fixture-trust', trust_root_version='1')


def witness_pin(store, witness):
    return store.capture(canonical(witness))


def verify(store, plan):
    return verify_fixture(store, plan, plan_pin=digest(canonical(plan)))


def provision_factory(root, plan, receipt, **overrides):
    root.mkdir()
    pins = dict(schema='aql.witness.factory-fixture-pins.v1',
                plan_sha256=digest(canonical(plan)), receipt_sha256=digest(canonical(receipt)),
                trust_root=plan['trust_root'], trust_root_version=plan['trust_root_version'])
    raw = canonical(pins | overrides)
    (root / 'fixture-pins.json').write_bytes(raw)
    return FixtureFactory(root, commitment_sha256=digest(raw))


def test_exact_cutoff_and_independent_factory_replay(evidence, tmp_path):
    store, history = evidence
    plan = build(store)
    receipt = verify(store, plan)
    assert receipt == verify(store, plan)
    assert receipt['status'] == 'FIXTURE_VERIFIED'
    assert receipt['conservative_available_at'] == receipt['cutoff_ms'] == 101
    assert receipt['historical_admission'] == 'UNAVAILABLE'
    assert receipt['historical_pit'] == 'NOT_ATTESTED'
    factory = provision_factory(tmp_path / 'custodian', plan, receipt)
    replay = factory.verify_factory_fixture(store, plan, expected_receipt=receipt)
    assert replay['evaluation'] == 'REFUSED' and not history.exists()
    wrong = dict(receipt, historical_admission='ADMITTED')
    with pytest.raises(ValueError, match='WITNESS_FACTORY_RECEIPT_PIN'):
        factory.verify_factory_fixture(store, plan, expected_receipt=wrong)


@pytest.mark.parametrize(('options', 'reason'), [
    ({'cutoff': 100}, 'LATE_OR_UNCERTAIN_AT_CUTOFF'),
    ({'clock_changes': {'uncertainty_ms': 1}}, 'LATE_OR_UNCERTAIN_AT_CUTOFF'),
    ({'clock_changes': {'session': 'other'}}, 'CLOCK_UNVERIFIED'),
    ({'clock_changes': {'synchronized': False}}, 'CLOCK_UNVERIFIED'),
    ({'clock_changes': {'calibrated_utc_ms': 0}}, 'CLOCK_UNVERIFIED'),
    ({'witness_changes': {'availability_monotonic_ms': 90}}, 'CLOCK_UNVERIFIED'),
    ({'boundary': 'COMMITTED_VISIBILITY'}, 'BOUNDARY_UNPROVEN'),
])
def test_missing_late_or_unproven_availability(evidence, options, reason):
    store, _ = evidence
    result = verify(store, build(store, **options))
    assert result['status'] == 'UNAVAILABLE' and result['reason'] == reason


@pytest.mark.parametrize('change', ['missing-anchor', 'deleted-constituent', 'tampered-original',
                                     'substituted-witness', 'wrong-source', 'backdated-anchor',
                                     'self-issued-anchor', 'tampered-clock'])
def test_independent_binding_refusals(evidence, change):
    store, _ = evidence
    options = {}
    if change == 'backdated-anchor':
        options['anchor_changes'] = {'committed_ms': 99}
    elif change == 'self-issued-anchor':
        options['anchor_changes'] = {'custodian': 'recorder'}
    plan = build(store, **options)
    retained = store.document(plan['witness_sha256'])
    if change == 'missing-anchor':
        plan['anchor_sha256'] = None
        assert verify(store, plan)['reason'] == 'MISSING_INDEPENDENT_WITNESS_OR_ANCHOR'
        return
    if change == 'deleted-constituent':
        (store.root / (retained['constituents'][0] + '.obj')).unlink()
        assert verify(store, plan)['reason'] == 'MISSING_EVIDENCE_OBJECT'
        return
    if change == 'substituted-witness':
        plan['witness_sha256'] = witness_pin(store, retained | {'available_at': 101})
    if change == 'tampered-original':
        (store.root / (retained['original_sha256'] + '.obj')).write_bytes(b'changed')
    if change == 'tampered-clock':
        (store.root / (retained['clock_sha256'] + '.obj')).write_bytes(b'{}')
    if change == 'wrong-source':
        plan['scope']['source_version'] = '2'
    reason = {'tampered-original': 'OBJECT_TAMPERED', 'tampered-clock': 'OBJECT_TAMPERED',
              'wrong-source': 'RECORD_SCOPE'}.get(change, 'ANCHOR_TRUST')
    with pytest.raises(ValueError, match=reason):
        verify(store, plan)


def test_create_only_inventory_and_backup(evidence, tmp_path):
    store, history = evidence
    raw = b'message with original spacing \n'
    pin = store.capture(raw)
    assert store.capture(raw) == pin and store.read(pin) == raw
    expected = [pin]
    inventory_pin = digest(canonical(expected))
    duplicate = tmp_path / 'backup'
    duplicate.mkdir()
    backup = WitnessStore(duplicate, excluded_roots=[history], initialize=True)
    store.backup(backup, expected, inventory_pin)
    assert backup.read(pin) == raw
    store.capture(b'unapproved extra')
    with pytest.raises(ValueError, match='INVENTORY_SCOPE'):
        store.verify_inventory(expected, inventory_pin)
    (backup.root / (pin + '.obj')).write_bytes(b'changed')
    with pytest.raises(ValueError, match='OBJECT_TAMPERED'):
        backup.verify_inventory(expected, inventory_pin)


def test_file_capture_without_a_witness_never_admits(evidence):
    store, history = evidence
    store.capture(b'one observation')
    plan = build(store)
    plan['witness_sha256'] = None
    assert verify(store, plan)['historical_admission'] == 'UNAVAILABLE'
    with pytest.raises(ValueError, match='STORE_OVERLAP'):
        WitnessStore(history, excluded_roots=[history], initialize=True)
    wrong = deepcopy(plan)
    wrong['cutoff_ms'] = 1795392000000
    with pytest.raises(ValueError, match='PLAN_SCOPE'):
        verify(store, wrong)
    assert not history.exists()


def test_search_prioritizes_original_then_pinned_log(evidence):
    from aql.research.historical_availability_witness import verify_candidate_inventory

    store, _ = evidence
    original = build(store)
    missing = original | {'anchor_sha256': None}
    log = build(store, witness_changes={'source_kind': 'PRIOR_RECEIPT_OR_PERSIST_LOG'})
    external = build(store, witness_changes={'source_kind': 'EXTERNAL_HISTORICAL_SOURCE'})

    def candidate(kind, plan):
        return dict(source_kind=kind, plan=plan, plan_pin=digest(canonical(plan)))

    inventory = [candidate('EXTERNAL_HISTORICAL_SOURCE', external),
                 candidate('PRIOR_RECEIPT_OR_PERSIST_LOG', log),
                 candidate('CONTEMPORANEOUS_CAPTURE', missing)]
    result = verify_candidate_inventory(store, inventory, inventory_pin=digest(canonical(inventory)))
    assert [item['source_kind'] for item in result['candidates_checked']] == [
        'CONTEMPORANEOUS_CAPTURE', 'PRIOR_RECEIPT_OR_PERSIST_LOG',
    ]
    assert result['candidates_checked'][-1]['result']['status'] == 'FIXTURE_VERIFIED'
    assert result['historical_admission'] == 'UNAVAILABLE'


def test_factory_refuses_rehashed_plan_and_matching_receipt(evidence, tmp_path):
    store, _ = evidence
    plan = build(store)
    factory = provision_factory(tmp_path / 'custodian', plan, verify(store, plan))
    substituted = dict(plan, cutoff_ms=102)
    substituted_pin = digest(canonical(substituted))
    receipt = verify_fixture(store, substituted, plan_pin=substituted_pin)
    assert receipt['status'] == 'FIXTURE_VERIFIED'
    with pytest.raises(ValueError, match='WITNESS_FACTORY_PLAN_PIN'):
        factory.verify_factory_fixture(store, substituted, expected_receipt=receipt)


def test_factory_refuses_rehashed_receipt_and_custodian_file_rewrite(evidence, tmp_path):
    store, _ = evidence
    plan = build(store)
    receipt = verify(store, plan)
    root = tmp_path / 'custodian'
    factory = provision_factory(root, plan, receipt)
    forged = dict(receipt, reason='SUBSTITUTED')
    new_pin = digest(canonical(forged))
    with pytest.raises(ValueError, match='WITNESS_FACTORY_RECEIPT_PIN'):
        factory.verify_factory_fixture(store, plan, expected_receipt=forged)
    path = root / 'fixture-pins.json'
    pins = json.loads(path.read_bytes())
    path.write_bytes(canonical(dict(pins, receipt_sha256=new_pin)))
    with pytest.raises(ValueError, match='WITNESS_FACTORY_COMMITMENT_PIN'):
        factory.verify_factory_fixture(store, plan, expected_receipt=forged)


def test_factory_refuses_wrong_independent_trust_root(evidence, tmp_path):
    store, _ = evidence
    plan = build(store)
    receipt = verify(store, plan)
    factory = provision_factory(tmp_path / 'custodian', plan, receipt, trust_root='different-root')
    with pytest.raises(ValueError, match='WITNESS_FACTORY_TRUST_ROOT'):
        factory.verify_factory_fixture(store, plan, expected_receipt=receipt)


@pytest.mark.parametrize('through_parent', [False, True])
def test_exclusion_symlink_cannot_alias_witness_store(tmp_path, through_parent):
    root = tmp_path / 'witness'
    root.mkdir()
    alias = tmp_path / 'alias'
    try:
        alias.symlink_to(tmp_path if through_parent else root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks unavailable')
    exclusion = alias / root.name if through_parent else alias
    with pytest.raises(ValueError, match='WITNESS_STORE_PATH'):
        WitnessStore(root, excluded_roots=[exclusion], initialize=True)
    assert not list(root.iterdir())


def test_factory_refuses_evidence_store_as_trust_store(evidence):
    store, _ = evidence
    plan = build(store)
    factory = FixtureFactory(store.root, commitment_sha256=digest(b'fixture'))
    with pytest.raises(ValueError, match='WITNESS_FACTORY_STORE_OVERLAP'):
        factory.verify_factory_fixture(store, plan, expected_receipt=verify(store, plan))


@pytest.mark.parametrize('component', ['root', 'ancestor'])
def test_directory_swap_between_check_and_capture_refuses(tmp_path, monkeypatch, component):
    if not _dirfd_supported():
        pytest.skip('secure directory handles required')
    parent = tmp_path / 'parent'
    parent.mkdir()
    root = parent / 'witness'
    root.mkdir()
    store = WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)
    prior = store.capture(b'prior evidence')
    original_open = os.open
    moved = tmp_path / 'moved'
    victim = root if component == 'root' else parent
    relocated_root = moved if component == 'root' else moved / 'witness'
    new_payload = b'unapproved write after directory change'
    new_name = digest(new_payload) + '.obj'

    def swap_before_open(path, flags, *args, **kwargs):
        if path == new_name:
            victim.rename(moved)
            root.mkdir(parents=True)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', swap_before_open)
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        store.capture(new_payload)
    assert not list(root.iterdir())
    assert (relocated_root / (prior + '.obj')).read_bytes() == b'prior evidence'
    assert (relocated_root / new_name).read_bytes() == b''


def test_backup_target_symlink_swap_preserves_prior_evidence(evidence, tmp_path, monkeypatch):
    source, history = evidence
    payload = b'backup input'
    pin = source.capture(payload)
    destination = tmp_path / 'backup'
    destination.mkdir()
    target = WitnessStore(destination, excluded_roots=[history], initialize=True)
    alternate = tmp_path / 'unapproved'
    alternate.mkdir()
    moved = tmp_path / 'original-backup'
    original_open = os.open

    def swap_before_open(path, flags, *args, **kwargs):
        if path == pin + '.obj' and flags & os.O_CREAT:
            destination.rename(moved)
            destination.symlink_to(alternate, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', swap_before_open)
    with pytest.raises(ValueError, match='WITNESS_DIRECTORY_CHANGED'):
        source.backup(target, [pin], digest(canonical([pin])))
    assert not list(alternate.iterdir())
    assert source.read(pin) == payload
    assert (moved / 'witness-store').is_file()


def test_unsupported_directory_binding_fails_before_initialization(tmp_path, monkeypatch):
    from aql.research import historical_availability_witness as witness

    root = tmp_path / 'witness'
    root.mkdir()
    from types import SimpleNamespace

    monkeypatch.setattr(witness, 'sys', SimpleNamespace(platform='fixture-unsupported'))
    monkeypatch.setattr(witness, '_dirfd_supported', lambda: False)
    with pytest.raises(ValueError, match='WITNESS_SAFE_DIRECTORY_UNSUPPORTED'):
        WitnessStore(root, excluded_roots=[tmp_path / 'history'], initialize=True)
    assert not list(root.iterdir())
