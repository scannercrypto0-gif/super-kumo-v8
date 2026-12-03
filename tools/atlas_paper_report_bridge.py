"""Read-only reconciliation of a sealed Paper report with its durable journal."""

from dataclasses import asdict
import hashlib

from aql.observation.contracts import digest
from aql.observation.position_journal import DurablePositionJournal
from aql.paper_sim.contracts import need, sha
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_paper_runner import MAX_BARS, SOURCE, STEP
from tools.realtime_market_feed.native_consumers import _safe_generated_path

MAX_JOURNAL_BYTES = 32 * 1024 * 1024


def _journal_pin(path):
    path = _safe_generated_path(path, generated=False)
    need(path.name == 'btc-paper-position-events.jsonl' and path.is_file(),
         'REPORT_JOURNAL_PATH')
    with path.open('rb') as stream:
        raw = stream.read(MAX_JOURNAL_BYTES + 1)
    need(0 < len(raw) <= MAX_JOURNAL_BYTES, 'REPORT_JOURNAL_BOUND')
    return hashlib.sha256(raw).hexdigest()


def reconcile(report, journal_path, *, expected_report_sha256):
    """Return evidence of journal readback agreement, not an authority receipt."""
    need(type(report) is dict and sha(expected_report_sha256)
         and report.get('report_sha256') == expected_report_sha256
         and digest({key: value for key, value in report.items()
                     if key != 'report_sha256'}) == expected_report_sha256,
         'REPORT_EXTERNAL_PIN')
    need(report.get('status') == 'RETROSPECTIVE_PAPER_MODEL_ONLY'
         and report.get('source_class') == 'RETROSPECTIVE_NON_PIT'
         and type(report.get('orders')) is int and report['orders'] == 0
         and report.get('trading_authority') == 'NONE', 'REPORT_SCOPE')
    start = report.get('start_ms')
    end = report.get('end_exclusive_ms')
    events = report.get('events')
    need(type(start) is int and type(end) is int and 0 <= start < end <= HOLDOUT_START_MS
         and start % STEP == end % STEP == 0
         and 0 < (end - start) // STEP <= MAX_BARS
         and type(report.get('bar_count')) is int and report['bar_count'] == (end - start) // STEP,
         'REPORT_HOLDOUT_OR_WINDOW')
    need(type(events) is list and 0 < len(events) <= 2 * MAX_BARS,
         'REPORT_EVENT_CENSUS')
    before = _journal_pin(journal_path)
    native = list(DurablePositionJournal(journal_path).ledger.events.values())
    need(before == _journal_pin(journal_path), 'REPORT_JOURNAL_CHANGED')
    need(all(event.source == SOURCE and start <= event.event_ms <= event.received_ms < end
             for event in native), 'REPORT_JOURNAL_EVENT_SCOPE')
    need(events == [asdict(event) for event in native], 'REPORT_DURABLE_EVENT_MISMATCH')
    receipt = dict(schema='aql.paper.report-readback.v1',
                   status='DURABLE_REPORT_RECONCILED', report_sha256=expected_report_sha256,
                   journal_sha256=before, event_count=len(native),
                   source_class='RETROSPECTIVE_NON_PIT',
                   orders=0, trading_authority='NONE')
    return dict(receipt, receipt_sha256=digest(receipt))
