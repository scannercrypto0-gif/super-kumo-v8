"""Read-only reconciliation for an independently pinned, verified census receipt.

The receipt binds a minute and cutoff to verified source projections. A null
projection attests absence in that source's census as of the cutoff. The
caller must obtain the pin from its evidence verifier. Hash equality alone
establishes neither provenance nor completeness.
"""

from types import MappingProxyType

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need, seal
from tools.realtime_market_feed.atlas_integration import (
    build_registry_proposal,
    reconcile_daily_bar,
)

DAY_MS = 86_400_000
MINUTE_MS = 60_000
DAILY_RECONCILIATION_POLICY_V1 = MappingProxyType({
    'id': 'DAILY_RECONCILIATION_POLICY_V1',
    'deadline_basis': 'UTC_DAY_END_EXCLUSIVE',
    'deadline_offset_ms': DAY_MS,
    'availability_basis': 'MAX_VERIFIED_SOURCE_AVAILABILITY',
    'purpose': 'REPORTING_DESIGN_ONLY_NO_SLA_LATENCY_LIMIT_QUALIFICATION_OR_GATE',
})
POLICY_SHA256 = seal(canonical(dict(DAILY_RECONCILIATION_POLICY_V1)))
_RECEIPT_FIELDS = {
    'schema', 'symbol', 'open_ms', 'evaluation_cutoff_ms',
    'realtime_row', 'daily_row', 'availability_clock_verified',
}
_LINEAGE_REFUSALS = {
    'DAILY_QUERY_CONTEXT_REQUIRED', 'DAILY_QUERY_CONTEXT_INVALID',
    'DAILY_NATIVE_READBACK_MISMATCH', 'DAILY_QUERY_ROW_NOT_BOUND',
    'DAILY_QUERY_WINDOW_MISMATCH', 'DAILY_REGISTRY_COVERAGE_MISMATCH',
    'DAILY_REGISTRY_GAP', 'DAILY_REGISTRY_AS_OF_TOO_OLD',
    'DAILY_REGISTRY_CONFLICTS_PRESENT', 'DAILY_ARCHIVE_RECEIPT_NOT_BOUND',
    'REGISTRY_SNAPSHOT_REQUIRED', 'REGISTRY_SNAPSHOT_INVALID',
    'REGISTRY_SNAPSHOT_INCOMPLETE', 'NATIVE_WAREHOUSE_ROOT_REQUIRED',
}


def _evaluate(receipt, symbol, opened, cutoff, deadline, daily_context, warehouse_root):
    if receipt is None:
        return 'UNVERIFIED', 'UNKNOWN', 'MISSING_CENSUS_RECEIPT', None, None
    need(type(receipt) is dict and set(receipt) == _RECEIPT_FIELDS
         and receipt['schema'] == 'aql.daily-reconciliation-census-receipt.v1'
         and receipt['symbol'] == symbol and type(receipt['open_ms']) is int
         and receipt['open_ms'] == opened and type(receipt['evaluation_cutoff_ms']) is int
         and receipt['evaluation_cutoff_ms'] == cutoff
         and type(receipt['availability_clock_verified']) is bool,
         'RECONCILIATION_RECEIPT_SCOPE')
    realtime, daily = receipt['realtime_row'], receipt['daily_row']
    for row in (realtime, daily):
        if row is None:
            continue
        if (type(row) is not dict or row.get('symbol') != symbol
                or row.get('interval') != '1m' or row.get('open_ms') != opened
                or type(row.get('available_at_ms')) is not int):
            return 'UNVERIFIED', 'UNKNOWN', 'PROJECTED_ROW_SCOPE_OR_TIME_INVALID', None, None
        need(row['available_at_ms'] <= cutoff, 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')

    reconciliation = proposal = None
    if realtime is not None or daily is not None:
        try:
            reconciliation = reconcile_daily_bar(realtime, daily)
        except ValueError as exc:
            if str(exc) != 'PROJECTED_ROW_INVALID':
                raise
            return 'UNVERIFIED', 'UNKNOWN', str(exc), None, None

    if daily is not None:
        if type(daily_context) is dict:
            snapshot = daily_context.get('registry')
            as_of = snapshot.get('as_of_ms') if type(snapshot) is dict else None
            query_cutoff = daily_context.get('cutoff_ms')
            if (daily_context.get('requested_window') != [opened, opened + MINUTE_MS]
                    or daily_context.get('bars') != [daily]):
                return 'UNVERIFIED', 'UNKNOWN', 'RECONCILIATION_CONTEXT_SCOPE', reconciliation, None
            need(type(query_cutoff) is not int or query_cutoff <= cutoff,
                 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')
            need(type(as_of) is not int or as_of <= cutoff,
                 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')
        try:
            proposal = build_registry_proposal(reconciliation, daily_context,
                                               warehouse_root=warehouse_root)
        except ValueError as exc:
            if str(exc) not in _LINEAGE_REFUSALS:
                raise
            return 'UNVERIFIED', 'UNKNOWN', str(exc), reconciliation, None

    if realtime is None or daily is None:
        if not receipt['availability_clock_verified']:
            return 'UNVERIFIED', 'UNKNOWN', 'CENSUS_CUTOFF_CLOCK_UNVERIFIED', reconciliation, proposal
        if cutoff <= deadline:
            return 'UNVERIFIED', 'UNKNOWN', 'DEADLINE_NOT_PASSED', reconciliation, proposal
        return 'MISSING', 'UNKNOWN', 'PINNED_CENSUS_ABSENCE', reconciliation, proposal

    status = {'MATCH_IDEMPOTENT': 'MATCH', 'CONFLICT': 'CONFLICT'}[reconciliation['status']]
    if not receipt['availability_clock_verified']:
        return status, 'UNKNOWN', 'AVAILABILITY_CLOCK_UNVERIFIED', reconciliation, proposal
    available = max(realtime['available_at_ms'], daily['available_at_ms'])
    timeliness = 'ON_TIME' if available <= deadline else 'LATE'
    return status, timeliness, 'VERIFIED_COMPARISON', reconciliation, proposal


def summarize_minute(*, symbol, open_ms, evaluation_cutoff_ms, policy_sha256,
                     receipt=None, receipt_sha256=None, daily_context=None, warehouse_root=None):
    """Seal one deterministic report, leaving publication to the caller."""
    need(policy_sha256 == POLICY_SHA256, 'RECONCILIATION_POLICY_PIN_MISMATCH')
    need(type(symbol) is str and symbol.isascii() and symbol.isalnum() and symbol == symbol.upper()
         and type(open_ms) is int and 0 <= open_ms and open_ms % MINUTE_MS == 0
         and open_ms + MINUTE_MS <= HOLDOUT_START_MS, 'RECONCILIATION_HOLDOUT_OR_SCOPE')
    need(type(evaluation_cutoff_ms) is int and evaluation_cutoff_ms >= open_ms + MINUTE_MS,
         'RECONCILIATION_CUTOFF_INVALID')
    need((receipt is None and receipt_sha256 is None)
         or (type(receipt_sha256) is str and receipt is not None
             and seal(canonical(receipt)) == receipt_sha256), 'RECONCILIATION_RECEIPT_PIN_MISMATCH')
    day_end = (open_ms // DAY_MS + 1) * DAY_MS
    deadline = day_end + DAILY_RECONCILIATION_POLICY_V1['deadline_offset_ms']
    integrity, timeliness, reason, reconciliation, proposal = _evaluate(
        receipt, symbol, open_ms, evaluation_cutoff_ms, deadline, daily_context, warehouse_root)
    body = dict(schema='aql.daily-reconciliation-summary.v1', symbol=symbol, open_ms=open_ms,
                evaluation_cutoff_ms=evaluation_cutoff_ms, utc_day_end_exclusive_ms=day_end,
                deadline_ms=deadline, policy=dict(DAILY_RECONCILIATION_POLICY_V1),
                policy_sha256=policy_sha256, receipt_sha256=receipt_sha256, integrity=integrity,
                timeliness=timeliness, reason=reason, integrity_accepted=integrity == 'MATCH',
                reconciliation=reconciliation, registry_proposal=proposal,
                orders=0, trading_authority='NONE')
    return dict(body, summary_sha256=seal(canonical(body)))
