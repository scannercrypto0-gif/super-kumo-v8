"""Independent transport, clock and segment lifecycles for a pinned live run."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from aql.observation.btc_live_clock import CADENCE_NS, InvalidClock, Measurement, ObservationClock
from aql.holdout import HOLDOUT_START_MS
from aql.observation.btc_live_layout import CATEGORIES, paths_for
from aql.observation.btc_live_retention import (
    _interrupted_files, _segment_inventory, backup_segment, restart_manifest,
)
from aql.observation.btc_live_segment import (
    MAX_MESSAGES, MAX_MESSAGE_BYTES, MAX_SEGMENT_BYTES, MAX_CONTINUITY_TRADES, MAX_CONTINUITY_CANDLES, MAX_CONTINUITY_WORK,
    _create, _decode, retain_identity, write_segment,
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
                continuity['work'] = continuity.get('work', 0) + 1
                need(continuity['work'] <= MAX_CONTINUITY_WORK, 'LIVE_CONTINUITY_WORK_LIMIT')
                text = json.loads(line)['text']
                event, candle = _decode(text)
                if 'aggregate_id' in event:
                    key = event['aggregate_id']
                    digest = seal(canonical(json.loads(text)['data']))
                    retain_identity(continuity['trades'], key, digest, limit=MAX_CONTINUITY_TRADES,
                                    conflict='LIVE_CONFLICTING_AGGREGATE_ID')
                if candle:
                    key = candle['open_ms']
                    retain_identity(continuity['candles'], key, candle, limit=MAX_CONTINUITY_CANDLES,
                                    conflict='LIVE_CONFLICTING_FINAL_CANDLE')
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
    run_started_utc_ns = utc_ns()
    run_started_mono_ns = monotonic_ns()
    started_utc = datetime.fromtimestamp(run_started_utc_ns // 1_000_000_000, timezone.utc).isoformat()
    restart_manifest(root, run_id=plan['run_id'], prior_segments=prior_segments,
                     prior_segments_pin=prior_segments_pin, started_utc=started_utc)
    need(all(type(pin) is dict for pin in prior_segments.values()), 'LIVE_FULL_INVENTORY_REQUIRED')
    continuity = _replay(root, prior_segments)
    current = dict(prior_segments)
    session = uuid4().hex
    clock = ObservationClock()
    deadline = run_started_mono_ns + plan['run_duration_ns']
    run_segments, summaries, backups = [], {}, {}
    final_indicator = None
    count_fields = ('raw_records', 'normalized_records', 'duplicate_records', 'late_records')
    stop_reason = None
    latest_gap_log = None
    clock_failure_logged = False
    log, log_size = None, 0

    def expired():
        nonlocal stop_reason
        if stop():
            stop_reason = 'CALLER_STOP'
        elif monotonic_ns() >= deadline:
            stop_reason = 'PLAN_DURATION_REACHED'
        return stop_reason is not None

    def record(kind, value):
        nonlocal log_size, stop_reason, clock_failure_logged
        if kind == 'GRACEFUL_CLOSE_COVERAGE_UNVERIFIED':
            stop_reason = 'TRANSPORT_NORMAL_CLOSE'
        line = canonical(dict(event=kind, value=value, utc_ns=utc_ns(),
                              monotonic_ns=monotonic_ns())) + b'\n'
        log_size += len(line)
        need(log_size <= 1024 * 1024, 'LIVE_TRANSPORT_LOG_LIMIT')
        if kind == 'INVALID_CLOCK':
            clock_failure_logged = True
        log.write(line)
        log.flush()
        os.fsync(log.fileno())

    def transport_scope(opens, candle_gaps):
        nonlocal latest_gap_log
        raw = paths['.transport.ndjson'].read_bytes()
        rows = [json.loads(line) for line in raw.splitlines()]
        kinds = {'DISCONNECTED_GAP_OPEN', 'RECONNECTED_GAP_UNRESOLVED',
                 'ROTATION_COVERAGE_UNVERIFIED', 'GRACEFUL_CLOSE_COVERAGE_UNVERIFIED'}
        log_pin = seal(raw)
        gaps = [row for row in rows if row['event'] in kinds]
        previous = latest_gap_log
        if gaps:
            latest_gap_log = log_pin
        return dict(
            log_sha256=log_pin, transport_gap_records=gaps, prior_transport_gap_log_sha256=previous,
            trade_activity_coverage='NOT_ATTESTED',
            indicator_scope=dict(requires='SOURCE_CONFIRMED_FINAL_KLINES_ONLY',
                                 final_candle_opens_ms=opens, reset_ranges=candle_gaps,
                                 trade_activity_used=False))

    def tick():
        sample = clock.measurement
        if sample is None or monotonic_ns() - sample.monotonic_ns >= CADENCE_NS - 5_000_000_000:
            try:
                evidence = measure(session)
                need(evidence['synchronized'] is True, 'INVALID CLOCK')
                clock.check_measurement(Measurement(**evidence['measurement']))
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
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

    def terminal(state, reason):
        segment_inventory = _segment_inventory(root)
        segments = {}
        for identity in run_segments:
            artifacts = segment_inventory.get(identity, {})
            recorded = _interrupted_files(artifacts)
            if not recorded:
                continue
            transport = artifacts.get('.transport.ndjson')
            log_rows = []
            log_unverified = False
            if transport is not None:
                for line in transport.read_bytes().splitlines():
                    try:
                        row = json.loads(line)
                        need(isinstance(row, dict) and type(row.get('event')) is str, 'LIVE_LOG_UNVERIFIED')
                        log_rows.append(row)
                    except (ValueError, TypeError):
                        log_unverified = True
            gap_counts = Counter(row['event'] for row in log_rows if row['event'] in (
                'DISCONNECTED_GAP_OPEN', 'RECONNECTED_GAP_UNRESOLVED', 'ROTATION_COVERAGE_UNVERIFIED',
                'GRACEFUL_CLOSE_COVERAGE_UNVERIFIED', 'INVALID_CLOCK'))
            segments[identity] = dict(files=recorded,
                                      locations={key: path.relative_to(root).as_posix()
                                                 for key, path in artifacts.items()},
                                      finalized=identity in current and 'manifest_sha256' in current[identity]
                                      and '.stop.json' not in artifacts,
                                      backed_up_inventory_sha256=backups.get(identity),
                                      transport_clock_gaps=dict(counts=dict(gap_counts),
                                                                log_sha256=recorded.get('.transport.ndjson'),
                                                                incomplete=log_unverified),
                                      candle_gaps=summaries.get(identity, {}).get('candle_gaps'))
        totals = {key: sum(summary[key] for summary in summaries.values()) for key in count_fields}
        ended = utc_ns()
        evidence = dict(schema='aql.research-run-manifest.v1', run_type='LIVE_OBSERVATION',
                        run_id=plan['run_id'], clock_session=session, status=state, stop_reason=reason,
                        started_utc_ns=run_started_utc_ns, ended_utc_ns=ended,
                        elapsed_monotonic_ns=monotonic_ns() - run_started_mono_ns,
                        plan_sha256=plan_pin, prior_inventory_sha256=prior_segments_pin,
                        segments=segments, observation_counts=totals, counts_scope='FINALIZED_SEGMENTS_ONLY',
                        final_indicator_state=final_indicator, completion_status='NOT_ATTESTED',
                        strategy='NOT_APPLICABLE', trades='NOT_APPLICABLE', performance='NOT_APPLICABLE',
                        holdout_start_ms=HOLDOUT_START_MS, orders=0, trading_authority='NONE')
        target = (paths_for(root, session, utc_ns=run_started_utc_ns)['.terminal.json']
                  if plan.get('dated_layout') else root / f'{session}.terminal.json')
        raw = canonical(evidence)
        need(session not in current, 'LIVE_RUN_TERMINAL_SCOPE')
        _create(target, raw)
        current[session] = dict(terminal_sha256=seal(raw), location=target.relative_to(root).as_posix())
        if backup is not None:
            target_backup = (paths_for(backup, session, utc_ns=run_started_utc_ns)['.terminal.json']
                             if plan.get('dated_layout') else backup / target.name)
            _create(target_backup, raw)
            need(target_backup.read_bytes() == raw, 'LIVE_TERMINAL_BACKUP_READBACK')

    try:
        with closing(iter_capture_frames(connect, monotonic=lambda: monotonic_ns() / 1_000_000_000,
                                         sleep=sleep, stop=expired, record=record, tick=tick)) as frames:
            pending = None
            exhausted = False
            while not exhausted and (pending is not None or not expired()):
                segment = uuid4().hex
                run_segments.append(segment)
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
                                               continuity=continuity, artifact_paths=paths, transport_scope=transport_scope)
                    except (Exception, KeyboardInterrupt) as error:
                        if isinstance(error, ValueError) and str(error) == 'LIVE_EMPTY_SEGMENT' and exhausted:
                            current[segment] = inventory_fields(paths, 'interrupted_files')
                            break
                        if isinstance(error, InvalidClock) and not clock_failure_logged:
                            try:
                                sample = clock.measurement
                                record('INVALID_CLOCK', {'unverified_since_utc_ns': sample.utc_ns if sample else None})
                            except (ValueError, OSError):
                                pass
                        retain_stop(paths['.stop.json'], segment, segment_started, error)
                        raise
                try:
                    if plan.get('dated_layout'):
                        _create(paths['.indicators.json'], canonical(result['indicators']))
                        _create(paths['.gaps.json'], canonical(dict(candle_gaps=result['gaps'], transport=result['transport_effects'])))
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
                    summaries[segment] = {key: result[key] for key in count_fields}
                    summaries[segment]['candle_gaps'] = dict(
                        count=len(result['gaps']), sha256=seal(canonical(result['gaps'])))
                    if result['indicators']:
                        final_indicator = result['indicators'][-1]
                    if backup is not None:
                        backup_segment(root, backup, segment, manifest_pin=current[segment]['manifest_sha256'],
                                       inventory_record=current[segment])
                        backups[segment] = seal(canonical(current[segment]))
                except (Exception, KeyboardInterrupt) as error:
                    retain_stop(paths['.stop.json'], segment, segment_started, error)
                    raise
    except (Exception, KeyboardInterrupt) as error:
        try:
            detail = str(error)
            reason = detail if re.fullmatch(r'(?:LIVE_[A-Z0-9_]+|INVALID CLOCK)', detail) else type(error).__name__
            terminal('STOP', reason)
        except (ValueError, OSError):
            pass  # Preserve original failure and any already retained artifacts.
        raise
    terminal('ENDED', stop_reason or 'TRANSPORT_ENDED')
    return current
