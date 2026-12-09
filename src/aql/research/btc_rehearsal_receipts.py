"""Create-only rehearsal receipt storage and terminal receipt validation."""

from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from aql.research.btc_rehearsal_evidence import SAFETY, STAGES, _is_pin
from aql.warehouse.storage import canonical, need, seal

MAX_ARTIFACT = 16 * 1024 * 1024


def _root(path):
    root = Path(path)
    need(root.is_absolute() and '..' not in root.parts, 'REHEARSAL_STAGING_SCOPE')
    for component in (root, *root.parents):
        info = component.lstat()
        need(stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'REHEARSAL_STAGING_LINK')
    return root


def _write(path, value):
    with path.open('xb') as file:
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
    return sha256(value).hexdigest()


def _read(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
         and not getattr(info, 'st_file_attributes', 0) & 0x400, 'REHEARSAL_ARTIFACT_SCOPE')
    with path.open('rb') as file:
        need(os.path.samestat(info, os.fstat(file.fileno())), 'REHEARSAL_ARTIFACT_SCOPE')
        raw = file.read(MAX_ARTIFACT + 1)
    need(len(raw) <= MAX_ARTIFACT, 'REHEARSAL_ARTIFACT_LIMIT')
    return raw


def retain_stage(staging, *, run_id, stage, command, command_pin, previous_pin, output, log,
                 status, run_mode=None):
    """Retain one already-evaluated stage; only PASS can lead to completion."""
    need(stage in STAGES and type(run_id) is str and bool(run_id.strip())
         and type(command) is bytes and _is_pin(command_pin) and seal(command) == command_pin
         and type(log) is bytes and len(log) <= MAX_ARTIFACT
         and status in ('PASS', 'UNAVAILABLE', 'REFUSED'), 'REHEARSAL_STAGE_EVIDENCE')
    mode = {} if run_mode is None else {'run_mode': run_mode}
    need(run_mode in (None, 'DIAGNOSTIC', 'POSITIVE_FIXTURE')
         and (run_mode != 'POSITIVE_FIXTURE' or status != 'UNAVAILABLE'),
         'REHEARSAL_RUN_MODE')
    index = STAGES.index(stage)
    root = _root(staging)
    if index:
        predecessor = _read(root / f'{index - 1}.receipt.json')
        need(seal(predecessor) == previous_pin, 'REHEARSAL_PREDECESSOR_PIN')
        parent = json.loads(predecessor)
        need(type(parent) is dict and parent.get('schema') == 'aql.rehearsal.stage-receipt.v1'
             and all(type(parent.get(key)) is type(value) and parent[key] == value
                     for key, value in SAFETY.items())
             and _is_pin(parent.get('command_sha256'))
             and parent.get('run_mode') == run_mode
             and parent.get('integration_run_id') == run_id
             and parent.get('stage_id') == STAGES[index - 1]
             and parent.get('log_sha256') == seal(_read(root / f'{index - 1}.log'))
             and parent.get('output_sha256') == seal(_read(root / f'{index - 1}.output.json'))
             and (parent.get('status') == 'PASS'
                  or parent.get('status') == 'UNAVAILABLE' and status in ('UNAVAILABLE', 'REFUSED')),
             'REHEARSAL_PREDECESSOR_REFUSED')
    else:
        need(previous_pin is None, 'REHEARSAL_UNEXPECTED_PREDECESSOR')
    output_raw = canonical(output)
    need(len(output_raw) <= MAX_ARTIFACT, 'REHEARSAL_ARTIFACT_LIMIT')
    receipt = dict(schema='aql.rehearsal.stage-receipt.v1', **SAFETY, **mode,
                   integration_run_id=run_id, stage_id=stage, status=status,
                   command_sha256=command_pin, previous_receipt_sha256=previous_pin,
                   output_sha256=seal(output_raw), log_sha256=seal(log))
    _write(root / f'{index}.log', log)
    _write(root / f'{index}.output.json', output_raw)
    return _write(root / f'{index}.receipt.json', canonical(receipt))


def _verify_terminal(staging, *, run_id, command_pins, terminal_pin, allow_unavailable, stages=STAGES, run_mode=None):
    root = _root(staging)
    need(set(command_pins) == set(stages), 'REHEARSAL_COMMAND_CENSUS')
    mode = {} if run_mode is None else {'run_mode': run_mode}
    need(run_mode in (None, 'DIAGNOSTIC', 'POSITIVE_FIXTURE')
         and (run_mode is None or allow_unavailable == (run_mode == 'DIAGNOSTIC')),
         'REHEARSAL_RUN_MODE')
    previous = None
    unavailable = False
    for index, stage in enumerate(stages):
        raw = _read(root / f'{index}.receipt.json')
        receipt = json.loads(raw)
        need(type(receipt) is dict, 'REHEARSAL_COMPLETION_REFUSED')
        status = receipt.get('status')
        need(status == 'PASS' and not unavailable or allow_unavailable and status == 'UNAVAILABLE',
             'REHEARSAL_COMPLETION_REFUSED')
        unavailable = unavailable or status == 'UNAVAILABLE'
        need(receipt == dict(schema='aql.rehearsal.stage-receipt.v1', **SAFETY, **mode,
                            integration_run_id=run_id, stage_id=stage, status=status,
                            command_sha256=command_pins[stage], previous_receipt_sha256=previous,
                            log_sha256=seal(_read(root / f'{index}.log')),
                            output_sha256=seal(_read(root / f'{index}.output.json')))
             and _is_pin(command_pins[stage]), 'REHEARSAL_COMPLETION_REFUSED')
        previous = seal(raw)
    need(previous == terminal_pin, 'REHEARSAL_TERMINAL_PIN')
    return root, unavailable


def publish_unavailable(staging, *, run_id, command_pins, terminal_pin, run_mode):
    """Record a verified diagnostic outcome separately from successful completion."""
    need(run_mode == 'DIAGNOSTIC', 'REHEARSAL_RUN_MODE')
    root, unavailable = _verify_terminal(staging, run_id=run_id, command_pins=command_pins,
                                         terminal_pin=terminal_pin, allow_unavailable=True, run_mode=run_mode)
    need(unavailable and not (root / 'completion.json').exists(), 'REHEARSAL_DIAGNOSTIC_REFUSED')
    return _write(root / 'unavailable.json', canonical(dict(
        schema='aql.rehearsal.diagnostic-terminal.v1', **SAFETY,
        integration_run_id=run_id, terminal_receipt_sha256=terminal_pin, run_mode=run_mode, status='UNAVAILABLE')))


def publish_completion(staging, *, run_id, command_pins, terminal_pin, run_mode):
    """Read back the full chain before creating an accepted completion receipt."""
    need(run_mode == 'POSITIVE_FIXTURE', 'REHEARSAL_RUN_MODE')
    root, _ = _verify_terminal(staging, run_id=run_id, command_pins=command_pins,
                               terminal_pin=terminal_pin, allow_unavailable=False, run_mode=run_mode)
    if run_mode == 'POSITIVE_FIXTURE':
        factory = json.loads(_read(root / '4.output.json'))
        need(factory['status'] == 'PASS'
             and seal(_read(root / 'fixture-factory.sqlite')) == factory['db_sha256'],
             'REHEARSAL_FIXTURE_FACTORY_DB')
    if (root / 'completion.json').exists():
        raise FileExistsError('REHEARSAL_COMPLETION_EXISTS')
    candidate = root / 'completion.candidate.json'
    digest = _write(candidate, canonical(dict(
        schema='aql.rehearsal.completion.v1', **SAFETY, integration_run_id=run_id,
        terminal_receipt_sha256=terminal_pin, run_mode=run_mode, status='PASS')))
    os.link(candidate, root / 'completion.json')
    return digest
