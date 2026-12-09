"""Read-only reconciliation of caller-pinned projections.

A receipt pin identifies bytes. V1 has no independent verifier for per-source
absence or availability clocks. MISSING is unreachable and timeliness remains
UNKNOWN pending independently bound evidence. The legacy clock flag is accepted
as receipt data only.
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
_UNAVAILABLE_EVIDENCE = {
    'DAILY_QUERY_CONTEXT_REQUIRED',
    'NATIVE_WAREHOUSE_ROOT_REQUIRED',
}


def _evaluate(receipt, symbol, opened, cutoff, daily_context, warehouse_root):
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
        need(type(row) is dict and row.get('symbol') == symbol
             and row.get('interval') == '1m' and row.get('open_ms') == opened
             and type(row.get('available_at_ms')) is int,
             'PROJECTED_ROW_SCOPE_OR_TIME_INVALID')
        need(row['available_at_ms'] <= cutoff, 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')

    reconciliation = proposal = None
    if realtime is not None or daily is not None:
        reconciliation = reconcile_daily_bar(realtime, daily)

    if daily is not None:
        if daily_context is None:
            return 'UNVERIFIED', 'UNKNOWN', 'DAILY_QUERY_CONTEXT_REQUIRED', reconciliation, None
        if type(daily_context) is dict:
            snapshot = daily_context.get('registry')
            as_of = snapshot.get('as_of_ms') if type(snapshot) is dict else None
            query_cutoff = daily_context.get('cutoff_ms')
            need(daily_context.get('requested_window') == [opened, opened + MINUTE_MS]
                 and daily_context.get('bars') == [daily], 'RECONCILIATION_CONTEXT_SCOPE')
            need(type(query_cutoff) is not int or query_cutoff <= cutoff,
                 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')
            need(type(as_of) is not int or as_of <= cutoff,
                 'RECONCILIATION_EVIDENCE_AFTER_CUTOFF')
        try:
            proposal = build_registry_proposal(reconciliation, daily_context,
                                               warehouse_root=warehouse_root)
        except ValueError as exc:
            reason = str(exc)
            if reason == 'DAILY_REGISTRY_CONFLICTS_PRESENT':
                return 'CONFLICT', 'UNKNOWN', reason, reconciliation, None
            if reason not in _UNAVAILABLE_EVIDENCE:
                raise
            return 'UNVERIFIED', 'UNKNOWN', reason, reconciliation, None

    if realtime is None or daily is None:
        return ('UNVERIFIED', 'UNKNOWN', 'INDEPENDENT_ABSENCE_PROOF_REQUIRED',
                reconciliation, proposal)

    status = {'MATCH_IDEMPOTENT': 'MATCH', 'CONFLICT': 'CONFLICT'}[reconciliation['status']]
    return status, 'UNKNOWN', 'AVAILABILITY_CLOCK_UNVERIFIED', reconciliation, proposal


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
        receipt, symbol, open_ms, evaluation_cutoff_ms, daily_context, warehouse_root)
    body = dict(schema='aql.daily-reconciliation-summary.v1', symbol=symbol, open_ms=open_ms,
                evaluation_cutoff_ms=evaluation_cutoff_ms, utc_day_end_exclusive_ms=day_end,
                deadline_ms=deadline, policy=dict(DAILY_RECONCILIATION_POLICY_V1),
                policy_sha256=policy_sha256, receipt_sha256=receipt_sha256, integrity=integrity,
                timeliness=timeliness, reason=reason, integrity_accepted=integrity == 'MATCH',
                reconciliation=reconciliation, registry_proposal=proposal,
                orders=0, trading_authority='NONE')
    return dict(body, summary_sha256=seal(canonical(body)))
