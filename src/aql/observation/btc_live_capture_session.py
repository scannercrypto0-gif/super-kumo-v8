"""Bounded collector session with verified restart and create-only receipts."""

from contextlib import closing
import os
from pathlib import Path

from aql.holdout import HOLDOUT_START_MS
from aql.observation.btc_live_clock import CADENCE_NS, InvalidClock, Measurement, ObservationClock
from aql.observation.btc_live_retention import restart_manifest
from aql.observation.btc_live_segment import ENDPOINT, SEGMENT_ID, _create, _safe_root, write_segment
from aql.observation.btc_live_transport import iter_capture_frames
from aql.warehouse.storage import canonical, need, seal

SESSION_LIMIT_NS = CADENCE_NS - 10_000_000_000
LOG_LIMIT = 1024 * 1024


def capture_session(root, *, history_root, run_id, segment_id, clock_record, clock_record_pin,
                    approved_clock_source, prior_segments, prior_segments_pin, started_utc,
                    connect, utc_ns, monotonic_ns, sleep, stop, attempt_history=None):
    """Resume into a fresh bounded segment from independently pinned clock evidence.

    The caller obtains and authenticates the clock record out of band. The
    measurement digest must come from that independent authority.
    """
    candidate, history = Path(root), Path(history_root)
    need(candidate.is_absolute() and history.is_absolute()
         and '..' not in candidate.parts and '..' not in history.parts
         and not candidate.is_relative_to(history) and not history.is_relative_to(candidate),
         'LIVE_WAREHOUSE_OVERLAP')
    root = _safe_root(candidate)
    need(type(segment_id) is str and SEGMENT_ID.fullmatch(segment_id)
         and segment_id not in prior_segments, 'LIVE_SEGMENT_ID')
    need(type(clock_record) is dict and seal(canonical(clock_record)) == clock_record_pin
         and set(clock_record) == {'source', 'synchronized', 'measurement'}
         and type(approved_clock_source) is str and bool(approved_clock_source)
         and clock_record['source'] == approved_clock_source
         and clock_record['synchronized'] is True, 'INVALID CLOCK')
    clock = ObservationClock()
    sample = Measurement(**clock_record['measurement'])
    clock.check_measurement(sample)
    clock.check_receipt(session=sample.session, utc_ns=utc_ns(), monotonic_ns=monotonic_ns())
    resumed = restart_manifest(root, run_id=run_id, prior_segments=prior_segments,
                               prior_segments_pin=prior_segments_pin, started_utc=started_utc)
    prefix = root / segment_id
    _create(prefix.with_suffix('.clock.json'), canonical(clock_record))
    gaps = 0
    log_size = 0

    with prefix.with_suffix('.transport.ndjson').open('xb') as log:
        def record(event, value):
            nonlocal log_size, gaps
            raw = canonical(dict(event=event, value=value, utc_ns=utc_ns(),
                                 monotonic_ns=monotonic_ns())) + b'\n'
            log_size += len(raw)
            need(log_size <= LOG_LIMIT, 'LIVE_TRANSPORT_LOG_LIMIT')
            log.write(raw)
            log.flush()
            os.fsync(log.fileno())
            gaps += event in ('DISCONNECTED_GAP_OPEN', 'ROTATION_COVERAGE_UNVERIFIED')

        def expired():
            return stop() or monotonic_ns() - sample.monotonic_ns >= SESSION_LIMIT_NS

        def messages(frames):
            for payload in frames:
                received, monotonic = utc_ns(), monotonic_ns()
                yield dict(text=payload, session=sample.session, local_receive_utc=received,
                           local_receive_monotonic=monotonic, processing_time_utc=utc_ns())

        with closing(iter_capture_frames(connect, monotonic=lambda: monotonic_ns() / 1_000_000_000,
                                         sleep=sleep, stop=expired, record=record,
                                         attempt_history=attempt_history)) as frames:
            try:
                segment = write_segment(root, segment_id, messages(frames), clock, history_root=history)
            except InvalidClock:
                record('INVALID_CLOCK', {'unverified_since_utc_ns': sample.utc_ns})
                raise
    manifest = dict(resumed, status='OBSERVATION_RETAINED', completion_status='NOT_ATTESTED',
                    source=ENDPOINT, holdout_start_ms=HOLDOUT_START_MS, orders=0,
                    trading_authority='NONE', segment_sha256=seal(canonical(segment)),
                    clock_record_sha256=clock_record_pin, unresolved_transport_gaps=gaps,
                    transport_sha256=seal(prefix.with_suffix('.transport.ndjson').read_bytes()))
    _create(prefix.with_suffix('.run.json'), canonical(manifest))
    return manifest
