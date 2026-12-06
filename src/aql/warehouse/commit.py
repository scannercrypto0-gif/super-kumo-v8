"""Durable intent for publishing all the shards of one validated archive."""

import json
import os
import re

from .storage import SHARD_CAP, canonical, durable_replace, need, seal, sync_directory

INTENT = 'catalog/archive-commit.pending'
STAGED_SUFFIX = '.archive-pending'
DIGEST = re.compile(r'[a-f0-9]{64}')
SHARD = re.compile(r'bars/\d{4}-\d{2}-\d{2}\.sqlite')


def remove_scratch(path):
    if path.exists():
        need(path.is_file() and path.stat().st_nlink == 1, 'SCRATCH_HARDLINK_DENIED')
        path.unlink()


def atomic_state(warehouse, relative, body):
    target = warehouse.path(relative)
    raw = state_bytes(body)
    warehouse.budget(len(raw))
    write_state(target, warehouse.path(relative + '.tmp'), raw)


def state_bytes(body):
    return canonical(dict(body=body, sha256=seal(canonical(body))))


def write_state(target, temporary, raw):
    remove_scratch(temporary)
    with temporary.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    durable_replace(temporary, target)


def read_state(path, error):
    try:
        need(path.stat().st_size <= 8 * 1024 * 1024 and path.stat().st_nlink == 1, error)
        state = json.loads(path.read_bytes())
        body = state['body']
        need(isinstance(body, dict) and state['sha256'] == seal(canonical(body)), error)
        return body
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError(error) from exc


def shard_digest(path):
    if not path.exists():
        return None
    need(path.stat().st_size <= SHARD_CAP and path.stat().st_nlink == 1, 'SHARD_BOUND')
    return seal(path.read_bytes())


def recover_archive(warehouse):
    need(warehouse.locked, 'WRITER_LOCK_REQUIRED')
    intent = warehouse.path(INTENT)
    if not intent.exists():
        for scratch in warehouse.path('bars').glob('????-??-??.sqlite' + STAGED_SUFFIX):
            remove_scratch(warehouse.path('bars/' + scratch.name))
        return

    state = read_state(intent, 'ARCHIVE_COMMIT_INVALID')
    receipt = state['receipt']
    result = state['result']
    pin = receipt['source_zip_sha256']
    check = receipt['checksum_sha256']
    need(state['symbol'] == warehouse.symbol and DIGEST.fullmatch(pin)
         and DIGEST.fullmatch(check) and result['source_sha256'] == pin
         and result['key'] == receipt['key'], 'ARCHIVE_COMMIT_INVALID')
    from .engine import parse_receipted_archive
    raw = warehouse.path(f'raw/{pin}.zip').read_bytes()
    checksum = warehouse.path(f'raw/{check}.CHECKSUM').read_bytes()
    need(seal(raw) == pin and seal(checksum) == check, 'ARCHIVE_COMMIT_ORIGINAL')
    parse_receipted_archive(warehouse, raw, checksum, receipt)

    shards = state['shards']
    need(isinstance(shards, dict) and len(shards) <= 31, 'ARCHIVE_COMMIT_INVALID')
    pending = []
    for relative, digests in shards.items():
        need(SHARD.fullmatch(relative), 'ARCHIVE_COMMIT_INVALID')
        before, after = digests
        target = warehouse.path(relative)
        staged = warehouse.path(relative + STAGED_SUFFIX)
        current = shard_digest(target)
        if state.get('preserve_shards') is True or 'native_anomaly_id' in receipt:
            need(before is None, 'NATIVE_ANOMALY_SHARD_CHANGED')
        if current != after:
            need(current == before and shard_digest(staged) == after and after is not None,
                 'ARCHIVE_COMMIT_SHARD_DIVERGED')
            pending.append((staged, target))
    for staged, target in pending:
        durable_replace(staged, target)
    warehouse.write_once(f'catalog/{pin}.json', canonical(receipt))
    warehouse.document('receipts', result)
    from .registry import _snapshot
    _snapshot(warehouse, synchronize=True)
    intent.unlink()
    sync_directory(intent.parent)


def stop_if_pending(warehouse, cause):
    if warehouse.path(INTENT).exists():
        raise ValueError('ARCHIVE_COMMIT_RECOVERY_REQUIRED') from cause
