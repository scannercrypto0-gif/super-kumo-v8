"""Exercise the summary through native warehouse readback using disposable data."""
import pytest

from aql.holdout import HOLDOUT_START_MS
from aql.research_timeframes import project_finalized_1m
from aql.warehouse.storage import canonical, seal
from tests.test_warehouse import DAY, KEY, START, fixture, warehouse
from tools.realtime_market_feed import daily_reconciliation_summary as summary
from tools.realtime_market_feed.atlas_integration import (
    build_registry_proposal,
    reconcile_daily_bar,
)

DEADLINE = START // DAY * DAY + 2 * DAY


@pytest.fixture
def source(tmp_path):
    store = warehouse(tmp_path)
    raw, checksum = fixture(count=2)
    with store.writer():
        store.import_archive(raw, checksum, KEY, observed_ms=START + DAY)
    return store


def inputs(store, *, available=DEADLINE, cutoff=DEADLINE + 2, close='1', clock=True):
    context = store.query('1m', START, START + 60_000, cutoff_ms=cutoff, include_registry=True)
    live = project_finalized_1m([dict(symbol='BTCUSDT', interval='1m',
                                    open_ms=START, final=True, o='1', h='2', l='1',
                                    c=close, v='3', source_sha256=seal(b'synthetic'),
                                    available_at_ms=available)], '1m',
                               source_class='FORWARD_UNQUALIFIED')
    receipt = dict(schema='aql.daily-reconciliation-census-receipt.v1', symbol='BTCUSDT',
                   open_ms=START, evaluation_cutoff_ms=cutoff, realtime_row=live,
                   daily_row=context['bars'][0], availability_clock_verified=clock)
    return dict(symbol='BTCUSDT', open_ms=START, evaluation_cutoff_ms=cutoff,
                policy_sha256=summary.POLICY_SHA256, receipt=receipt,
                receipt_sha256=seal(canonical(receipt)), daily_context=context,
                warehouse_root=store.root)


@pytest.mark.parametrize(('availability', 'close', 'integrity', 'timeliness'), [
    (DEADLINE - 1, '1', 'MATCH', 'UNKNOWN'),
    (DEADLINE, '1', 'MATCH', 'UNKNOWN'),
    (DEADLINE + 1, '1', 'MATCH', 'UNKNOWN'),
    (DEADLINE + 1, '2', 'CONFLICT', 'UNKNOWN'),
    (DEADLINE, '2', 'CONFLICT', 'UNKNOWN'),
])
def test_independent_axes_and_native_seals(source, availability, close, integrity, timeliness):
    args = inputs(source, available=availability, close=close)
    result = summary.summarize_minute(**args)
    assert (result['integrity'], result['timeliness']) == (integrity, timeliness)
    assert result['integrity_accepted'] is (integrity == 'MATCH')
    assert result['deadline_ms'] == DEADLINE
    assert result['policy_sha256'] == seal(canonical(result['policy']))
    native = reconcile_daily_bar(args['receipt']['realtime_row'], args['receipt']['daily_row'])
    assert result['reconciliation'] == native
    assert result['registry_proposal'] == build_registry_proposal(
        native, args['daily_context'], warehouse_root=source.root)


@pytest.mark.parametrize('absent', [('realtime_row',), ('daily_row',),
                                    ('realtime_row', 'daily_row')])
def test_self_sealed_census_cannot_prove_absence(source, absent):
    args = inputs(source)
    for field in absent:
        args['receipt'][field] = None
    args['receipt_sha256'] = seal(canonical(args['receipt']))
    result = summary.summarize_minute(**args)
    assert (result['integrity'], result['timeliness'], result['reason']) == (
        'UNVERIFIED', 'UNKNOWN', 'INDEPENDENT_ABSENCE_PROOF_REQUIRED')


@pytest.mark.parametrize('flag', [False, True])
def test_caller_clock_flag_cannot_verify_timeliness(source, flag):
    result = summary.summarize_minute(**inputs(source, clock=flag))
    assert (result['integrity'], result['timeliness'], result['reason']) == (
        'MATCH', 'UNKNOWN', 'AVAILABILITY_CLOCK_UNVERIFIED')


def test_missing_census_clock_and_lineage(source):
    args = inputs(source, clock=False)
    assert summary.summarize_minute(**args)['timeliness'] == 'UNKNOWN'
    result = summary.summarize_minute(**dict(args, receipt=None, receipt_sha256=None))
    assert (result['integrity'], result['reason']) == ('UNVERIFIED', 'MISSING_CENSUS_RECEIPT')
    result = summary.summarize_minute(**dict(args, daily_context=None))
    assert (result['integrity'], result['reason']) == ('UNVERIFIED', 'DAILY_QUERY_CONTEXT_REQUIRED')


def test_pins_holdout_and_cutoff(source):
    args = inputs(source)
    for changed, error in [
        (dict(policy_sha256='wrong'), 'POLICY_PIN_MISMATCH'),
        (dict(receipt_sha256='wrong'), 'RECEIPT_PIN_MISMATCH'),
        (dict(open_ms=HOLDOUT_START_MS), 'HOLDOUT_OR_SCOPE'),
        (dict(daily_context=dict(args['daily_context'], cutoff_ms=DEADLINE + 3)), 'AFTER_CUTOFF'),
    ]:
        with pytest.raises(ValueError, match=error):
            summary.summarize_minute(**dict(args, **changed))
    with pytest.raises(ValueError, match='AFTER_CUTOFF'):
        summary.summarize_minute(**inputs(source, available=DEADLINE + 3))


def test_interruption_retry_is_deterministic_and_leaves_sources_unchanged(source, monkeypatch):
    args = inputs(source)
    before = {p: p.read_bytes() for p in source.root.rglob('*') if p.is_file()}
    expected = summary.summarize_minute(**args)
    native = summary.build_registry_proposal

    def interrupt(*args, **kwargs):
        native(*args, **kwargs)
        raise InterruptedError('synthetic interruption before summary')

    with monkeypatch.context() as patch:
        patch.setattr(summary, 'build_registry_proposal', interrupt)
        with pytest.raises(InterruptedError):
            summary.summarize_minute(**args)
    assert summary.summarize_minute(**args) == expected
    assert {p: p.read_bytes() for p in source.root.rglob('*') if p.is_file()} == before


def test_unclassified_integrity_error_propagates(source, monkeypatch):
    def corrupt(*_args, **_kwargs):
        raise ValueError('UNCLASSIFIED_INTEGRITY')

    monkeypatch.setattr(summary, 'build_registry_proposal', corrupt)
    with pytest.raises(ValueError, match='UNCLASSIFIED_INTEGRITY'):
        summary.summarize_minute(**inputs(source))


def test_verified_feed_and_warehouse_bytes_unchanged(source, tmp_path):
    import json

    from tools.realtime_market_feed.atlas_integration import project_feed_window
    from tools.realtime_market_feed.service import Store

    feed_path = tmp_path.parent / 'summary-feed.sqlite'
    feed = Store(feed_path)
    try:
        feed.ingest(json.dumps({
            'e': 'kline', 's': 'BTCUSDT', 'E': START + 59_999,
            'k': {'s': 'BTCUSDT', 'i': '1m', 'x': True, 't': START,
                  'T': START + 59_999, 'o': '1', 'h': '2', 'l': '1',
                  'c': '1', 'v': '3', 'n': 1},
        }), received_ms=START + 60_000)
        feed.db.execute('CREATE TABLE engineering_fixture(schema TEXT, fixture_id TEXT)')
        feed.db.execute('INSERT INTO engineering_fixture VALUES (?, ?)',
                        ('aql.realtime-feed.generated-fixture.v1', 'generated-in-test-helper'))
        feed.db.commit()
    finally:
        feed.db.close()
    live, = project_feed_window(feed_path, symbol='BTCUSDT', start_ms=START,
                                end_ms=START + 60_000, now_ms=START + 61_000,
                                allow_synthetic_fixture=True)
    args = inputs(source)
    args['receipt']['realtime_row'] = live
    args['receipt_sha256'] = seal(canonical(args['receipt']))
    before = {p: p.read_bytes() for p in source.root.rglob('*') if p.is_file()}
    feed_before = feed_path.read_bytes()
    assert summary.summarize_minute(**args)['integrity'] == 'MATCH'
    assert {p: p.read_bytes() for p in source.root.rglob('*') if p.is_file()} == before
    assert feed_path.read_bytes() == feed_before


@pytest.mark.parametrize('reason', ['REGISTRY_SNAPSHOT_INVALID', 'DAILY_NATIVE_READBACK_MISMATCH'])
def test_named_integrity_failures_propagate(source, monkeypatch, reason):
    def refuse(*_args, **_kwargs):
        raise ValueError(reason)

    monkeypatch.setattr(summary, 'build_registry_proposal', refuse)
    with pytest.raises(ValueError, match=reason):
        summary.summarize_minute(**inputs(source))


def test_native_registry_conflict_is_reported(source, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise ValueError('DAILY_REGISTRY_CONFLICTS_PRESENT')

    monkeypatch.setattr(summary, 'build_registry_proposal', refuse)
    report = summary.summarize_minute(**inputs(source))
    assert report['integrity'] == 'CONFLICT'
    assert report['integrity_accepted'] is False
    assert report['reason'] == 'DAILY_REGISTRY_CONFLICTS_PRESENT'


def test_altered_native_context_is_refused(source):
    args = inputs(source)
    args['daily_context']['registry']['snapshot_sha256'] = '0' * 64
    with pytest.raises(ValueError, match='DAILY_NATIVE_READBACK_MISMATCH'):
        summary.summarize_minute(**args)
