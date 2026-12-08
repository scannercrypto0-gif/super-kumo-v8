"""Bounded automatic refresh on sanitized generated inputs, no host activation."""
import json
import sys
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tools'))
import atlas_mcp_refresh as refresh
import atlas_mcp_pilot as pilot


def setup(tmp_path):
    inp=tmp_path/'in';out=tmp_path/'out';inp.mkdir();out.mkdir()
    return inp,out


def test_two_finite_automatic_generated_cycles_and_real_mcp_reader(tmp_path):
    inp,out=setup(tmp_path);now=[1_800_000_000_000];waits=[]
    def wait(seconds):waits.append(seconds);now[0]+=seconds*1000
    results=refresh.run_refresh({},cycles=2,interval_seconds=300,first_sequence=1,
        approved_input_root=inp,approved_output_root=out,boot_id='test',clock_uncertainty_ms=100,
        now=lambda:now[0],monotonic=lambda:now[0]*1000000,wait=wait)
    assert waits==[300] and len(results)==2
    assert all(r['state']=='UNKNOWN' and r['host_cycles_attested'] is False for r in results)
    assert len(list(out.glob('*.json')))==4
    for r in results:
        reader=pilot.SnapshotReader(out/r['manifest_name'],r['manifest_sha256'],profile='early',approved_output_root=out)
        assert reader.view['status']=='UNKNOWN'
        assert reader.view['provenance']['host_attested'] is False


def test_conflict_does_not_replace_previous_pair(tmp_path):
    inp,out=setup(tmp_path)
    kw=dict(approved_input_root=inp,approved_output_root=out,sequence=1,now_ms=1000000,
            monotonic_ns=1,boot_id='test')
    refresh.refresh_once({},**kw);before={p.name:p.read_bytes() for p in out.iterdir()}
    with pytest.raises(ValueError,match='CREATE_ONLY'):refresh.refresh_once({},**kw)
    assert before=={p.name:p.read_bytes() for p in out.iterdir()}


def test_failed_manifest_publication_leaves_no_authorizing_manifest(tmp_path,monkeypatch):
    inp,out=setup(tmp_path);original=refresh.atomic_new
    def failing(path,value):
        if '.manifest.' in str(path):raise OSError('injected')
        return original(path,value)
    monkeypatch.setattr(refresh,'atomic_new',failing)
    with pytest.raises(OSError,match='injected'):
        refresh.refresh_once({},approved_input_root=inp,approved_output_root=out,sequence=1,
            now_ms=1000000,monotonic_ns=1,boot_id='test')
    assert len(list(out.glob('*.json')))==1 and not list(out.glob('*.manifest.json'))


@pytest.mark.parametrize('cycles,interval',[(0,300),(3,300),(1,299),(1,1801)])
def test_refresh_budget_boundaries(tmp_path,cycles,interval):
    inp,out=setup(tmp_path)
    with pytest.raises(ValueError,match='BOUND'):
        refresh.run_refresh({},cycles=cycles,interval_seconds=interval,
            approved_input_root=inp,approved_output_root=out,boot_id='test')
    assert not list(out.iterdir())


def test_input_output_overlap_and_linked_input_denied(tmp_path):
    inp,out=setup(tmp_path)
    with pytest.raises(ValueError,match='ROOTS_MUST_BE_SEPARATE'):
        refresh.refresh_once({},approved_input_root=inp,approved_output_root=inp,sequence=1,
            now_ms=1000000,monotonic_ns=1,boot_id='test')


def test_automatic_selector_consumes_next_producer_report_between_cycles(tmp_path):
    from tools.realtime_market_feed.producer_report import RealtimeReporter
    inp,out=setup(tmp_path);now=[1_800_000_000_000]
    p=RealtimeReporter(inp,tmp_path/'protected')
    state=dict(run_id='a'*32,code_sha256='b'*64,config_sha256='c'*64,
        committed_final_bars_this_run=1,gaps_detected_this_run=0,last_committed_ms=now[0],
        last_final_close_ms=now[0]-1,last_receipt_sha256='d'*64,last_source_event_sha256='e'*64,
        hold_reason=None)
    p.publish(state,observed_ms=now[0],published_ms=now[0])
    def wait(seconds):
        now[0]+=seconds*1000
        state.update(committed_final_bars_this_run=2,last_committed_ms=now[0],
            last_final_close_ms=now[0]-1,last_receipt_sha256='f'*64,last_source_event_sha256='1'*64)
        p.publish(state,observed_ms=now[0],published_ms=now[0])
    results=refresh.run_refresh({},cycles=2,interval_seconds=300,first_sequence=1,
        approved_input_root=inp,approved_output_root=out,boot_id='test',clock_uncertainty_ms=100,
        now=lambda:now[0],monotonic=lambda:now[0]*1000000,wait=wait,
        producer_selectors={'live':'realtime-'+('a'*32)+'-'},
        producer_pins={'live':{'code_sha256':'b'*64,'config_sha256':'c'*64}})
    latest=json.loads((out/results[-1]['snapshot_name']).read_bytes())
    assert latest['lanes']['live']['status']=='HEALTHY_PROGRESS'
    assert latest['lanes']['live']['progress_cursor']['verified_receipts']==2
    assert results[-1]['host_cycles_attested'] is False


def test_invalid_newest_selector_payload_does_not_fall_back(tmp_path):
    inp,out=setup(tmp_path)
    (inp/'history-bbbbbbbbbbbbbbbb-0001.json').write_text('{}')
    (inp/'history-bbbbbbbbbbbbbbbb-0002.json').write_text('not-json')
    assert refresh.select_latest(inp,'history-bbbbbbbbbbbbbbbb-').name=='history-bbbbbbbbbbbbbbbb-0002.json'
    result=refresh.refresh_once({},approved_input_root=inp,approved_output_root=out,
        sequence=1,now_ms=1000000,monotonic_ns=1,boot_id='test',
        producer_selectors={'history':'history-bbbbbbbbbbbbbbbb-'})
    assert result['state']=='UNKNOWN'


def test_selector_bounded_names_no_recursion_and_no_traversal(tmp_path):
    inp,out=setup(tmp_path)
    nested=inp/'nested';nested.mkdir();(nested/'history-bbbbbbbbbbbbbbbb-9999.json').write_text('{}')
    assert refresh.select_latest(inp,'history-bbbbbbbbbbbbbbbb-') is None
    with pytest.raises(ValueError,match='PREFIX'):refresh.select_latest(inp,'../history-')
    for index in range(512):(inp/f'unrelated-{index}').touch()
    with pytest.raises(ValueError,match='ENTRY_BOUND'):refresh.select_latest(inp,'history-bbbbbbbbbbbbbbbb-')


def _content_addressed(root, prefix, body):
    raw = refresh.watchdog.canonical(body)
    pin = refresh.watchdog.digest(raw)
    path = root / f'{prefix}{pin}.json'
    path.write_bytes(raw)
    return path, pin


def _nine_report(**changes):
    return dict({
        'schema': 'aql.warehouse.nine.v1',
        'mode': 'backfill',
        'orders': 0,
        'trading_authority': 'NONE',
        'status': 'PARTIAL - NOT FULLY ACQUIRED',
        'symbol_reports': [{'symbol': 'ETHUSDT', 'status': 'PARTIAL'}],
    }, **changes)


def _read_refresh(inp, out, paths, *, sequence=1, now=1_800_000_000_000, previous=None):
    result = refresh.refresh_once(paths, approved_input_root=inp, approved_output_root=out,
                                  sequence=sequence, now_ms=now, monotonic_ns=now * 1_000_000,
                                  boot_id='test', clock_uncertainty_ms=100, previous_name=previous)
    reader = pilot.SnapshotReader(out / result['manifest_name'], result['manifest_sha256'],
                                  profile='early', approved_output_root=out)
    return result, reader.view


@pytest.mark.parametrize(('case', 'expected'), [
    ('missing', 'NINE_UNKNOWN'),
    ('partial', 'NINE_PARTIAL'),
    ('corrupt', 'NINE_UNVERIFIED'),
    ('wrong_coin', 'NINE_UNVERIFIED'),
    ('wrong_mode_scope', 'NINE_UNVERIFIED'),
    ('duplicate_coin', 'NINE_UNVERIFIED'),
    ('completion', 'NINE_UNVERIFIED'),
])
def test_nine_evidence_is_separate_and_never_infers_completion(tmp_path, case, expected):
    inp, out = setup(tmp_path)
    report = _nine_report()
    if case == 'wrong_coin':
        report['symbol_reports'][0]['symbol'] = 'BTCUSDT'
    elif case == 'wrong_mode_scope':
        report['mode'] = 'continue'
    elif case == 'duplicate_coin':
        report['symbol_reports'] *= 2
    elif case == 'completion':
        report['status'] = 'PASS'
        report['symbol_reports'] = [dict(symbol=symbol, status='ACQUIRED_NO_GAPS')
                                    for symbol in sorted(refresh.NINE_COINS)]
    path, pin = _content_addressed(inp, 'warehouse-nine-', report)
    if case == 'corrupt':
        path.write_bytes(path.read_bytes() + b' ')
    _, view = _read_refresh(inp, out, {} if case == 'missing' else {'nine_report': path})
    section = view['lanes']['history']['nine_evidence']
    assert section['status'] == expected
    assert section['freshness'] == 'UNKNOWN'
    assert section['scope'] == 'LAST_REPORTED_ONLY'
    assert section['obstacle_activity'] == 'UNKNOWN'
    if case == 'partial':
        assert section['report_sha256'] == pin
        assert 'published_ms' not in report
    assert view['lanes']['history']['status'] == 'UNKNOWN'


@pytest.mark.parametrize('matching', [True, False])
def test_only_bound_obstacle_evidence_is_projected(tmp_path, matching):
    inp, out = setup(tmp_path)
    obstacle_dir = inp / 'warehouse-nine-obstacles'
    obstacle_dir.mkdir()
    key = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2017-09.zip'
    body = dict(schema='aql.warehouse.nine-obstacle.v1', archive_key=key,
                symbol='ETHUSDT' if matching else 'BNBUSDT', status='DEFERRED_SOURCE',
                stage='ACQUIRE')
    _, pin = _content_addressed(obstacle_dir, '', {
        'body': body, 'report_sha256': refresh.watchdog.digest(refresh.watchdog.canonical(body)),
    })
    path, _ = _content_addressed(inp, 'warehouse-nine-', _nine_report(symbol_reports=[
        dict(symbol='ETHUSDT', status='PARTIAL', source_obstacles={key: pin}),
    ]))
    _, view = _read_refresh(inp, out, {'nine_report': path})
    section = view['lanes']['history']['nine_evidence']
    assert section['status'] == ('NINE_PARTIAL' if matching else 'NINE_UNVERIFIED')
    assert section['evidence_linked_obstacles'] == (
        [{'symbol': 'ETHUSDT', 'report_sha256': pin}] if matching else [])
    assert section['obstacle_activity'] == 'UNKNOWN'


def test_healthy_history_has_identical_legacy_projection_with_nine_partial(tmp_path):
    from tests.test_atlas_early_observation import NOW, history, paths_for, registry

    inp, out = setup(tmp_path)
    paths = paths_for(inp, hist=history(), reg=registry())
    first, _ = _read_refresh(inp, out, paths, now=NOW)
    later = NOW + refresh.early.MIN_REFRESH_INTERVAL_MS
    paths = paths_for(inp, hist=history(later, archives=5, rows=140),
                      reg=registry(later, watermark=11, rows=140))
    report, _ = _content_addressed(inp, 'warehouse-nine-', _nine_report())
    _, legacy = _read_refresh(inp, out, paths, sequence=2, now=later,
                              previous=first['snapshot_name'])
    result, actual = _read_refresh(inp, out, dict(paths, nine_report=report), sequence=3,
                                   now=later, previous=first['snapshot_name'])
    history_view = actual['lanes']['history']
    assert history_view['status'] == 'HEALTHY'
    assert history_view.pop('nine_evidence')['status'] == 'NINE_PARTIAL'
    legacy['lanes']['history'].pop('nine_evidence')
    assert actual['lanes'] == legacy['lanes']
    assert actual['status'] == legacy['status']

    snapshot = json.loads((out / result['snapshot_name']).read_bytes())
    snapshot['lanes']['history'].pop('nine_evidence')
    assert pilot.SnapshotReader.project_early(snapshot, result['snapshot_sha256'])['lanes'] == actual['lanes']


def test_pilot_will_not_project_untrusted_nine_completion():
    assert pilot.project_nine_evidence({'status': 'NINE_COMPLETE', 'freshness': 'FRESH'}) == {
        'status': 'NINE_UNVERIFIED', 'freshness': 'UNKNOWN', 'scope': 'LAST_REPORTED_ONLY',
        'report_sha256': None, 'symbols': [], 'evidence_linked_obstacles': [],
        'obstacle_activity': 'UNKNOWN',
    }


@pytest.mark.parametrize('case', [
    'report_list', 'obstacle_list', 'obstacle_body_list', 'archive_key_number',
    'missing_obstacle_pin', 'mixed_obstacle_keys', 'reader_report_list',
    'reader_obstacle_list',
])
def test_malformed_nine_evidence_preserves_healthy_history(tmp_path, monkeypatch, case):
    from tests.test_atlas_early_observation import NOW, history, paths_for, registry

    inp, out = setup(tmp_path)
    first, _ = _read_refresh(inp, out, paths_for(inp, hist=history(), reg=registry()), now=NOW)
    later = NOW + refresh.early.MIN_REFRESH_INTERVAL_MS
    paths = paths_for(inp, hist=history(later, archives=5, rows=140),
                      reg=registry(later, watermark=11, rows=140))

    obstacle_dir = inp / 'warehouse-nine-obstacles'
    obstacle_dir.mkdir()
    key = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2017-09.zip'
    body = dict(schema='aql.warehouse.nine-obstacle.v1', symbol='ETHUSDT',
                archive_key=123 if case == 'archive_key_number' else key,
                status='DEFERRED_SOURCE', stage='ACQUIRE')
    if case == 'obstacle_body_list':
        body = []
    obstacle = dict(body=body, report_sha256=refresh.watchdog.digest(refresh.watchdog.canonical(body)))
    if case == 'missing_obstacle_pin':
        del obstacle['report_sha256']
    if case == 'obstacle_list':
        obstacle = []
    obstacle_path, pin = _content_addressed(obstacle_dir, '', obstacle)
    report = _nine_report(symbol_reports=[
        dict(symbol='ETHUSDT', status='PARTIAL', source_obstacles={key: pin}),
    ])
    report_path, _ = _content_addressed(inp, 'warehouse-nine-', [] if case == 'report_list' else report)

    if case.startswith('reader_') or case == 'mixed_obstacle_keys':
        # JSON decoding rejects list roots and only yields string object keys.
        # Inject malformed reader returns to exercise the caller's own boundary.
        original = refresh.early.read_bounded

        def read_bounded(path, *args, **kwargs):
            doc, digest, size = original(path, *args, **kwargs)
            if path == report_path and case == 'reader_report_list':
                doc = []
            elif path == obstacle_path and case == 'reader_obstacle_list':
                doc = []
            elif path == report_path and case == 'mixed_obstacle_keys':
                doc['symbol_reports'][0]['source_obstacles'][123] = pin
            return doc, digest, size

        monkeypatch.setattr(refresh.early, 'read_bounded', read_bounded)

    _, view = _read_refresh(inp, out, dict(paths, nine_report=report_path), sequence=2,
                            now=later, previous=first['snapshot_name'])
    lane = view['lanes']['history']
    assert lane['status'] == 'HEALTHY'
    assert lane['nine_evidence']['status'] == 'NINE_UNVERIFIED'
    assert lane['nine_evidence']['evidence_linked_obstacles'] == []
