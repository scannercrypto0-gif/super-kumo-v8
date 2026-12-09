"""Create-only retention and restart checks for BTC live evidence."""

from hashlib import file_digest
import shutil
import stat

from aql.observation.btc_live_segment import (
    DISK_RESERVE, ENDPOINT, MAX_SEGMENT_BYTES, SEGMENT_ID, _create, _safe_root, inspect_segment,
)
from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need, seal

MAX_ROOT_BYTES = 100 * 1024**3
MAX_ROOT_ENTRIES = 100_000
SEGMENT_RESERVATION = 4 * MAX_SEGMENT_BYTES
SEGMENT_SUFFIXES = frozenset((
    '.open.json', '.clock.json', '.clock-failure.json', '.transport.ndjson', '.capture.ndjson',
    '.ndjson.zst', '.parquet', '.finalized.json', '.run.json', '.quarantine.json',
))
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
    need(inspect_segment(source, segment_id, manifest_sha256=manifest_pin) == 'FINALIZED',
         'LIVE_BACKUP_EVIDENCE')
    suffixes = ('.capture.ndjson', '.ndjson.zst', '.parquet', '.finalized.json')
    if inventory_record is not None:
        paths = _segment_inventory(source).get(segment_id, {})
        need(inventory_record == {'manifest_sha256': manifest_pin, 'files': _interrupted_files(paths)},
             'LIVE_BACKUP_FULL_PIN')
        suffixes = tuple(sorted(paths, key=lambda key: key == '.finalized.json'))
    need(all(not (backup / (segment_id + suffix)).exists() for suffix in suffixes),
         'LIVE_BACKUP_TARGET_EXISTS')
    verify_destination(backup, needed=sum((source / (segment_id + suffix)).stat().st_size
                                          for suffix in suffixes))
    source_capture = source / (segment_id + '.capture.ndjson')
    source_manifest = source / (segment_id + '.finalized.json')
    import json
    import pyarrow as pa

    report = json.loads(source_manifest.read_bytes())
    capture = source_capture.lstat()
    need(stat.S_ISREG(capture.st_mode) and capture.st_nlink == 1
         and not getattr(capture, 'st_file_attributes', 0) & 0x400
         and capture.st_size == report['raw_bytes'], 'LIVE_BACKUP_CAPTURE_SCOPE')
    compressed = (source / (segment_id + '.ndjson.zst')).read_bytes()
    raw_capture = pa.Codec('zstd').decompress(compressed, report['raw_bytes']).to_pybytes()
    need(source_capture.read_bytes() == raw_capture, 'LIVE_BACKUP_CAPTURE_MISMATCH')
    for suffix in suffixes:
        input_file = source / (segment_id + suffix)
        info = input_file.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and not getattr(info, 'st_file_attributes', 0) & 0x400
             and 0 <= info.st_size <= MAX_SEGMENT_BYTES, 'LIVE_BACKUP_FILE_SCOPE')
        raw = input_file.read_bytes()
        target = backup / input_file.name
        _create(target, raw)
        need(target.read_bytes() == raw, 'LIVE_BACKUP_READBACK')
    need(inspect_segment(backup, segment_id, manifest_sha256=manifest_pin) == 'FINALIZED',
         'LIVE_BACKUP_READBACK')
    if inventory_record is not None:
        backed_up = _segment_inventory(backup).get(segment_id, {})
        need(_interrupted_files(backed_up) == inventory_record['files'], 'LIVE_BACKUP_FULL_PIN')


def _segment_inventory(root):
    files = {}
    for path in root.iterdir():
        if path.name == LEASE_NAME:
            continue
        segment, delimiter, suffix = path.name.partition('.')
        need(delimiter and SEGMENT_ID.fullmatch(segment) and '.' + suffix in SEGMENT_SUFFIXES,
             'LIVE_RESTART_UNRECOGNIZED_FILE')
        files.setdefault(segment, {})['.' + suffix] = path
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


def restart_manifest(root, *, run_id, prior_segments, prior_segments_pin, started_utc):
    """Re-verify a separately pinned segment inventory before resuming capture."""
    need(type(run_id) is str and bool(run_id.strip()) and type(started_utc) is str,
         'LIVE_RUN_IDENTITY')
    need(type(prior_segments) is dict and seal(canonical(prior_segments)) == prior_segments_pin,
         'LIVE_RESTART_INVENTORY_PIN')
    root = _safe_root(root)
    verify_destination(root)
    files = _segment_inventory(root)
    need(set(files) == set(prior_segments), 'LIVE_RESTART_INVENTORY_SCOPE')
    segments = []
    for key, pin in sorted(prior_segments.items()):
        need(type(key) is str and SEGMENT_ID.fullmatch(key), 'LIVE_SEGMENT_ID')
        paths = files[key]
        if type(pin) is dict and 'manifest_sha256' in pin:
            need(set(pin) == {'manifest_sha256', 'files'}
                 and _interrupted_files(paths) == pin['files']
                 and inspect_segment(root, key, manifest_sha256=pin['manifest_sha256']) == 'FINALIZED',
                 'LIVE_RESTART_FINALIZED_PIN')
            segments.append(dict(segment_id=key, state='FINALIZED',
                                 manifest_sha256=pin['manifest_sha256'], files=pin['files']))
        elif type(pin) is dict:
            need(set(pin) == {'interrupted_files'}
                 and '.finalized.json' not in paths and '.run.json' not in paths
                 and _interrupted_files(paths) == pin['interrupted_files'],
                 'LIVE_RESTART_INTERRUPTED_PIN')
            segments.append(dict(segment_id=key, state='INTERRUPTED', manifest_sha256=None,
                                 interrupted_files=pin['interrupted_files']))
        else:
            need(inspect_segment(root, key, manifest_sha256=pin) == 'FINALIZED',
                 'LIVE_RESTART_SEGMENT_INTEGRITY')
            segments.append(dict(segment_id=key, state='FINALIZED', manifest_sha256=pin))
    return dict(schema='aql.research-run-manifest.v1', run_id=run_id, started_utc=started_utc,
                run_type='LIVE_OBSERVATION', status='RESTART_CHECKED', source=ENDPOINT,
                evidence=dict(prior_segments=segments, inventory_sha256=prior_segments_pin),
                limitations=['NEW_TRUSTED_CLOCK_SAMPLE_REQUIRED', 'PRIOR_GAPS_NOT_RESOLVED'],
                strategy='NOT_APPLICABLE', trades='NOT_APPLICABLE', performance='NOT_APPLICABLE',
                holdout_start_ms=HOLDOUT_START_MS, orders=0, trading_authority='NONE')
