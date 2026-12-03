"""Render local Paper simulation evidence as immutable offline notifications."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
from tempfile import NamedTemporaryFile

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    _ROOT = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(_ROOT / 'src'), str(_ROOT)]

from aql.observation.contracts import canonical, digest
from aql.observation.position_journal import DurablePositionJournal
from aql.observation.positions import PositionEvent, PositionLedger
from aql.paper_sim.engine import SOURCE as PAPER_SIM_SOURCE
from aql.warehouse.storage import _writer_lock, safe, sync_directory
from tools.atlas_holdout import HOLDOUT_START_MS

OUTBOX = PureWindowsPath('E:/ATLAS/outbox')
WAREHOUSE = PureWindowsPath('E:/ATLAS/DataWarehouse')
SCHEMA = 'aql.atlas.paper-outbox-message.v1'
RUN_SOURCE = 'PAPER_SIM_RETROSPECTIVE_NOT_VENUE_V1'
RUN_STATUS = 'RETROSPECTIVE_PAPER_MODEL_ONLY'
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_EVENTS = 10000
TEMP_NAME = re.compile(r'\.atlas-outbox-pending-[a-z0-9_]{8}')
HEX_SHA256 = re.compile(r'[0-9a-f]{64}')


def _windows_path(value, *, output):
    path = PureWindowsPath(value)
    if (path.drive.casefold() != 'e:' or not path.is_absolute() or path.is_reserved()
            or any(part.endswith(('.', ' ')) or ':' in part for part in path.parts[1:])):
        raise ValueError('OUTBOX_E_DRIVE_REQUIRED')
    if output:
        if path != OUTBOX:
            raise ValueError('OUTBOX_DIRECTORY_REQUIRED')
    elif path.is_relative_to(WAREHOUSE) or path.is_relative_to(OUTBOX):
        raise ValueError('OUTBOX_INPUT_PATH_REFUSED')
    return path


def _owner_path(value, *, output=False):
    path = _windows_path(value, output=output)
    if os.name != 'nt':
        raise ValueError('OUTBOX_WINDOWS_E_DRIVE_REQUIRED')
    resolved = safe(Path(path)).resolve()
    _windows_path(resolved, output=output)
    return resolved


def _regular_info(path):
    info = safe(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('OUTBOX_INPUT_FILE_SCOPE')
    return info


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError('OUTBOX_DUPLICATE_JSON_KEY')
        fields[key] = value
    return fields


def read_summary(path):
    path = safe(path)
    before = _regular_info(path)
    if not 0 < before.st_size <= MAX_INPUT_BYTES:
        raise ValueError('OUTBOX_INPUT_SIZE')
    with path.open('rb') as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) != before.st_size or _identity(os.fstat(stream.fileno())) != _identity(before):
            raise ValueError('OUTBOX_INPUT_CHANGED')
    if _identity(_regular_info(path)) != _identity(before):
        raise ValueError('OUTBOX_INPUT_CHANGED')
    return json.loads(raw, object_pairs_hook=_unique_fields)


def read_journal(path):
    path = safe(path)
    before = _regular_info(path)
    if before.st_size > MAX_INPUT_BYTES:
        raise ValueError('OUTBOX_INPUT_SIZE')
    events = tuple(DurablePositionJournal(path).ledger.events.values())
    if _identity(_regular_info(path)) != _identity(before):
        raise ValueError('OUTBOX_INPUT_CHANGED')
    if len(events) > MAX_EVENTS:
        raise ValueError('OUTBOX_EVENT_COUNT')
    return events


def _envelope(kind, identity, payload):
    body = dict(schema=SCHEMA, message_id=digest([SCHEMA, kind, identity]),
                message_type=kind, delivery='OFFLINE_ONLY', orders=0,
                trading_authority='NONE', payload=payload)
    return dict(body, message_sha256=digest(body))


def event_message(event):
    if type(event) is not PositionEvent or event.source not in (PAPER_SIM_SOURCE, RUN_SOURCE):
        raise ValueError('OUTBOX_EVENT_SOURCE')
    if not 0 <= event.event_ms <= event.received_ms < HOLDOUT_START_MS:
        raise ValueError('OUTBOX_EVENT_HOLDOUT')
    return _envelope('PAPER_EVENT', [event.position_id, event.event_id], dict(
        position_sha256=digest(event.position_id),
        simulated_journal_event=event.kind,
        event_ms=event.event_ms,
        received_ms=event.received_ms,
        evidence_sha256=digest(asdict(event)),
    ))


def _summary_messages(report):
    if (type(report) is not dict or report.get('status') != RUN_STATUS
            or report.get('source_class') != 'RETROSPECTIVE_NON_PIT'
            or type(report.get('orders')) is not int or report['orders'] != 0
            or report.get('trading_authority') != 'NONE'):
        raise ValueError('OUTBOX_SIMULATION_REPORT_REQUIRED')

    body = {name: value for name, value in report.items() if name != 'report_sha256'}
    if report.get('report_sha256') != digest(body):
        raise ValueError('OUTBOX_REPORT_DIGEST')
    start, end = report.get('start_ms'), report.get('end_exclusive_ms')
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= HOLDOUT_START_MS:
        raise ValueError('OUTBOX_REPORT_HOLDOUT')
    run_sha, count, events = report.get('run_sha256'), report.get('bar_count'), report.get('events')
    if (type(run_sha) is not str or not HEX_SHA256.fullmatch(run_sha)
            or type(count) is not int or count < 0 or type(events) is not list or len(events) > MAX_EVENTS):
        raise ValueError('OUTBOX_REPORT_SHAPE')
    summary = _envelope('PAPER_RUN_SUMMARY', run_sha, dict(
        report_sha256=report['report_sha256'], run_sha256=run_sha,
        start_ms=start, end_exclusive_ms=end, bar_count=count, event_count=len(events),
        source_class='RETROSPECTIVE_NON_PIT',
    ))
    ledger = PositionLedger()
    messages = [summary]
    for raw in events:
        event = PositionEvent(**raw)
        if event.source != RUN_SOURCE or not start <= event.event_ms <= event.received_ms < end:
            raise ValueError('OUTBOX_REPORT_EVENT_SCOPE')
        if ledger.append(event) != 'inserted':
            raise ValueError('OUTBOX_REPORT_DUPLICATE_EVENT')
        messages.append(event_message(event))
    return messages


def messages_for(events=(), summary=None):
    messages = {}
    for message in [*(event_message(event) for event in events),
                    *(_summary_messages(summary) if summary is not None else ())]:
        message_id = message['message_id']
        if messages.setdefault(message_id, message) != message:
            raise ValueError('OUTBOX_MESSAGE_ID_CONFLICT')
    return [messages[key] for key in sorted(messages)]


def _check_existing(path, raw):
    path = safe(path)
    if not path.exists():
        return False
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(raw):
        raise ValueError('OUTBOX_MESSAGE_ID_CONFLICT')
    if path.read_bytes() != raw:
        raise ValueError('OUTBOX_MESSAGE_ID_CONFLICT')
    return True


def _publish(path, raw):
    path = safe(path)
    scratch = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix='.atlas-outbox-pending-', delete=False) as stream:
            scratch = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(scratch, path)
        sync_directory(path.parent)
    finally:
        if scratch is not None:
            scratch.unlink(missing_ok=True)
            sync_directory(path.parent)


def render_outbox(outbox, *, events=(), summary=None):
    """Validate the inputs before materializing any new message."""
    messages = messages_for(events, summary)
    result = dict(schema=SCHEMA, delivery='OFFLINE_ONLY', orders=0, trading_authority='NONE',
                  message_ids=[message['message_id'] for message in messages],
                  directory_durability='DEGRADED' if os.name == 'nt' else 'FSYNC')
    if not messages:
        return result
    outbox = safe(outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    with _writer_lock(outbox / '.atlas-outbox.lock'):
        removed = False
        for candidate in outbox.glob('.atlas-outbox-pending-*'):
            if TEMP_NAME.fullmatch(candidate.name) and safe(candidate).is_file():
                candidate.unlink()
                removed = True
        if removed:
            sync_directory(outbox)
        pending = []
        for message in messages:
            path = outbox / (message['message_id'] + '.json')
            raw = (canonical(message) + '\n').encode('utf-8')
            if not _check_existing(path, raw):
                pending.append((path, raw))
        for path, raw in pending:
            _publish(path, raw)
    return result


def _deny_socket(event, _args):
    if event.startswith('socket.'):
        raise RuntimeError('OUTBOX_NETWORK_DENIED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal', type=Path, help='Read-only Paper position journal')
    parser.add_argument('--summary', type=Path, help='Read-only sealed Paper run report')
    args = parser.parse_args()
    if args.journal is None and args.summary is None:
        parser.error('provide --journal or --summary')
    sys.addaudithook(_deny_socket)
    outbox = _owner_path(OUTBOX, output=True)
    events = read_journal(_owner_path(args.journal)) if args.journal is not None else ()
    summary = read_summary(_owner_path(args.summary)) if args.summary is not None else None
    print(canonical(render_outbox(outbox, events=events, summary=summary)))


if __name__ == '__main__':
    main()
