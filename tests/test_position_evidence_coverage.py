from hashlib import sha256

import pytest

from aql.observation.contracts import digest
from aql.observation.market_state import snapshot
from aql.observation.position_evidence_coverage import check_coverage
from aql.observation.position_journal import DurablePositionJournal
from aql.observation.positions import PositionEvent


def check(census, **kwargs):
    return check_coverage(census, digest(census), **kwargs)


def empty_census(**updates):
    return dict({
        'journal_sha256': sha256(b'').hexdigest(),
        'position_ids': [],
        'mark_event_keys': [],
        'snapshot_sha256s': [],
        'opportunity_ids': [],
    }, **updates)


def test_missing_evidence_is_distinct_from_verified_empty(tmp_path):
    path = tmp_path / 'positions.jsonl'
    census = empty_census()
    missing = check(census, journal_path=path)
    assert missing['marked_portfolio_returns']['reason'] == 'MISSING_JOURNAL'
    assert missing['exposure']['reason'] == 'MISSING_JOURNAL'
    assert missing['opportunity_coverage']['reason'] == 'MISSING_OPPORTUNITY_EVIDENCE'
    assert {output['status'] for output in missing.values()} == {'UNAVAILABLE'}
    assert not path.exists()

    path.write_bytes(b'')
    empty = check(census, journal_path=path, snapshots=[], opportunities=[])
    assert {output['status'] for output in empty.values()} == {'AVAILABLE'}
    assert {output['reason'] for output in empty.values()} == {
        'MATCHED_EMPTY_CALLER_SUPPLIED_MARK_CENSUS', 'VERIFIED_EMPTY_JOURNAL',
        'MATCHED_EMPTY_CALLER_SUPPLIED_CENSUS',
    }


@pytest.fixture
def evidence(tmp_path):
    path = tmp_path / 'positions.jsonl'
    journal = DurablePositionJournal(path)
    journal.append(PositionEvent('position', 'entry', 'opened', 10, 10, 'synthetic', '1'))
    journal.append(PositionEvent('position', 'mark', 'quote', 20, 20, 'synthetic', '2'))
    market = snapshot([], 20)
    census = empty_census(position_ids=['position'], mark_event_keys=[['position', 'mark']],
                         snapshot_sha256s=[market['snapshot_sha256']], opportunity_ids=['offer-1'])
    return journal, market, census


def test_checks_coverage_without_mutation(evidence):
    journal, market, census = evidence
    journal.append(PositionEvent('position', 'exit', 'closed', 30, 30, 'synthetic', '3', 'fixture exit'))
    path = journal.path
    raw = path.read_bytes()
    census['journal_sha256'] = sha256(raw).hexdigest()
    files = set(path.parent.iterdir())
    stat = path.stat()
    result = check(census, journal_path=path, snapshots=[market], opportunities=['offer-1'])
    assert result == {
        'marked_portfolio_returns': {'status': 'AVAILABLE', 'reason': 'MATCHED_CALLER_SUPPLIED_MARK_CENSUS'},
        'exposure': {'status': 'AVAILABLE', 'reason': 'VERIFIED_CLOSED_POSITION_INTERVALS'},
        'opportunity_coverage': {'status': 'AVAILABLE', 'reason': 'MATCHED_CALLER_SUPPLIED_CENSUS'},
    }
    assert path.read_bytes() == raw
    assert path.stat().st_mtime_ns == stat.st_mtime_ns
    assert set(path.parent.iterdir()) == files


def test_incomplete_evidence_reasons_are_independent(evidence):
    journal, market, census = evidence
    census['journal_sha256'] = sha256(journal.path.read_bytes()).hexdigest()
    result = check(census, journal_path=journal.path, snapshots=[], opportunities=[])
    assert result['marked_portfolio_returns']['reason'] == 'SNAPSHOT_CENSUS_MISMATCH'
    assert result['exposure']['reason'] == 'OPEN_POSITION_INTERVAL'
    assert result['opportunity_coverage']['reason'] == 'OPPORTUNITY_CENSUS_MISMATCH'

    census['mark_event_keys'] = [['position', 'missing']]
    result = check(census, journal_path=journal.path, snapshots=[market])
    assert result['marked_portfolio_returns']['reason'] == 'MISSING_PRICED_MARK_EVENT'


def test_rejects_mismatched_pin_journal_and_snapshot(evidence):
    journal, market, census = evidence
    invalid = check_coverage(census, digest({}), journal_path=journal.path)
    assert {output['reason'] for output in invalid.values()} == {'UNVERIFIED_CENSUS'}
    assert check(census, journal_path=journal.path)['exposure']['reason'] == 'UNVERIFIED_JOURNAL'

    census['journal_sha256'] = sha256(journal.path.read_bytes()).hexdigest()
    market['as_of_ms'] += 1
    assert check(census, journal_path=journal.path, snapshots=[market])[
        'marked_portfolio_returns']['reason'] == 'UNVERIFIED_MARKET_SNAPSHOTS'


def test_digest_match_does_not_bypass_journal_replay(tmp_path):
    path = tmp_path / 'positions.jsonl'
    raw = b'{"torn":true}'
    path.write_bytes(raw)
    result = check(empty_census(journal_sha256=sha256(raw).hexdigest()), journal_path=path)
    assert result['exposure']['reason'] == 'UNVERIFIED_JOURNAL'
    assert path.read_bytes() == raw


@pytest.mark.parametrize(('entry_price', 'quote_price', 'reason'), [
    (None, '2', 'MISSING_ENTRY_PRICE'),
    ('1', None, 'MISSING_PRICED_MARK_EVENT'),
])
def test_marked_returns_require_entry_and_quote_prices(tmp_path, entry_price, quote_price, reason):
    journal = DurablePositionJournal(tmp_path / 'positions.jsonl')
    journal.append(PositionEvent('position', 'entry', 'opened', 10, 10, 'synthetic', entry_price))
    journal.append(PositionEvent('position', 'mark', 'quote', 20, 20, 'synthetic', quote_price))
    market = snapshot([], 20)
    census = empty_census(
        journal_sha256=sha256(journal.path.read_bytes()).hexdigest(),
        position_ids=['position'],
        mark_event_keys=[['position', 'mark']],
        snapshot_sha256s=[market['snapshot_sha256']],
    )
    result = check(census, journal_path=journal.path, snapshots=[market], opportunities=[])
    assert result['marked_portfolio_returns'] == {'status': 'UNAVAILABLE', 'reason': reason}
