"""Create-only retention and restart checks for BTC live evidence."""

from hashlib import file_digest
import json
import shutil
import stat

from aql.observation.btc_live_layout import CATEGORIES, parse_artifact
from aql.observation.btc_live_segment import (
    DISK_RESERVE, ENDPOINT, MAX_SEGMENT_BYTES, SEGMENT_ID, _create, _safe_root, inspect_segment,
)
from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need, seal

MAX_ROOT_BYTES = 100 * 1024**3
MAX_ROOT_ENTRIES = 100_000
SEGMENT_RESERVATION = 4 * MAX_SEGMENT_BYTES
LEASE_NAME = 'collector.lease'



def verify_destination(root, *, needed=SEGMENT_RESERVATION):
    """Enforce a quota across UTC partitions without following aliases."""
    root = _safe_root(root)
    pending, entries, used = [root], 0, 0
    while pending:
        for path in pending.pop().iterdir():
            entries += 1
            need(entries <= MAX_ROOT_ENTRIES, 'LIVE_DESTINATION_ENTRY_LIMIT')
            info = path.lstat()
            need(not getattr(info, 'st_file_attributes', 0) & 0x400, 'LIVE_DESTINATION_LINK')
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            else:
                need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'LIVE_DESTINATION_LINK')
                used += info.st_size
                need(used + needed <= MAX_ROOT_BYTES, 'LIVE_DESTINATION_QUOTA')
    need(shutil.disk_usage(root).free >= needed + DISK_RESERVE, 'LIVE_DISK_RESERVE')
    return used


def backup_segment(source, backup, segment_id, *, manifest_pin, inventory_record=None):
    """Verify independent custody before creating any backup objects."""
    source, backup = _safe_root(source), _safe_root(backup)
    need(not source.is_relative_to(backup) and not backup.is_relative_to(source),
         'LIVE_BACKUP_OVERLAP')
    source_paths = _segment_inventory(source).get(segment_id, {})
    need(inspect_segment(source, segment_id, manifest_sha256=manifest_pin, artifact_paths=source_paths)
         == 'FINALIZED', 'LIVE_BACKUP_EVIDENCE')
    suffixes = ('.capture.ndjson', '.ndjson.zst', '.parquet', '.finalized.json')
    if inventory_record is not None:
        need(inventory_record['manifest_sha256'] == manifest_pin
             and _file_inventory_matches(source, source_paths, inventory_record, 'files'),
             'LIVE_BACKUP_FULL_PIN')
        suffixes = tuple(sorted(source_paths, key=lambda key: key == '.finalized.json'))
    targets = {suffix: backup / source_paths[suffix].relative_to(source) for suffix in suffixes}
    need(all(not target.exists() and not target.is_symlink() for target in targets.values()),
         'LIVE_BACKUP_TARGET_EXISTS')
    verify_destination(backup, needed=sum(source_paths[suffix].stat().st_size for suffix in suffixes))
    for suffix, target in targets.items():
        parent = backup
        for part in target.parent.relative_to(backup).parts:
            parent /= part
            parent.mkdir(exist_ok=True)
            _safe_root(parent)
        raw = source_paths[suffix].read_bytes()
        _create(target, raw)
        need(target.read_bytes() == raw, 'LIVE_BACKUP_READBACK')
    need(inspect_segment(backup, segment_id, manifest_sha256=manifest_pin, artifact_paths=targets)
         == 'FINALIZED', 'LIVE_BACKUP_READBACK')
    if inventory_record is not None:
        need(_file_inventory_matches(backup, targets, inventory_record, 'files'), 'LIVE_BACKUP_FULL_PIN')


def _segment_inventory(root):
    files = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            if path == root / LEASE_NAME:
                continue
            info = path.lstat()
            need(not getattr(info, 'st_file_attributes', 0) & 0x400, 'LIVE_DESTINATION_LINK')
            if stat.S_ISDIR(info.st_mode):
                need(path.relative_to(root).parts[0] in set(CATEGORIES.values())
                     and len(path.relative_to(root).parts) <= 4, 'LIVE_DATED_ARTIFACT_SCOPE')
                pending.append(path)
                continue
            need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'LIVE_DESTINATION_LINK')
            segment, suffix = parse_artifact(root, path)
            need(SEGMENT_ID.fullmatch(segment) and suffix not in files.get(segment, {}),
                 'LIVE_RESTART_UNRECOGNIZED_FILE')
            files.setdefault(segment, {})[suffix] = path
    return files


def _interrupted_files(paths):
    pins = {}
    for suffix, path in sorted(paths.items()):
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and not getattr(info, 'st_file_attributes', 0) & 0x400
             and info.st_size <= MAX_SEGMENT_BYTES, 'LIVE_RESTART_INTERRUPTED_SCOPE')
        with path.open('rb') as handle:
            pins[suffix] = file_digest(handle, 'sha256').hexdigest()
    return pins


def _file_inventory_matches(root, paths, pin, field):
    actual_locations = {suffix: path.relative_to(root).as_posix() for suffix, path in paths.items()}
    dated = any(len(path.relative_to(root).parts) > 1 for path in paths.values())
    return (_interrupted_files(paths) == pin[field]
            and (not dated and 'locations' not in pin or pin.get('locations') == actual_locations))


def _publication_pins(paths):
    """Return the last complete publication binding, if every receipt survived."""
    if '.stop.json' in paths or not {'.run.json', '.transport.ndjson', '.finalized.json'} <= paths.keys():
        return None
    try:
        raw = paths['.run.json'].read_bytes()
        run = json.loads(raw)
        if (type(run) is not dict or raw != canonical(run)
                or run.get('schema') != 'aql.research-run-manifest.v1'
                or run.get('run_type') != 'LIVE_OBSERVATION'
                or run.get('completion_status') != 'NOT_ATTESTED'
                or type(run.get('orders')) is not int or run['orders'] != 0
                or run.get('trading_authority') != 'NONE'):
            return None
        pins = _interrupted_files({key: paths[key] for key in ('.transport.ndjson', '.finalized.json')})
        if (run.get('transport_sha256') != pins['.transport.ndjson']
                or run.get('segment_sha256') != pins['.finalized.json']):
            return None
        return pins['.finalized.json']
    except (OSError, ValueError, TypeError):
        return None


def restart_manifest(root, *, run_id, prior_segments, prior_segments_pin, started_utc):
    """Re-verify pinned segment and terminal manifest evidence before resuming capture."""
    need(type(run_id) is str and bool(run_id.strip()) and type(started_utc) is str,
         'LIVE_RUN_IDENTITY')
    need(type(prior_segments) is dict and seal(canonical(prior_segments)) == prior_segments_pin,
         'LIVE_RESTART_INVENTORY_PIN')
    root = _safe_root(root)
    verify_destination(root)
    files = _segment_inventory(root)
    need(set(files) == set(prior_segments), 'LIVE_RESTART_INVENTORY_SCOPE')
    segments, terminals = [], []
    for key, pin in sorted(prior_segments.items()):
        need(type(key) is str and SEGMENT_ID.fullmatch(key), 'LIVE_SEGMENT_ID')
        paths = files[key]
        if '.terminal.json' in paths or (type(pin) is dict and 'terminal_sha256' in pin):
            need(type(pin) is dict and set(pin) == {'terminal_sha256', 'location'}
                 and set(paths) == {'.terminal.json'}, 'LIVE_RESTART_TERMINAL_SCOPE')
            path = paths['.terminal.json']
            need(path.relative_to(root).as_posix() == pin['location'], 'LIVE_RESTART_TERMINAL_PIN')
            with path.open('rb') as handle:
                need(file_digest(handle, 'sha256').hexdigest() == pin['terminal_sha256'],
                     'LIVE_RESTART_TERMINAL_PIN')
            terminals.append(dict(session_id=key, **pin))
        elif type(pin) is dict and 'manifest_sha256' in pin:
            need(set(pin) - {'locations'} == {'manifest_sha256', 'files'}
                 and _publication_pins(paths) == pin['manifest_sha256']
                 and _file_inventory_matches(root, paths, pin, 'files')
                 and inspect_segment(root, key, manifest_sha256=pin['manifest_sha256'], artifact_paths=paths) == 'FINALIZED',
                 'LIVE_RESTART_FINALIZED_PIN')
            segments.append(dict(segment_id=key, state='FINALIZED',
                                 manifest_sha256=pin['manifest_sha256'], files=pin['files']))
        elif type(pin) is dict:
            need(set(pin) - {'locations'} == {'interrupted_files'}
                 and _publication_pins(paths) is None
                 and _file_inventory_matches(root, paths, pin, 'interrupted_files'),
                 'LIVE_RESTART_INTERRUPTED_PIN')
            segments.append(dict(segment_id=key, state='INTERRUPTED', manifest_sha256=None,
                                 interrupted_files=pin['interrupted_files']))
        else:
            need(inspect_segment(root, key, manifest_sha256=pin, artifact_paths=paths) == 'FINALIZED',
                 'LIVE_RESTART_SEGMENT_INTEGRITY')
            segments.append(dict(segment_id=key, state='FINALIZED', manifest_sha256=pin))
    return dict(schema='aql.research-run-manifest.v1', run_id=run_id, started_utc=started_utc,
                run_type='LIVE_OBSERVATION', status='RESTART_CHECKED', source=ENDPOINT,
                evidence=dict(prior_segments=segments, prior_terminal_manifests=terminals,
                              inventory_sha256=prior_segments_pin),
                limitations=['NEW_TRUSTED_CLOCK_SAMPLE_REQUIRED', 'PRIOR_GAPS_NOT_RESOLVED'],
                strategy='NOT_APPLICABLE', trades='NOT_APPLICABLE', performance='NOT_APPLICABLE',
                holdout_start_ms=HOLDOUT_START_MS, orders=0, trading_authority='NONE')
