"""Read-only coverage for a caller-pinned position evidence census.

Availability is relative to the caller's declared census. The hash check
establishes content equality only. Source authenticity, run and window binding,
and enumeration completeness require independent evidence from the caller.
No metric or position decision is computed here.
"""
from hashlib import file_digest
from pathlib import Path

from .contracts import digest
from .market_state import validate_snapshot
from .position_journal import DurablePositionJournal, _checked_path


def _outcome(reason, *, available=False):
    return {'status': 'AVAILABLE' if available else 'UNAVAILABLE', 'reason': reason}


def _keys(values, *, pairs=False):
    if type(values) is not list:
        raise ValueError('expected a list of evidence identifiers')
    if pairs:
        if any(type(item) is not list or len(item) != 2
               or any(type(key) is not str or not key for key in item) for item in values):
            raise ValueError('expected position and event ID pairs')
        keys = [tuple(item) for item in values]
    else:
        if any(type(item) is not str or not item for item in values):
            raise ValueError('invalid evidence identifier')
        keys = values
    if len(set(keys)) != len(keys):
        raise ValueError('duplicate evidence identifier')
    return set(keys)


def _hash_file(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def check_coverage(census, census_sha256, *, journal_path=None, snapshots=None, opportunities=None):
    """Check coverage without modifying inputs.

    The pinned census contains journal_sha256, position_ids, mark_event_keys
    (position ID / quote event ID pairs), snapshot_sha256s and opportunity_ids.
    Snapshot documents use the existing market-state contract. Opportunities are
    delivery/decision IDs supplied by the caller. Their comparison checks set
    equality only. None means absent input. An empty collection explicitly
    declares zero items.
    """
    outputs = ('marked_portfolio_returns', 'exposure', 'opportunity_coverage')
    if census is None:
        return {name: _outcome('MISSING_CENSUS') for name in outputs}
    fields = {'journal_sha256', 'position_ids', 'mark_event_keys',
              'snapshot_sha256s', 'opportunity_ids'}
    try:
        if type(census) is not dict or set(census) != fields or digest(census) != census_sha256:
            raise ValueError('invalid census pin or fields')
        positions = _keys(census['position_ids'])
        marks = _keys(census['mark_event_keys'], pairs=True)
        required_snapshots = _keys(census['snapshot_sha256s'])
        expected_opportunities = _keys(census['opportunity_ids'])
        if {position for position, _ in marks} - positions:
            raise ValueError('mark references an undeclared position')
    except (TypeError, ValueError):
        return {name: _outcome('UNVERIFIED_CENSUS') for name in outputs}

    journal_reason = None
    if journal_path is None:
        journal_reason = 'MISSING_JOURNAL'
    else:
        try:
            path = _checked_path(Path(journal_path))
            if _hash_file(path) != census['journal_sha256']:
                raise ValueError('journal pin mismatch')
            ledger = DurablePositionJournal(path).ledger
            if _hash_file(path) != census['journal_sha256']:
                raise ValueError('journal changed during replay')
            if set(ledger.positions) != positions:
                raise ValueError('position census mismatch')
        except FileNotFoundError:
            journal_reason = 'MISSING_JOURNAL'
        except (OSError, ValueError):
            journal_reason = 'UNVERIFIED_JOURNAL'

    if journal_reason:
        marked = exposure = _outcome(journal_reason)
    else:
        marked = _marked_coverage(ledger, marks, snapshots, required_snapshots)
        if any(events[-1].kind != 'closed' for events in ledger.positions.values()):
            exposure = _outcome('OPEN_POSITION_INTERVAL')
        else:
            reason = 'VERIFIED_CLOSED_POSITION_INTERVALS' if positions else 'VERIFIED_EMPTY_JOURNAL'
            exposure = _outcome(reason, available=True)

    if opportunities is None:
        opportunity = _outcome('MISSING_OPPORTUNITY_EVIDENCE')
    else:
        try:
            found = _keys(opportunities)
        except ValueError:
            opportunity = _outcome('INVALID_OPPORTUNITY_EVIDENCE')
        else:
            if found != expected_opportunities:
                opportunity = _outcome('OPPORTUNITY_CENSUS_MISMATCH')
            else:
                reason = 'MATCHED_CALLER_SUPPLIED_CENSUS' if found else 'MATCHED_EMPTY_CALLER_SUPPLIED_CENSUS'
                opportunity = _outcome(reason, available=True)

    return dict(zip(outputs, (marked, exposure, opportunity), strict=True))


def _marked_coverage(ledger, marks, snapshots, required_snapshots):
    if {position for position, _ in marks} != set(ledger.positions):
        return _outcome('MISSING_POSITION_MARK_REQUIREMENTS')
    # Journal replay validates any supplied price as a finite positive decimal.
    if any(events[0].price is None for events in ledger.positions.values()):
        return _outcome('MISSING_ENTRY_PRICE')
    for key in marks:
        event = ledger.events.get(key)
        if event is None or event.kind != 'quote' or event.price is None:
            return _outcome('MISSING_PRICED_MARK_EVENT')
    if snapshots is None:
        return _outcome('MISSING_MARKET_SNAPSHOTS')
    try:
        pins = _keys([validate_snapshot(snapshot)['snapshot_sha256'] for snapshot in snapshots])
    except (TypeError, ValueError):
        return _outcome('UNVERIFIED_MARKET_SNAPSHOTS')
    if pins != required_snapshots:
        return _outcome('SNAPSHOT_CENSUS_MISMATCH')
    if ledger.positions and not pins:
        return _outcome('MISSING_MARKET_SNAPSHOTS')
    reason = 'MATCHED_CALLER_SUPPLIED_MARK_CENSUS' if marks else 'MATCHED_EMPTY_CALLER_SUPPLIED_MARK_CENSUS'
    return _outcome(reason, available=True)
