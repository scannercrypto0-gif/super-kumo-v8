"""Offline witness custody and fixture verification, without historical admission."""

from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import stat
import sys
import weakref

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need

HEX = re.compile(r'[0-9a-f]{64}')
MAX_OBJECT = 4 * 1024 * 1024
MARKER = b'aql.availability-witness-store.v1\n'
SAFETY = dict(holdout_start_ms=HOLDOUT_START_MS, orders=0, trading_authority='NONE')


def digest(raw):
    return sha256(raw).hexdigest()


def _pin(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def _shape(value, keys, reason):
    need(type(value) is dict and set(value) == set(keys.split()), reason)


def _time(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _dirfd_supported():
    return (hasattr(os, 'O_DIRECTORY') and hasattr(os, 'O_NOFOLLOW')
            and os.open in os.supports_dir_fd and os.listdir in os.supports_fd)


@contextmanager
def _directory_chain(root):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root.anchor, flags)
    try:
        identities = [os.fstat(fd)]
        for component in root.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            identities.append(os.fstat(fd))
        yield fd, identities
    finally:
        os.close(fd)


class _PinnedDirectory:
    def __init__(self, root):
        need(_dirfd_supported(), 'WITNESS_SAFE_DIRECTORY_UNSUPPORTED')
        self.root = root
        checked = [path.lstat() for path in (*reversed(root.parents), root)]
        with _directory_chain(root) as (fd, identities):
            need(all(os.path.samestat(prior, current)
                     for prior, current in zip(checked, identities, strict=True)),
                 'WITNESS_DIRECTORY_CHANGED')
            self.fd = os.dup(fd)
            self.identities = identities
        weakref.finalize(self, os.close, self.fd)

    def verify(self):
        try:
            with _directory_chain(self.root) as (_, identities):
                unchanged = all(os.path.samestat(prior, current)
                                for prior, current in zip(self.identities, identities, strict=True))
        except OSError as error:
            raise ValueError('WITNESS_DIRECTORY_CHANGED') from error
        need(unchanged, 'WITNESS_DIRECTORY_CHANGED')

    def read(self, name):
        self.verify()
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                 and 0 < info.st_size <= MAX_OBJECT, 'WITNESS_OBJECT_SCOPE')
            raw = handle.read(MAX_OBJECT + 1)
        self.verify()
        need(len(raw) == info.st_size, 'WITNESS_OBJECT_SCOPE')
        return raw

    def create(self, name, raw):
        self.verify()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=self.fd)
        with os.fdopen(fd, 'wb') as handle:
            self.verify()
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        self.verify()
        need(self.read(name) == raw, 'WITNESS_READBACK')

    def files(self):
        self.verify()
        names = set(os.listdir(self.fd))
        self.verify()
        return names


def _pin_directory(root):
    if sys.platform == 'win32':
        from aql.research.witness_windows_directory import WindowsPinnedDirectory

        logging.getLogger(__name__).debug('Witness directory backend=windows-handle platform=%s', sys.platform)
        return WindowsPinnedDirectory(root, MAX_OBJECT)
    need(_dirfd_supported(), f'WITNESS_SAFE_DIRECTORY_UNSUPPORTED platform={sys.platform}')
    logging.getLogger(__name__).debug('Witness directory backend=posix-dirfd platform=%s', sys.platform)
    return _PinnedDirectory(root)


def _resolved_directory(root, *, missing_ok=False):
    root = Path(root)
    need(root.is_absolute() and '..' not in root.parts, 'WITNESS_STORE_PATH')
    for path in (*reversed(root.parents), root):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if missing_ok:
                continue
            raise
        need(stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'WITNESS_STORE_PATH')
    need(root.resolve(strict=not missing_ok) == root, 'WITNESS_STORE_PATH')
    return root


def _disjoint(left, right):
    return not left.is_relative_to(right) and not right.is_relative_to(left)


class WitnessStore:
    """Create-only content-addressed evidence under an isolated root."""

    def __init__(self, root, *, excluded_roots, initialize=False):
        root = _resolved_directory(root, missing_ok=True)
        exclusions = [_resolved_directory(value, missing_ok=True) for value in excluded_roots]
        need(bool(exclusions) and all(_disjoint(root, path) for path in exclusions),
             'WITNESS_STORE_OVERLAP')
        self.root = _resolved_directory(root)
        self._directory = _pin_directory(self.root)
        if initialize:
            need(not self._directory.files(), 'WITNESS_STORE_NOT_EMPTY')
            self._directory.create('witness-store', MARKER)
        need(self._directory.read('witness-store') == MARKER, 'WITNESS_STORE_IDENTITY')

    def capture(self, raw):
        """Keep supplied bytes verbatim without asserting when they became available."""
        need(type(raw) is bytes and 0 < len(raw) <= MAX_OBJECT, 'WITNESS_OBJECT_SIZE')
        pin = digest(raw)
        name = pin + '.obj'
        try:
            self._directory.create(name, raw)
        except FileExistsError:
            need(self._directory.read(name) == raw, 'WITNESS_OBJECT_CONFLICT')
        return pin

    def read(self, pin):
        need(_pin(pin), 'WITNESS_OBJECT_PIN')
        raw = self._directory.read(pin + '.obj')
        need(digest(raw) == pin, 'WITNESS_OBJECT_TAMPERED')
        return raw

    def document(self, pin):
        raw = self.read(pin)
        value = json.loads(raw)
        need(type(value) is dict and canonical(value) == raw, 'WITNESS_DOCUMENT_CANONICAL')
        return value

    def verify_inventory(self, expected, inventory_pin):
        need(type(expected) is list and len(expected) <= 4096
             and all(_pin(pin) for pin in expected) and expected == sorted(set(expected))
             and digest(canonical(expected)) == inventory_pin, 'WITNESS_INVENTORY_PIN')
        actual = self._directory.files()
        need(actual == {'witness-store'} | {pin + '.obj' for pin in expected}, 'WITNESS_INVENTORY_SCOPE')
        need(self._directory.read('witness-store') == MARKER, 'WITNESS_STORE_IDENTITY')
        for pin in expected:
            self.read(pin)

    def backup(self, target, expected, inventory_pin):
        need(not target.root.is_relative_to(self.root) and not self.root.is_relative_to(target.root),
             'WITNESS_BACKUP_OVERLAP')
        with ExitStack() as protection:
            if sys.platform == 'win32':
                protection.enter_context(self._directory.protected())
                protection.enter_context(target._directory.protected())
            self._directory.verify()
            target._directory.verify()
            self.verify_inventory(expected, inventory_pin)
            for pin in expected:
                need(target.capture(self.read(pin)) == pin, 'WITNESS_BACKUP_PIN')
            target.verify_inventory(expected, inventory_pin)
            self._directory.verify()
            target._directory.verify()


SCOPE_FIELDS = 'source_id source_version market symbol interval observation_id observation_sha256 boundary'
RECORDER_FIELDS = 'recorder_id deployment_id recorder_code_sha256 recorder_config_sha256'
CLOCK_FIELDS = ('schema session time_source synchronized calibrated_utc_ms calibrated_monotonic_ms '
                'offset_ms drift_ppm uncertainty_ms precision_ms calibration_sha256')
SOURCE_ORDER = ('CONTEMPORANEOUS_CAPTURE', 'PRIOR_RECEIPT_OR_PERSIST_LOG', 'EXTERNAL_HISTORICAL_SOURCE')


def _verdict(plan, status, reason, **evidence):
    return dict(schema='aql.witness.fixture-verification.v1', **SAFETY,
                classification='SYNTHETIC_FIXTURE_ONLY', status=status, reason=reason,
                historical_admission='UNAVAILABLE', historical_pit='NOT_ATTESTED',
                decision_input_id=plan['decision_input_id'], cutoff_ms=plan['cutoff_ms'], **evidence)


def _clock_bound(clock, witness, policy):
    _shape(clock, CLOCK_FIELDS, 'WITNESS_CLOCK_SHAPE')
    _shape(policy, 'time_source max_age_ms max_offset_ms max_drift_ppm max_uncertainty_ms',
           'WITNESS_CLOCK_POLICY')
    numbers = ('calibrated_utc_ms', 'calibrated_monotonic_ms', 'drift_ppm', 'uncertainty_ms', 'precision_ms')
    need(all(_time(clock[key]) for key in numbers) and type(clock['offset_ms']) is int
         and clock['precision_ms'] > 0, 'WITNESS_CLOCK_FIELDS')
    need(all(_time(value) for key, value in policy.items() if key != 'time_source'), 'WITNESS_CLOCK_POLICY')
    measured = clock['calibrated_utc_ms']
    available = witness['available_at']
    age = available - measured
    elapsed = witness['availability_monotonic_ms'] - clock['calibrated_monotonic_ms']
    if (clock['schema'] != 'aql.witness.clock.v1' or clock['session'] != witness['clock_session']
            or clock['time_source'] != policy['time_source'] or clock['synchronized'] is not True
            or not 0 <= age <= policy['max_age_ms'] or elapsed < 0
            or abs(clock['offset_ms']) > policy['max_offset_ms']
            or clock['drift_ppm'] > policy['max_drift_ppm']
            or clock['uncertainty_ms'] > policy['max_uncertainty_ms']):
        return None
    drift = (max(age, elapsed) * clock['drift_ppm'] + 999999) // 1000000
    if abs(elapsed - age) > drift + clock['precision_ms']:
        return None
    return available + abs(clock['offset_ms']) + drift + clock['uncertainty_ms'] + clock['precision_ms']


def verify_fixture(store, plan, *, plan_pin):
    """Check an independently pinned synthetic plan and its original evidence.

    The checkpoint pin and time are independently retained plan inputs. The
    fixture verifier makes no claim of real-world checkpoint authentication.
    """
    need(_pin(plan_pin) and digest(canonical(plan)) == plan_pin, 'WITNESS_PLAN_PIN')
    _shape(plan, 'schema decision_input_id cutoff_ms start_ms end_ms scope recorder clock_policy '
           'witness_sha256 anchor_sha256 anchor_committed_ms custodian trust_root trust_root_version',
           'WITNESS_PLAN_SHAPE')
    need(plan['schema'] == 'aql.witness.synthetic-plan.v1'
         and all(type(plan[key]) is str and plan[key] for key in (
             'decision_input_id', 'custodian', 'trust_root', 'trust_root_version'))
         and all(_time(plan[k]) for k in ('start_ms', 'end_ms', 'cutoff_ms'))
         and plan['start_ms'] < plan['end_ms'] <= plan['cutoff_ms'] < HOLDOUT_START_MS,
         'WITNESS_PLAN_SCOPE')
    _shape(plan['scope'], SCOPE_FIELDS, 'WITNESS_SCOPE')
    _shape(plan['recorder'], RECORDER_FIELDS, 'WITNESS_RECORDER')
    for name in ('witness_sha256', 'anchor_sha256'):
        if plan[name] is None:
            return _verdict(plan, 'UNAVAILABLE', 'MISSING_INDEPENDENT_WITNESS_OR_ANCHOR')
        need(_pin(plan[name]), 'WITNESS_PLAN_PIN')
    try:
        return _verify_evidence(store, plan)
    except FileNotFoundError:
        return _verdict(plan, 'UNAVAILABLE', 'MISSING_EVIDENCE_OBJECT')


def _verify_evidence(store, plan):
    witness = store.document(plan['witness_sha256'])
    _shape(witness, 'schema evidence_class source_kind scope recorder event_time available_at receipt_ms '
           'persist_ms availability_monotonic_ms clock_session clock_sha256 boundary_evidence_sha256 '
           'original_sha256 constituents correction_of', 'WITNESS_RECORD_SHAPE')
    need(witness['schema'] == 'aql.witness.record.v1' and witness['evidence_class'] == 'SYNTHETIC_FIXTURE'
         and witness['scope'] == plan['scope'] and witness['recorder'] == plan['recorder']
         and witness['source_kind'] in SOURCE_ORDER, 'WITNESS_RECORD_SCOPE')
    scope = plan['scope']
    need(scope['market'] == 'SPOT' and scope['symbol'] == 'BTCUSDT' and scope['interval'] == '15m'
         and all(type(value) is str and value for value in scope.values())
         and all(_pin(plan['recorder'][key]) for key in ('recorder_code_sha256', 'recorder_config_sha256'))
         and type(witness['clock_session']) is str and bool(witness['clock_session']),
         'WITNESS_RECORD_IDENTITY')

    event, available = witness['event_time'], witness['available_at']
    receipt, persist = witness['receipt_ms'], witness['persist_ms']
    need(all(_time(value) for value in (event, available, witness['availability_monotonic_ms']))
         and plan['start_ms'] <= event < plan['end_ms'] and event <= available
         and all(value is None or (_time(value) and event <= value) for value in (receipt, persist))
         and (receipt is None or persist is None or receipt <= persist), 'WITNESS_TIME_ORDER')
    originals = witness['constituents']
    need(type(originals) is list and len(originals) <= 64 and all(_pin(pin) for pin in originals),
         'WITNESS_CONSTITUENTS')
    original = store.read(witness['original_sha256'])
    projection = store.document(scope['observation_sha256'])
    need(projection == dict(schema='aql.witness.observation.v1', observation_id=scope['observation_id'],
                            source_id=scope['source_id'], source_version=scope['source_version'],
                            event_time=event, final=True, original_sha256=digest(original),
                            ordered_constituents=originals), 'WITNESS_OBSERVATION_BINDING')
    for pin in originals:
        store.read(pin)
    if witness['correction_of'] is not None:
        need(witness['correction_of'] != plan['witness_sha256'], 'WITNESS_CORRECTION_SCOPE')
        prior = store.document(witness['correction_of'])
        need(prior.get('scope') == scope and _time(prior.get('available_at'))
             and prior['available_at'] <= available, 'WITNESS_CORRECTION_SCOPE')

    anchor = store.document(plan['anchor_sha256'])
    _shape(anchor, 'schema custodian trust_root trust_root_version witness_sha256 committed_ms',
           'WITNESS_ANCHOR_SHAPE')
    committed = anchor['committed_ms']
    need(anchor['schema'] == 'aql.witness.fixture-checkpoint.v1'
         and all(anchor[key] == plan[key] for key in ('custodian', 'trust_root', 'trust_root_version', 'witness_sha256'))
         and anchor['custodian'] not in (witness['recorder']['recorder_id'], witness['recorder']['deployment_id'])
         and _time(committed) and committed == plan['anchor_committed_ms'] and available <= committed,
         'WITNESS_ANCHOR_TRUST')
    clock = store.document(witness['clock_sha256'])
    bound = _clock_bound(clock, witness, plan['clock_policy'])
    if bound is None:
        return _verdict(plan, 'UNAVAILABLE', 'CLOCK_UNVERIFIED')
    calibration = store.document(clock['calibration_sha256'])
    evidence = {key: value for key, value in clock.items() if key != 'calibration_sha256'}
    need(calibration == evidence, 'WITNESS_CALIBRATION_BINDING')
    required = {'RECEIPT': receipt, 'COMMITTED_VISIBILITY': persist}
    if scope['boundary'] not in required or required[scope['boundary']] != available:
        return _verdict(plan, 'UNAVAILABLE', 'BOUNDARY_UNPROVEN')
    boundary = store.document(witness['boundary_evidence_sha256'])
    need(boundary == dict(schema='aql.witness.boundary.v1', scope=scope, available_at=available,
                          recorder=witness['recorder'], clock_session=witness['clock_session']),
         'WITNESS_BOUNDARY_BINDING')
    if committed > plan['cutoff_ms'] or bound > plan['cutoff_ms']:
        return _verdict(plan, 'UNAVAILABLE', 'LATE_OR_UNCERTAIN_AT_CUTOFF',
                        conservative_available_at=bound)
    return _verdict(plan, 'FIXTURE_VERIFIED', 'SYNTHETIC_BOUNDARY_VERIFIED',
                    witness_sha256=plan['witness_sha256'], anchor_sha256=plan['anchor_sha256'],
                    original_sha256=witness['original_sha256'], clock_sha256=witness['clock_sha256'],
                    boundary=scope['boundary'], attested_available_at=available,
                    conservative_available_at=bound)


class FixtureFactory:
    """Read pins from Factory configuration supplied by the independent custodian.

    Configure the root and commitment digest outside the evidence submitter's
    request. The read-only verifier exposes no way to provision or rotate them.
    """

    def __init__(self, trusted_root, *, commitment_sha256):
        self._trusted_directory = _pin_directory(_resolved_directory(trusted_root))
        need(_pin(commitment_sha256), 'WITNESS_FACTORY_COMMITMENT_PIN')
        self._commitment_sha256 = commitment_sha256

    def verify_factory_fixture(self, store, plan, *, expected_receipt):
        """Re-read the commitment and verify an untrusted submission."""
        store._directory.verify()
        need(_disjoint(self._trusted_directory.root, store.root), 'WITNESS_FACTORY_STORE_OVERLAP')
        try:
            raw = self._trusted_directory.read('fixture-pins.json')
        except FileNotFoundError as error:
            raise ValueError('WITNESS_FACTORY_COMMITMENT_MISSING') from error
        need(digest(raw) == self._commitment_sha256, 'WITNESS_FACTORY_COMMITMENT_PIN')
        pins = json.loads(raw)
        _shape(pins, 'schema plan_sha256 receipt_sha256 trust_root trust_root_version', 'WITNESS_FACTORY_PINS')
        need(pins['schema'] == 'aql.witness.factory-fixture-pins.v1'
             and canonical(pins) == raw and _pin(pins['plan_sha256']) and _pin(pins['receipt_sha256'])
             and all(type(pins[key]) is str and pins[key] for key in ('trust_root', 'trust_root_version')),
             'WITNESS_FACTORY_PINS')
        need(digest(canonical(plan)) == pins['plan_sha256'], 'WITNESS_FACTORY_PLAN_PIN')
        need(all(plan[key] == pins[key] for key in ('trust_root', 'trust_root_version')),
             'WITNESS_FACTORY_TRUST_ROOT')
        need(digest(canonical(expected_receipt)) == pins['receipt_sha256'], 'WITNESS_FACTORY_RECEIPT_PIN')
        need(verify_fixture(store, plan, plan_pin=pins['plan_sha256']) == expected_receipt,
             'WITNESS_FACTORY_RECEIPT_MISMATCH')
        return dict(**SAFETY, fixture_receipt_sha256=pins['receipt_sha256'], evaluation='REFUSED',
                    reason='SYNTHETIC_FIXTURE_ONLY', historical_admission='UNAVAILABLE')


def verify_candidate_inventory(store, candidates, *, inventory_pin):
    """Search independently committed evidence candidates in the specified order."""
    need(_pin(inventory_pin) and digest(canonical(candidates)) == inventory_pin
         and type(candidates) is list and 0 < len(candidates) <= 64, 'WITNESS_SEARCH_PIN')
    for entry in candidates:
        _shape(entry, 'source_kind plan plan_pin', 'WITNESS_SEARCH_ENTRY')
        need(entry['source_kind'] in SOURCE_ORDER and type(entry['plan']) is dict,
             'WITNESS_SEARCH_ENTRY')
    first = candidates[0]['plan']
    reports = []
    for entry in sorted(candidates, key=lambda row: SOURCE_ORDER.index(row['source_kind'])):
        plan = entry['plan']
        fields = ('decision_input_id', 'scope', 'start_ms', 'end_ms', 'cutoff_ms')
        need(all(plan.get(key) == first.get(key) for key in fields), 'WITNESS_SEARCH_SCOPE')
        result = verify_fixture(store, plan, plan_pin=entry['plan_pin'])
        if plan['witness_sha256'] is not None:
            try:
                observed_kind = store.document(plan['witness_sha256'])['source_kind']
            except FileNotFoundError:
                observed_kind = None
            need(observed_kind is None or observed_kind == entry['source_kind'], 'WITNESS_SEARCH_SOURCE')
        reports.append(dict(source_kind=entry['source_kind'], plan_sha256=entry['plan_pin'],
                            result=result))
        if result['status'] == 'FIXTURE_VERIFIED':
            break
    return dict(**SAFETY, schema='aql.witness.fixture-search.v1', inventory_sha256=inventory_pin,
                historical_admission='UNAVAILABLE', candidates_checked=reports)
