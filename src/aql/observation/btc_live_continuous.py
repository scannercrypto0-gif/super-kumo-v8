"""Independent transport, clock and segment lifecycles for a pinned live run."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from aql.observation.btc_live_clock import CADENCE_NS, Measurement, ObservationClock
from aql.holdout import HOLDOUT_START_MS
from aql.observation.btc_live_layout import CATEGORIES, paths_for
from aql.observation.btc_live_retention import (
    _interrupted_files, _segment_inventory, backup_segment, restart_manifest,
)
from aql.observation.btc_live_segment import (
    MAX_MESSAGES, MAX_MESSAGE_BYTES, MAX_SEGMENT_BYTES, _create, _decode, write_segment,
)
from aql.observation.btc_live_transport import iter_capture_frames
from aql.warehouse.storage import canonical, need, seal


def _replay(root, prior):
    continuity = {'trades': {}, 'candles': {}}
    artifacts = _segment_inventory(root)
    for segment, pin in prior.items():
        if 'manifest_sha256' not in pin:
            continue
        spool = artifacts[segment]['.capture.ndjson']
        with spool.open('rb') as handle:
            for line in handle:
                text = json.loads(line)['text']
                event, candle = _decode(text)
                if 'aggregate_id' in event:
                    key = event['aggregate_id']
                    digest = seal(canonical(json.loads(text)['data']))
                    need(continuity['trades'].setdefault(key, digest) == digest,
                         'LIVE_CONFLICTING_AGGREGATE_ID')
                if candle:
                    key = candle['open_ms']
                    need(continuity['candles'].setdefault(key, candle) == candle,
                         'LIVE_CONFLICTING_FINAL_CANDLE')
    return continuity


def collect_stream(root, *, history_root, prior_segments, prior_segments_pin, plan, plan_pin,
                   measure, connect, utc_ns, monotonic_ns, sleep, stop):
    need(type(plan) is dict and (set(plan) - {'backup_root', 'dated_layout'}) == {'run_id', 'run_duration_ns', 'segment_duration_ns'}
         and type(plan.get('dated_layout', False)) is bool
         and seal(canonical(plan)) == plan_pin
         and type(plan['run_id']) is str and bool(plan['run_id'])
         and all(type(plan[key]) is int for key in ('run_duration_ns', 'segment_duration_ns'))
         and 0 < plan['segment_duration_ns'] <= plan['run_duration_ns'], 'LIVE_RUN_PLAN')
    root, history_root = Path(root), Path(history_root)
    scopes = [root, history_root]
    if 'backup_root' in plan:
        backup = Path(plan['backup_root'])
        scopes.append(backup)
    else:
        backup = None
    need(all(path.is_absolute() and '..' not in path.parts for path in scopes)
         and all(not left.is_relative_to(right) and not right.is_relative_to(left)
                 for i, left in enumerate(scopes) for right in scopes[i + 1:]), 'LIVE_ROOT_OVERLAP')
    started_utc = datetime.now(timezone.utc).isoformat()
    restart_manifest(root, run_id=plan['run_id'], prior_segments=prior_segments,
                     prior_segments_pin=prior_segments_pin, started_utc=started_utc)
    need(all(type(pin) is dict for pin in prior_segments.values()), 'LIVE_FULL_INVENTORY_REQUIRED')
    continuity = _replay(root, prior_segments)
    current = dict(prior_segments)
    session = uuid4().hex
    clock = ObservationClock()
    deadline = monotonic_ns() + plan['run_duration_ns']
    log, log_size = None, 0

    def expired():
        return stop() or monotonic_ns() >= deadline

    def record(kind, value):
        nonlocal log_size
        line = canonical(dict(event=kind, value=value, utc_ns=utc_ns(),
                              monotonic_ns=monotonic_ns())) + b'\n'
        log_size += len(line)
        need(log_size <= 1024 * 1024, 'LIVE_TRANSPORT_LOG_LIMIT')
        log.write(line)
        log.flush()
        os.fsync(log.fileno())

    def tick():
        sample = clock.measurement
        if sample is None or monotonic_ns() - sample.monotonic_ns >= CADENCE_NS - 5_000_000_000:
            try:
                evidence = measure(session)
                need(evidence['synchronized'] is True, 'INVALID CLOCK')
                clock.check_measurement(Measurement(**evidence['measurement']))
            except (OSError, ValueError, KeyError, TypeError):
                record('INVALID_CLOCK', {'unverified_since_utc_ns': sample.utc_ns if sample else None})
                raise
            record('CLOCK_MEASURED', evidence)

    def inventory_fields(paths, key):
        files = {suffix: path for suffix, path in paths.items() if path.is_file()}
        fields = {key: _interrupted_files(files)}
        if plan.get('dated_layout'):
            fields['locations'] = {suffix: path.relative_to(root).as_posix() for suffix, path in files.items()}
        return fields

    def retain_stop(path, segment, segment_started, error):
        try:
            detail = str(error)
            reason = detail if re.fullmatch(r'(?:LIVE_[A-Z0-9_]+|INVALID CLOCK)', detail) else type(error).__name__
            _create(path, canonical(dict(
                schema='aql.btc-live-stop.v1', status='STOP', reason=reason, segment_id=segment,
                run_id=plan['run_id'], started_utc_ns=segment_started, ended_utc_ns=utc_ns())))
        except OSError:
            pass

    with closing(iter_capture_frames(connect, monotonic=lambda: monotonic_ns() / 1_000_000_000,
                                     sleep=sleep, stop=expired, record=record, tick=tick)) as frames:
        pending = None
        exhausted = False
        while not exhausted and (pending is not None or not expired()):
            segment = uuid4().hex
            segment_started = utc_ns()
            paths = (paths_for(root, segment, utc_ns=segment_started) if plan.get('dated_layout')
                     else {suffix: root / (segment + suffix) for suffix in CATEGORIES})
            segment_deadline = monotonic_ns() + plan['segment_duration_ns']
            log_size = 0
            with paths['.transport.ndjson'].open('xb') as log:
                def take():
                    nonlocal pending, exhausted
                    count = size = 0
                    while True:
                        if pending is None:
                            try:
                                text = next(frames)
                            except StopIteration:
                                exhausted = True
                                break
                            now = utc_ns()
                            pending = dict(text=text, session=session, local_receive_utc=now,
                                           local_receive_monotonic=monotonic_ns(), processing_time_utc=utc_ns())
                        size_next = len(canonical(pending)) + 1
                        need(len(pending['text'].encode('utf-8')) <= MAX_MESSAGE_BYTES,
                             'LIVE_MESSAGE_SIZE')
                        if count and (size + size_next > MAX_SEGMENT_BYTES or count == MAX_MESSAGES
                                      or monotonic_ns() >= segment_deadline):
                            break
                        row, pending = pending, None
                        count += 1
                        size += size_next
                        yield row

                try:
                    if pending is None:
                        tick()
                    result = write_segment(root, segment, take(), clock, history_root=history_root,
                                           continuity=continuity, artifact_paths=paths)
                except (Exception, KeyboardInterrupt) as error:
                    if isinstance(error, ValueError) and str(error) == 'LIVE_EMPTY_SEGMENT' and exhausted:
                        current[segment] = inventory_fields(paths, 'interrupted_files')
                        break
                    retain_stop(paths['.stop.json'], segment, segment_started, error)
                    raise
            try:
                if plan.get('dated_layout'):
                    _create(paths['.indicators.json'], canonical(result['indicators']))
                    _create(paths['.gaps.json'], canonical(result['gaps']))
                run_evidence = dict(schema='aql.research-run-manifest.v1', run_type='LIVE_OBSERVATION',
                                    run_id=plan['run_id'], started_utc_ns=segment_started, ended_utc_ns=utc_ns(),
                                    collector='aql.btc_live_continuous.v1',
                                    collector_code_sha256=seal(Path(__file__).read_bytes()),
                                    configuration_sha256=plan_pin, clock_session=session,
                                    holdout_start_ms=HOLDOUT_START_MS,
                                    plan_sha256=plan_pin, segment_sha256=seal(canonical(result)),
                                    records=result['raw_records'], gaps=result['gaps'], status='RETAINED',
                                    transport_sha256=seal(paths['.transport.ndjson'].read_bytes()),
                                    limitations=['RETROSPECTIVE_PIT_NOT_ATTESTED', 'GAP_RECOVERY_NOT_ATTESTED'],
                                    completion_status='NOT_ATTESTED', orders=0, trading_authority='NONE')
                _create(paths['.run.json'], canonical(run_evidence))
                current[segment] = dict(manifest_sha256=run_evidence['segment_sha256'],
                                        **inventory_fields(paths, 'files'))
                if backup is not None:
                    backup_segment(root, backup, segment, manifest_pin=current[segment]['manifest_sha256'],
                                   inventory_record=current[segment])
            except (Exception, KeyboardInterrupt) as error:
                retain_stop(paths['.stop.json'], segment, segment_started, error)
                raise
    return current
