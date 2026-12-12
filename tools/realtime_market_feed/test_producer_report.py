"""Generated-fixture commit-memory reports; no provider or active source reads."""
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.realtime_market_feed import producer_report as reports
from tools.realtime_market_feed import service

NOW = 1_800_000_000_000


def state():
    return dict(run_id='a'*32, code_sha256='b'*64, config_sha256='c'*64,
                committed_final_bars_this_run=1, gaps_detected_this_run=0,
                last_committed_ms=NOW, last_final_close_ms=NOW-1,
                last_receipt_sha256='d'*64, last_source_event_sha256='e'*64,
                hold_reason=None)


def reporter(tmp_path):
    root=tmp_path/'reports';root.mkdir()
    return reports.RealtimeReporter(root,tmp_path/'protected'),root


def packet(opened, *, close='101'):
    return json.dumps(dict(data=dict(e='kline',s='BTCUSDT',E=opened+60_000,
        k=dict(i='1m',x=True,t=opened,T=opened+59_999,o='100',h='102',l='99',
               c=close,v='3',n=2))))


def test_report_is_selfsealed_sanitized_and_no_source_read(tmp_path):
    p,root=reporter(tmp_path)
    with patch('sqlite3.connect',side_effect=AssertionError('NO_DB_READ')):
        result=p.publish(state(),observed_ms=NOW,published_ms=NOW+1)
    doc=json.loads((root/result['name']).read_bytes())
    seal=doc.pop('report_sha256')
    assert seal==hashlib.sha256(reports._canonical(doc)).hexdigest()
    assert doc['gap_status']=='UNKNOWN_NOT_RESCANNED'
    assert doc['operational_24h_accepted'] is False
    assert doc['source_mutations']==doc['network_calls']==doc['orders']==0
    assert doc['source_class']=='FORWARD_UNQUALIFIED'
    assert str(tmp_path) not in json.dumps(doc)
    assert 'ohlcv' not in doc and 'close' not in doc


def test_report_cadence_replay_conflict_and_atomic_failure(tmp_path,monkeypatch):
    p,root=reporter(tmp_path)
    first=p.publish(state(),observed_ms=NOW,published_ms=NOW)
    assert p.publish(state(),observed_ms=NOW+1,published_ms=NOW+1) is None
    replacement=reports.RealtimeReporter(root,tmp_path/'protected')
    assert replacement.publish(state(),observed_ms=NOW,published_ms=NOW)['name']==first['name']
    replacement=reports.RealtimeReporter(root,tmp_path/'protected')
    with pytest.raises(ValueError,match='REPLAY_CONFLICT'):
        replacement.publish(state(),observed_ms=NOW,published_ms=NOW+1)
    before={p.name:p.read_bytes() for p in root.iterdir()}
    monkeypatch.setattr(reports.os,'link',lambda *a:(_ for _ in ()).throw(OSError('injected')))
    with pytest.raises(OSError):
        p.publish(state(),observed_ms=NOW+300_000,published_ms=NOW+300_000)
    assert {p.name:p.read_bytes() for p in root.iterdir()}==before
    assert p.sequence==1


@pytest.mark.parametrize('alter,reason',[
    ({'last_committed_ms':NOW+1},'COMMIT'),
    ({'code_sha256':'wrong'},'PIN'),
    ({'committed_final_bars_this_run':True},'COUNTER'),
    ({'last_receipt_sha256':None},'COMMIT'),
    ({'run_id':'../escape'},'RUN'),
])
def test_report_rejects_unbound_future_and_malformed_state(tmp_path,alter,reason):
    p,_=reporter(tmp_path);body=state();body.update(alter)
    with pytest.raises(ValueError,match=reason):p.publish(body,observed_ms=NOW,published_ms=NOW)


def test_roots_and_publication_bound(tmp_path):
    protected=tmp_path/'protected';protected.mkdir()
    with pytest.raises(ValueError,match='OVERLAP'):reports.RealtimeReporter(protected,protected)
    with pytest.raises(ValueError,match='PREEXIST'):reports.RealtimeReporter(tmp_path/'missing',protected)
    p,_=reporter(tmp_path);p.sequence=reports.MAX_REPORTS_PER_RUN
    with pytest.raises(ValueError,match='REPORT_LIMIT'):p.publish(state(),observed_ms=NOW,published_ms=NOW)
    assert p.sequence==reports.MAX_REPORTS_PER_RUN


def test_linked_report_root_denied(tmp_path):
    target=tmp_path/'target';target.mkdir();link=tmp_path/'link'
    try:link.symlink_to(target,target_is_directory=True)
    except (OSError,NotImplementedError):pytest.skip('symlink unavailable')
    with pytest.raises(ValueError,match='REPARSE'):reports.RealtimeReporter(link,tmp_path/'protected')


def test_actual_store_hook_only_after_commit_and_replay_does_not_inflate(tmp_path):
    root=tmp_path/'reports';root.mkdir();source=tmp_path/'feed'/'market.sqlite'
    with patch.object(service,'utc_ms',return_value=NOW):
        store=service.Store(source,bounded_report_root=root)
        store._bounded_reporter.timeout_seconds=3
        store.begin_run(['btcusdt'],3600)
        wait_report(store)
    try:
        opened=NOW+300_000
        with patch.object(service,'utc_ms',return_value=opened+60_000):
            store.ingest(packet(opened),received_ms=opened+60_000)
        wait_report(store)
        documents=[json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['committed_final_bars_this_run'] for d in documents]==[0,1]
        last=documents[-1]
        receipt=store.db.execute('SELECT receipt_sha256 FROM final_bar_lineage').fetchone()[0]
        assert last['last_receipt_sha256']==receipt
        assert store.db.execute('SELECT count(*) FROM final_bar').fetchone()[0]==1
        with patch.object(service,'utc_ms',return_value=opened+360_000):
            store.ingest(packet(opened),received_ms=opened+360_000)
        wait_report(store)
        assert store._report_state['committed_final_bars_this_run']==1
        # Conflicting duplicate remains committed as an explicit event; its
        # forced report retains the original receipt and does not count a bar.
        with patch.object(service,'utc_ms',return_value=opened+360_001):
            store.ingest(packet(opened,close='100.5'),received_ms=opened+360_001)
        wait_report(store)
        last=json.loads(sorted(root.glob('*.json'))[-1].read_bytes())
        assert last['status']=='HELD' and last['hold_reason']=='FINAL_BAR_CONFLICT'
        assert last['committed_final_bars_this_run']==1
        assert last['last_receipt_sha256']==receipt
    finally:store.close_reporting();store.db.close()


def wait_report(store, seconds=4):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        health=store.reporting_health
        if health['status']!='IN_FLIGHT':return health
        time.sleep(.01)
    raise AssertionError('REPORT_DID_NOT_FINISH')


def test_failed_report_never_rolls_back_source_or_retries_forever(tmp_path):
    root=tmp_path/'reports';root.mkdir()
    with patch.object(service,'utc_ms',return_value=NOW):
        store=service.Store(tmp_path/'feed'/'db.sqlite',bounded_report_root=root)
        store._bounded_reporter.timeout_seconds=3
        store.begin_run(['btcusdt'],3600)
        wait_report(store)
    fixture=tmp_path/'fault.py'
    repo=Path(service.__file__).resolve().parents[2]
    fixture.write_text("import sys,os\n"+
        "sys.path[:0]="+repr([str(repo/'src'),str(repo)])+"\n"+
        "from tools.realtime_market_feed import producer_report as p\n"+
        "def fail(*a,**k):raise RuntimeError('PRIVATE_CALLBACK_SECRET')\n"+
        "p.RealtimeReporter.publish=fail\n"+
        "from aql.optional_report import _worker_main\n"+
        "raise SystemExit(_worker_main(os.getppid()))\n")
    store._bounded_reporter._command=lambda:[sys.executable,'-I',str(fixture)]
    try:
        opened=NOW+300_000
        with patch.object(service,'utc_ms',return_value=opened+60_000):
            assert store.ingest(packet(opened),received_ms=opened+60_000)=='final_bar'
        health=wait_report(store)
        assert health['status']=='DEGRADED'
        assert 'PRIVATE_CALLBACK_SECRET' not in json.dumps(health)
        assert store.db.execute('SELECT count(*) FROM final_bar').fetchone()[0]==1
        assert store.db.execute("SELECT count(*) FROM service_event WHERE kind='PRODUCER_REPORT_BLOCKED'").fetchone()[0]==0
        with patch.object(service,'utc_ms',return_value=opened+120_000):
            store.ingest(packet(opened+60_000),received_ms=opened+120_000)
        assert store._report_blocked is True
        assert store.db.execute('SELECT count(*) FROM final_bar').fetchone()[0]==2
        assert store.reporting_health == health
        assert store._report_sequence == 2
    finally:store.close_reporting();store.db.close()


def test_producer_counter_and_identity_regression_denied(tmp_path):
    p,_=reporter(tmp_path);body=state()
    p.publish(body,observed_ms=NOW,published_ms=NOW)
    changed=state();changed['last_receipt_sha256']='f'*64
    with pytest.raises(ValueError,match='WITHOUT_PROGRESS'):
        p.publish(changed,observed_ms=NOW+300_000,published_ms=NOW+300_000)
    regressed=state();regressed.update(committed_final_bars_this_run=0,last_committed_ms=None,last_final_close_ms=None,last_receipt_sha256=None,last_source_event_sha256=None)
    with pytest.raises(ValueError,match='COUNTER_REGRESSION'):
        p.publish(regressed,observed_ms=NOW+300_000,published_ms=NOW+300_000)


def test_run_stop_is_committed_before_final_report(tmp_path):
    root=tmp_path/'reports';root.mkdir()
    with patch.object(service,'utc_ms',return_value=NOW):
        store=service.Store(tmp_path/'feed'/'db.sqlite',bounded_report_root=root)
        store._bounded_reporter.timeout_seconds=3
        run=store.begin_run(['btcusdt'],3600)
        wait_report(store)
    try:
        with patch.object(service,'utc_ms',return_value=NOW+1):store.end_run(run)
        wait_report(store)
        last=json.loads(sorted(root.glob('*.json'))[-1].read_bytes())
        assert last['status']=='STOPPED' and last['run_stopped'] is True
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()[0]==NOW+1
        assert last['committed_final_bars_this_run']==0
    finally:store.close_reporting();store.db.close()


def test_reporting_import_after_pinned_warehouse_isolation(tmp_path):
    """A pinned historical reader in the same process must not hide the hook."""
    import os
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    code = '''
import pathlib,sys,json
root=pathlib.Path(sys.argv[1]); output=pathlib.Path(sys.argv[2])
sys.path[:0]=[str(root/'.integration/warehouse/src'),str(root)]
import aql.warehouse.engine
from tools.realtime_market_feed.producer_report import RealtimeReporter
output.mkdir()
p=RealtimeReporter(output,output.parent/'protected')
s=dict(run_id='a'*32,code_sha256='b'*64,config_sha256='c'*64,
 committed_final_bars_this_run=0,gaps_detected_this_run=0,last_committed_ms=None,
 last_final_close_ms=None,last_receipt_sha256=None,last_source_event_sha256=None,hold_reason=None)
r=p.publish(s,observed_ms=1800000000000,published_ms=1800000000000)
assert json.loads((output/r['name']).read_bytes())['status']=='UNKNOWN'
'''
    r = subprocess.run([sys.executable,'-B','-c',code,str(root),str(tmp_path/'reports')],
        capture_output=True,text=True,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
    assert r.returncode == 0, r.stderr


def test_missing_optional_root_and_slow_child_never_block_native_commits(tmp_path):
    off=service.Store(tmp_path/'off'/'db.sqlite')
    missing=service.Store(tmp_path/'missing'/'db.sqlite',bounded_report_root=tmp_path/'absent-report-root')
    slow_root=tmp_path/'slow-reports';slow_root.mkdir()
    slow=service.Store(tmp_path/'slow'/'db.sqlite',bounded_report_root=slow_root)
    repo=Path(service.__file__).resolve().parents[2]
    fixture=tmp_path/'slow_worker.py'
    fixture.write_text("import sys,os,time\n"+
        "sys.path[:0]="+repr([str(repo/'src'),str(repo)])+"\n"+
        "from tools.realtime_market_feed import producer_report as p\n"+
        "def slow(*a,**k):time.sleep(10)\n"+
        "p.RealtimeReporter.publish=slow\n"+
        "from aql.optional_report import _worker_main\n"+
        "raise SystemExit(_worker_main(os.getppid()))\n")
    slow._bounded_reporter._command=lambda:[sys.executable,'-I',str(fixture)]
    slow._bounded_reporter.timeout_seconds=.5
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            for store in (off,missing,slow):store.begin_run(['btcusdt'],3600)
        started=time.monotonic()
        with patch.object(service,'utc_ms',return_value=NOW+360_000):
            for store in (off,missing,slow):
                assert store.ingest(packet(NOW+300_000),received_ms=NOW+360_000)=='final_bar'
        assert time.monotonic()-started<.3
        receipts=[store.db.execute('SELECT receipt_json,receipt_sha256 FROM final_bar_lineage').fetchone() for store in (off,missing,slow)]
        assert receipts[0]==receipts[1]==receipts[2]
        assert wait_report(missing)['reason']=='OPTIONAL_REPORT_ROOT_MISSING'
        assert wait_report(slow)['reason']=='OPTIONAL_REPORT_TIMEOUT'
        assert slow._bounded_reporter._process is None
        # Optional failure does not touch or reinterpret the native SQLite error.
        slow.db.close()
        with pytest.raises(Exception,match='closed database'):
            slow.ingest(packet(NOW+360_000),received_ms=NOW+420_000)
    finally:
        for store in (off,missing,slow):
            store.close_reporting();store.db.close()


def test_missing_helper_import_degrades_but_native_runs(tmp_path):
    import importlib.util
    with patch.object(importlib.util,'spec_from_file_location',side_effect=RuntimeError('private import failure')):
        store=service.Store(tmp_path/'feed'/'db.sqlite',bounded_report_root=tmp_path/'reports')
    try:
        assert store.reporting_health=={'status':'DEGRADED','reason':'OPTIONAL_REPORT_HELPER_UNAVAILABLE'}
        with patch.object(service,'utc_ms',return_value=NOW):
            store.begin_run(['btcusdt'],3600)
            store.ingest(packet(NOW),received_ms=NOW+60_000)
        assert store.db.execute('SELECT count(*) FROM final_bar').fetchone()[0]==1
    finally:store.close_reporting();store.db.close()


def test_removed_report_root_degrades_worker_without_stopping_native_ingest(tmp_path):
    root=tmp_path/'reports';root.mkdir()
    with patch.object(service,'utc_ms',return_value=NOW):
        store=service.Store(tmp_path/'feed'/'db.sqlite',bounded_report_root=root)
        store._bounded_reporter.timeout_seconds=3
        store.begin_run(['btcusdt'],3600)
        wait_report(store)
    preserved=root.rename(tmp_path/'initial-reports')
    try:
        opened=NOW+300_000
        with patch.object(service,'utc_ms',return_value=opened+60_000):
            assert store.ingest(packet(opened),received_ms=opened+60_000)=='final_bar'
        failed=wait_report(store)
        assert failed['status']=='DEGRADED'
        with patch.object(service,'utc_ms',return_value=opened+120_000):
            assert store.ingest(packet(opened+60_000),received_ms=opened+120_000)=='final_bar'
        assert store.reporting_health==failed
        assert len(list(preserved.glob('*.json')))==1 and not root.exists()
        assert store.db.execute('SELECT count(*) FROM final_bar_commit_witness').fetchone()==(2,)
    finally:
        store.close_reporting()
        store.db.close()


@pytest.mark.parametrize("budget_exhausted", [False, True])
def test_busy_optional_worker_does_not_lose_committed_terminal_report(tmp_path, caplog, budget_exhausted):
    root = tmp_path / 'reports'; root.mkdir()
    repo = Path(service.__file__).resolve().parents[2]
    entered, release = tmp_path/'entered', tmp_path/'release'
    fixture = tmp_path/'busy.py'
    fixture.write_text(
        'import os,sys,time\nfrom pathlib import Path\n'
        f'sys.path[:0]={list(map(str,[repo/"src",repo]))!r}\n'
        'from tools.realtime_market_feed import producer_report as p\n'
        'from aql.optional_report import _worker_main\n'
        'orig=p.RealtimeReporter.publish\n'
        'def slow(self,*a,**k):\n'
        f'    entered=Path({str(entered)!r}); release=Path({str(release)!r})\n'
        '    if not entered.exists():\n'
        '        entered.touch(); deadline=time.monotonic()+3\n'
        '        while not release.exists() and time.monotonic()<deadline: time.sleep(.002)\n'
        '    return orig(self,*a,**k)\n'
        'p.RealtimeReporter.publish=slow\n'
        'raise SystemExit(_worker_main(os.getppid()))\n')
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    store._bounded_reporter.timeout_seconds = 3
    store._bounded_reporter._command = lambda:[sys.executable,'-I',str(fixture)]
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until=time.monotonic()+2
        while not entered.exists() and time.monotonic()<until: time.sleep(.002)
        assert entered.exists() and store.reporting_health['status']=='IN_FLIGHT'
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()==(NOW+1,)
        assert store.active_run_id is None
        assert list(root.glob('*.json'))==[]
        if budget_exhausted:
            store.close_reporting(timeout_seconds=0)
            assert store.reporting_health['status']=='DEGRADED'
            assert 'OPTIONAL_TERMINAL_REPORT_UNCONFIRMED' in caplog.text
            assert not any(json.loads(p.read_bytes())['run_stopped'] for p in root.glob('*.json'))
            assert store._report_terminal_sequence is None
            assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()==(NOW+1,)
            return
        release.touch()
        store.close_reporting()
        docs=[json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['sequence'] for d in docs]==[0,1]
        assert [d['status'] for d in docs]==['UNKNOWN','STOPPED']
        assert docs[-1]['observation_ms']==NOW+1
        assert docs[-1]['run_stopped'] is True and docs[-1]['operational_24h_accepted'] is False
        assert docs[-1]['orders']==0 and docs[-1]['trading_authority']=='NONE'
        for doc in docs:
            body=dict(doc); digest=body.pop('report_sha256')
            assert digest==hashlib.sha256(reports._canonical(body)).hexdigest()
        assert store.reporting_health['result']['sequence']==1
        store.close_reporting()
        assert len(list(root.glob('*.json')))==2
    finally:
        release.touch(exist_ok=True); store.close_reporting(); store.db.close()


def test_terminal_waits_for_single_worker_exit_without_busy_drops(tmp_path, caplog):
    # Regression for the PUBLISHED-but-thread-alive window flagged in review:
    # a terminal submit inside that window is rejected as busy (dropped += 1)
    # without publishing. The single terminal attempt must first drain the
    # exiting worker, inside the same bounded shutdown budget.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    hold = threading.Event()
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+3
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.002)
        assert reporter.poll()['status'] == 'PUBLISHED'
        while reporter._thread is not None and reporter._thread.is_alive() and time.monotonic() < until:
            time.sleep(.002)
        assert reporter._thread is not None and not reporter._thread.is_alive()
        # Re-open the exact window deterministically: health already PUBLISHED,
        # single worker thread still exiting.
        linger = threading.Thread(target=hold.wait, args=(5,), daemon=True)
        reporter._thread = linger
        linger.start()
        dropped_before = reporter.poll()['dropped']
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        # The native stop commit never waits: the immediate terminal attempt is
        # dropped once as busy, and the stop is already durable in SQLite.
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()==(NOW+1,)
        assert store._report_terminal_sequence is None
        assert reporter.poll()['dropped'] == dropped_before+1
        threading.Timer(.15, hold.set).start()
        store.close_reporting()
        # The bounded drain absorbed the exit window: no further busy drops and
        # exactly one terminal publication, readback-verified.
        assert reporter.poll()['dropped'] == dropped_before+1
        docs=[json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['sequence'] for d in docs]==[0,1]
        assert [d['status'] for d in docs]==['UNKNOWN','STOPPED']
        assert docs[-1]['observation_ms']==NOW+1 and docs[-1]['run_stopped'] is True
        assert docs[-1]['operational_24h_accepted'] is False
        assert docs[-1]['orders']==0 and docs[-1]['trading_authority']=='NONE'
        assert store.reporting_health['result']['sequence']==1
    finally:
        hold.set(); store.close_reporting(); store.db.close()


def test_terminal_not_started_when_drain_consumes_deadline(tmp_path, caplog):
    # Boundary regression: the worker exits exactly as the shutdown budget
    # expires. No new terminal attempt may start, no sequence is recorded, the
    # committed stop time is preserved, and the lane ends DEGRADED, never a
    # false PASS.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+3
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.002)
        assert reporter.poll()['status'] == 'PUBLISHED'
        while reporter._thread is not None and reporter._thread.is_alive() and time.monotonic() < until:
            time.sleep(.002)
        assert reporter._thread is not None and not reporter._thread.is_alive()
        clock = {'now': time.monotonic()}
        class BoundaryWorker:
            def __init__(self): self.alive = True
            def is_alive(self): return self.alive
            def join(self, timeout=None):
                # Exits exactly as the caller's deadline is consumed.
                self.alive = False
                clock['now'] = clock.get('deadline', clock['now']) + .01
        reporter._thread = BoundaryWorker()
        dropped_before = reporter.poll()['dropped']
        with patch.object(service.time, 'monotonic', side_effect=lambda: clock['now']):
            with patch.object(service,'utc_ms',return_value=NOW+1):
                store.end_run(run)
            clock['deadline'] = clock['now'] + 1.5
            store.close_reporting(timeout_seconds=1.5)
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()==(NOW+1,)
        assert store._report_terminal_sequence is None
        assert reporter.poll()['dropped'] == dropped_before+1
        assert store.reporting_health['status'] == 'DEGRADED'
        assert store.reporting_health['reason'] == 'OPTIONAL_TERMINAL_REPORT_UNCONFIRMED'
        assert 'OPTIONAL_TERMINAL_REPORT_UNCONFIRMED' in caplog.text
        docs=[json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['sequence'] for d in docs]==[0]
        assert not any(d.get('run_stopped') for d in docs)
    finally:
        store.close_reporting(); store.db.close()


def test_cleanup_failure_does_not_downgrade_published_terminal(tmp_path, caplog):
    # r273: janitorial cleanup failure is an independent warning; a confirmed
    # publication stands. The readback remains mandatory.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    def boom(*a, **k): raise OSError('simulated cleanup failure')
    reporter._cleanup_namespace = boom
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+4
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter.poll()['status'] == 'PUBLISHED'
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        store.close_reporting()
        health = store.reporting_health
        assert health['status'] == 'PUBLISHED'
        assert health.get('cleanup_status') == 'OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED'
        assert health['result']['sequence'] == 1
        docs = [json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['status'] for d in docs] == ['UNKNOWN','STOPPED']
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone() == (NOW+1,)
    finally:
        store.close_reporting(); store.db.close()


def test_pinned_verdict_survives_cancel_in_post_confirmation_window(tmp_path, caplog):
    # r274 M01: deterministic simulation of a cancel landing in the window
    # AFTER the worker's PUBLISHED response is verified and BEFORE cleanup
    # starts. The pinned verdict must stand; cleanup issues are a separate
    # warning; the independent readback still verifies the file.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    observed = {}
    def window_probe(*a, **k):
        observed['phase'] = reporter._phase
        observed['pinned'] = dict(reporter._published_result or {})
        # Simulate the racy cancel landing in this exact window.
        reporter._failed = True
        reporter._cancel_phase = 'publish'
        raise OSError('simulated cleanup failure')
    reporter = store._bounded_reporter
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+4
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter.poll()['status'] == 'PUBLISHED'
        reporter._cleanup_namespace = window_probe
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        store.close_reporting()
        assert observed['phase'] == 'cleanup'
        assert observed['pinned'].get('status') == 'PUBLISHED'
        health = store.reporting_health
        assert health['status'] == 'PUBLISHED'
        assert health.get('cleanup_status') == 'OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED'
        assert health['result']['sequence'] == 1
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone() == (NOW+1,)
    finally:
        store.close_reporting(); store.db.close()


def test_close_in_done_phase_window_keeps_pinned_publication(tmp_path, caplog):
    # r275 M01-B: deterministic hold of the post-completion window - phase is
    # done, the verdict is pinned, but the worker thread has not exited yet.
    # close(timeout_seconds=0) must keep the confirmed publication.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+4
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter.poll()['status'] == 'PUBLISHED'
        while reporter._phase != 'done' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter._phase == 'done'
        assert (reporter._published_result or {}).get('status') == 'PUBLISHED'
        # Simulate the thread that has finished _run but not yet exited.
        hold = threading.Event()
        lingering = threading.Thread(target=hold.wait, args=(5,), daemon=True)
        reporter._thread = lingering
        lingering.start()
        reporter.close(timeout_seconds=0)
        hold.set()
        health = store.reporting_health
        assert health['status'] == 'PUBLISHED'
        assert health.get('cleanup_status') == 'OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED'
        assert health['result']['sequence'] == 0
    finally:
        hold.set(); store.close_reporting(); store.db.close()


def test_cancel_during_cleanup_keeps_confirmed_publication(tmp_path, caplog):
    # r273: a cleanup subprocess that outlives the close budget is cancelled,
    # surfaces as its own warning, and never consumes the terminal confirmation.
    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    reporter = store._bounded_reporter
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run = store.begin_run(['btcusdt'],3600)
        until = time.monotonic()+4
        while reporter.poll()['status'] != 'PUBLISHED' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter.poll()['status'] == 'PUBLISHED'
        def slow_cleanup(root, token, ownership, protected_roots):
            proc = subprocess.Popen([sys.executable, '-I', '-c', 'import time;time.sleep(30)'])
            with reporter._lock:
                reporter._process = proc
            try:
                proc.wait(timeout=10)
                if proc.returncode is not None and proc.returncode != 0:
                    raise OSError('cleanup killed')
            finally:
                if proc.poll() is None:
                    proc.kill()
        reporter._cleanup_namespace = slow_cleanup
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        # Deterministic on any platform speed: close only once the terminal
        # worker has finished publishing and entered the cleanup phase.
        until = time.monotonic()+6
        while reporter._phase != 'cleanup' and time.monotonic() < until:
            time.sleep(.005)
        assert reporter._phase == 'cleanup'
        store.close_reporting()
        health = store.reporting_health
        assert health['status'] == 'PUBLISHED'
        assert health.get('cleanup_status') == 'OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED'
        assert health['result']['sequence'] == 1
        docs = [json.loads(p.read_bytes()) for p in sorted(root.glob('*.json'))]
        assert [d['status'] for d in docs] == ['UNKNOWN','STOPPED']
        assert docs[-1]['run_stopped'] is True
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone() == (NOW+1,)
        assert docs[-1]['orders'] == 0 and docs[-1]['trading_authority'] == 'NONE'
    finally:
        store.close_reporting(); store.db.close()


def _assert_ntfs(path):
    # Test-only filesystem check. Use the volume containing the actual report.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    volume = ctypes.create_unicode_buffer(32768)
    fs = ctypes.create_unicode_buffer(32)
    volume_path = kernel.GetVolumePathNameW
    volume_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    volume_path.restype = wintypes.BOOL
    info = kernel.GetVolumeInformationW
    info.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                     *[ctypes.POINTER(wintypes.DWORD)] * 3, wintypes.LPWSTR, wintypes.DWORD]
    info.restype = wintypes.BOOL
    if not volume_path(str(path), volume, len(volume)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not info(volume.value, None, 0, None, None, None, fs, len(fs)):
        raise ctypes.WinError(ctypes.get_last_error())
    assert fs.value.upper() == 'NTFS', fs.value


@pytest.mark.parametrize('variant', ['same_birthtime', 'different_birthtime', 'missing_birthtime',
                                     'device', 'inode', 'handle_ctime_drift', 'path_ctime_drift',
                                     'path_replaced', 'link_count', 'reparse', 'oversize',
                                     'timestamp', 'sequence', 'deadline', 'posix_ctime'])
def test_terminal_readback_metadata_comparisons(tmp_path, monkeypatch, variant):
    import os
    from types import SimpleNamespace

    root = tmp_path / 'reports'; root.mkdir()
    store = service.Store(tmp_path/'feed'/'db.sqlite', bounded_report_root=root)
    try:
        with patch.object(service, 'utc_ms', return_value=NOW):
            run = store.begin_run(['btcusdt'], 3600)
        assert wait_report(store)['status'] == 'PUBLISHED'
        with patch.object(service, 'utc_ms', return_value=NOW + 1):
            store.end_run(run)
        health = wait_report(store)
        assert health['status'] == 'PUBLISHED'
        target = root / health['result']['name']
        original_lstat = Path.lstat
        path_stat = target.lstat()
        with target.open('rb') as stream:
            handle_stat = os.fstat(stream.fileno())
        names = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_mode', 'st_nlink')
        path_meta = dict((n, getattr(path_stat, n)) for n in names)
        fd_meta = dict((n, getattr(handle_stat, n)) for n in names)
        path_meta.update(st_ctime_ns=100, st_birthtime_ns=100, st_file_attributes=0)
        fd_meta.update(st_ctime_ns=200, st_birthtime_ns=100, st_file_attributes=0)
        lstat_calls = fstat_calls = 0

        def lstat(path, *args, **kwargs):
            nonlocal lstat_calls
            if path != target:
                return original_lstat(path, *args, **kwargs)
            lstat_calls += 1
            meta = dict(path_meta)
            if lstat_calls > 1 and variant == 'path_ctime_drift':
                meta['st_ctime_ns'] += 1
            if lstat_calls > 1 and variant == 'path_replaced':
                meta['st_ino'] += 1
            return SimpleNamespace(**meta)

        def fstat(fd):
            nonlocal fstat_calls
            fstat_calls += 1
            meta = dict(fd_meta)
            if variant == 'different_birthtime': meta['st_birthtime_ns'] += 1
            if variant == 'missing_birthtime': del meta['st_birthtime_ns']
            if variant == 'device': meta['st_dev'] += 1
            if variant == 'inode': meta['st_ino'] += 1
            if variant == 'handle_ctime_drift' and fstat_calls > 1: meta['st_ctime_ns'] += 1
            if variant == 'link_count': meta['st_nlink'] = 2
            if variant == 'reparse': meta['st_file_attributes'] = 1024
            if variant == 'oversize': meta['st_size'] = 8193
            return SimpleNamespace(**meta)

        with monkeypatch.context() as m:
            m.setattr(service, '_WINDOWS', variant != 'posix_ctime')
            m.setattr(Path, 'lstat', lstat)
            m.setattr(os, 'fstat', fstat)
            if variant == 'timestamp':
                m.setattr(store, '_report_terminal_observed_ms', NOW + 2)
            if variant == 'sequence':
                health['result']['sequence'] += 1
            deadline = time.monotonic() + (-1 if variant == 'deadline' else 1.5)
            assert store._terminal_report_verified(health, deadline) is (variant == 'same_birthtime')
    finally:
        store.close_reporting(); store.db.close()


@pytest.mark.parametrize('defect', ['missing', 'changed', 'wrong_ack', 'bad_inner_seal', 'blocked_read', 'verified'])
def test_terminal_publication_requires_parent_readback(tmp_path, caplog, defect):
    root=tmp_path/'reports';root.mkdir()
    store=service.Store(tmp_path/'feed'/'db.sqlite',bounded_report_root=root)
    try:
        with patch.object(service,'utc_ms',return_value=NOW):
            run=store.begin_run(['btcusdt'],3600)
        assert wait_report(store)['status']=='PUBLISHED'
        with patch.object(service,'utc_ms',return_value=NOW+1):
            store.end_run(run)
        health=wait_report(store)
        assert health['status']=='PUBLISHED'
        path=root/health['result']['name']; original=path.read_bytes()
        if defect=='missing': path.unlink()
        if defect=='changed': path.write_bytes(original+b' ')
        if defect=='wrong_ack':
            health['result']['name']='wrong.json'
            store._bounded_reporter.poll=lambda:health
        if defect=='bad_inner_seal':
            doc=json.loads(original); doc['report_sha256']='0'*64
            raw=reports._canonical(doc); path.write_bytes(raw)
            health['result']['sha256']=hashlib.sha256(raw).hexdigest()
            store._bounded_reporter.poll=lambda:health
        if defect=='blocked_read':
            import threading
            release = threading.Event()
            original_check = store._terminal_report_verified
            def delayed(*args):
                release.wait(2)
                return original_check(*args)
            store._terminal_report_verified = delayed
            started = time.monotonic()
            try: store.close_reporting(timeout_seconds=.1)
            finally: release.set()
            assert time.monotonic() - started < .7
        else:
            store.close_reporting()
        if defect=='verified':
            if sys.platform == 'win32':
                _assert_ntfs(path)
            assert store.reporting_health['status']=='PUBLISHED' and path.read_bytes()==original
        else:
            assert store.reporting_health['status']=='DEGRADED'
            assert store.reporting_health['reason']=='OPTIONAL_TERMINAL_REPORT_UNCONFIRMED'
            assert 'OPTIONAL_TERMINAL_REPORT_UNCONFIRMED' in caplog.text
        assert store.db.execute('SELECT stopped_ms FROM service_run').fetchone()==(NOW+1,)
    finally:store.close_reporting();store.db.close()
