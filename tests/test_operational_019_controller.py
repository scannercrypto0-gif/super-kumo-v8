"""Generated controller isolation, no Windows/source/network operations."""
import io
import json
import os
import queue
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import atlas_operational_016_host as host


class Observer:
    def __init__(self,mode):
        line=('malformed-json\n' if mode=='malformed' else
              json.dumps(dict(status='REFRESH_PUBLISHED_REPORT_ONLY',state='STALE'))+'\n' if mode=='stale' else '')
        self.stdout=io.StringIO(line);self.returncode=17 if mode=='crash' else None
        self.terminated=0
    def poll(self):return self.returncode
    def terminate(self):self.terminated+=1;self.returncode=-15
    def kill(self):self.returncode=-9
    def wait(self,timeout=None):return self.returncode


@pytest.mark.parametrize('mode',['off','stale','malformed','timeout','crash'])
def test_optional_monitor_faults_do_not_block_owned_source_or_finalization(mode):
    observer=Observer(mode);ticks=[];events=[]
    child=SimpleNamespace(poll=lambda:None)
    def final_tick(state):
        ticks.append(len(ticks))
        if len(ticks)==6:
            state.update(attempted=True,result={'status':'SOURCE_FINAL_EVIDENCE_COLLECTED','sha256':'a'*64})
    def start():return observer
    state=host.observe_native_child(child,final_tick=final_tick,
        start_monitor=None if mode=='off' else start,notify=events.append,
        wait=lambda _:time.sleep(.005))
    assert len(ticks)==6 and state['result']['sha256']=='a'*64
    assert all(v.get('source_restarted') in (None,False) for v in events)
    assert state['mcp_status']==('MCP_OFF' if mode=='off' else 'MCP_STALE' if mode=='stale' else
        'MCP_STARTING' if mode=='timeout' else 'MCP_DEGRADED')
    if mode!='off':assert observer.returncode is not None


def test_hung_optional_start_and_failed_status_sink_do_not_block_finalizer():
    child=SimpleNamespace(poll=lambda:None);ticks=[];released=threading.Event()
    def start():released.wait(.1);raise OSError('GENERATED_MISSING_OPTIONAL_RUNTIME')
    def tick(state):
        ticks.append(1)
        if len(ticks)==3:state.update(attempted=True,result={'status':'SOURCE_FINAL_EVIDENCE_COLLECTED'})
    def failed_status(value):raise OSError('GENERATED_STATUS_SINK_FAILURE')
    before=time.monotonic()
    result=host.observe_native_child(child,final_tick=tick,start_monitor=start,notify=failed_status,
        wait=lambda _:time.sleep(.005))
    assert time.monotonic()-before<.1 and result['attempted']
    released.set()


def test_quiescence_timeout_does_not_open_database_or_relaunch():
    clock=[0]
    result=host.observe_native_child(SimpleNamespace(poll=lambda:0),final_tick=lambda state:None,
        monotonic=lambda:clock[0],wait=lambda _:clock.__setitem__(0,clock[0]+100))
    assert result['result']['reason']=='HOST_FINAL_CIM_QUIESCENCE_UNPROVEN'


def test_native_host_import_has_no_mcp_monitor_or_daily_status_dependency():
    code='''
import importlib.abc,sys
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname in {'atlas_mcp_pilot','atlas_mcp_refresh','atlas_operational_016','atlas_daily_status','atlas_producer_report_adapter'}:
   raise AssertionError('OPTIONAL_MCP_IMPORTED_BY_NATIVE_CONTROLLER:'+fullname)
sys.meta_path.insert(0,Deny())
import atlas_operational_016_host as host
assert host.operational is None and host.daily_status is None
print('NATIVE_CONTROLLER_IMPORT_INDEPENDENT')
'''
    env={**os.environ,'PYTHONPATH':os.pathsep.join((str(ROOT/'tools'),str(ROOT/'src'),str(ROOT)))}
    result=subprocess.run([sys.executable,'-B','-c',code],env=env,cwd=ROOT,capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr


def test_native_run_identity_uses_only_one_quiescent_exact_run(tmp_path):
    from tools.realtime_market_feed.service import Store,PRODUCER_CODE_SHA256
    capture=tmp_path/'capture';store=Store(capture/'market-feed.sqlite')
    run=store.begin_run(['btcusdt'],86400)
    config=store.db.execute('select config_sha256 from service_run').fetchone()[0]
    store.end_run(run);store.db.close()
    pins=dict(code_sha256=PRODUCER_CODE_SHA256,config_sha256=config)
    before=host.source_digest_manifest(capture)
    with host.detached_native_source(capture) as (copy,manifest):
        assert host.native_run_identity(copy,pins)==run
        assert manifest['source_files']==before
    assert host.source_digest_manifest(capture)==before
    with pytest.raises(ValueError,match='RUN_BINDING'):
        with host.detached_native_source(capture) as (copy,_):
            host.native_run_identity(copy,dict(pins,code_sha256='f'*64))
    with sqlite3.connect(capture/'market-feed.sqlite') as db:
        db.execute('INSERT INTO service_run SELECT ?,producer_code_sha256,symbols_json,requested_observe_seconds,started_ms,stopped_ms,config_sha256,source_id,started_monotonic_ms,stopped_monotonic_ms FROM service_run LIMIT 1',('f'*32,))
    with pytest.raises(ValueError,match='RUN_AMBIGUOUS'):
        with host.detached_native_source(capture) as (copy,_):host.native_run_identity(copy,pins)


def test_native_finalizer_checks_cim_before_identity_or_verifier(tmp_path,monkeypatch):
    calls=[];events=[];state={};child=SimpleNamespace(poll=lambda:0)
    monkeypatch.setattr(host,'feed_processes',lambda:[91])
    monkeypatch.setattr(host,'native_run_identity',lambda *a:calls.append(a))
    host.finalize_native_source_once(state,child,tmp_path,tmp_path,{},'a'*40,events.append)
    assert not calls and not state and events[-1]['status']=='SOURCE_FINAL_WAIT_FOR_CIM_QUIESCENCE'


def test_optional_bundle_can_contain_native_evidence_without_fake_monitor_pairs(tmp_path):
    import zipfile
    proof=tmp_path/'proof';proof.mkdir();capture=tmp_path/'capture';capture.mkdir()
    native=capture/'native.json';host.new_json(native,{'verification':{'verified_at_ms':123}})
    host.new_json(proof/'deployment.json',{'source_launches':1})
    source=dict(path=str(native),sha256=host.wd.digest(native.read_bytes()))
    claim=tmp_path/'claim.json';host.new_json(claim,{'source_launches':1})
    host.new_json(capture/'final-source-result.json',{'status':'SOURCE_FINAL_EVIDENCE_COLLECTED'})
    result=host.fixed_final_bundle(proof,capture,source,claim,monitor_optional=True)
    with zipfile.ZipFile(result['path']) as archive:
        manifest=json.loads(archive.read('bundle-manifest.json'))
        assert manifest['monitor_evidence_complete'] is False
        assert manifest['monitor_frozen_pairs']==0
        assert 'two-cycles.json' in manifest['monitor_missing_artifacts']
        assert not any(n.startswith('acceptance/') for n in archive.namelist())
    assert result['operational_accepted'] is False


def test_quiescent_uncheckpointed_wal_is_copied_without_touching_source(tmp_path):
    capture=tmp_path/'retained-wal';result_path=tmp_path/'identity.json'
    code="""
import json,os,sys
from tools.realtime_market_feed.service import Store,PRODUCER_CODE_SHA256
from pathlib import Path
s=Store(Path(sys.argv[1])/'market-feed.sqlite')
r=s.begin_run(['btcusdt'],86400);s.end_run(r)
c=s.db.execute('select config_sha256 from service_run').fetchone()[0]
Path(sys.argv[2]).write_text(json.dumps(dict(run=r,code_sha256=PRODUCER_CODE_SHA256,config_sha256=c)))
os._exit(0)
"""
    subprocess.run([sys.executable,'-B','-c',code,str(capture),str(result_path)],check=True,timeout=10,cwd=ROOT)
    data=json.loads(result_path.read_text());pins={k:data[k] for k in ('code_sha256','config_sha256')}
    before=host.source_digest_manifest(capture)
    assert any(x['name'].endswith('-wal') and x['bytes']>0 for x in before)
    with host.detached_native_source(capture) as (copy,manifest):
        assert host.source_digest_manifest(copy)==before
        assert host.native_run_identity(copy,pins)==data['run']
        assert manifest['source_files']==before
    assert host.source_digest_manifest(capture)==before
    assert not list(capture.glob('.native-final-*'))


def test_detached_copy_rejects_source_mutation_and_cleans_owned_temp(tmp_path):
    capture=tmp_path/'capture';capture.mkdir();db=capture/'market-feed.sqlite';db.write_bytes(b'original')
    with pytest.raises(ValueError,match='HOST_FINAL_SOURCE_CHANGED'):
        with host.detached_native_source(capture) as (copy,_):
            assert (copy/db.name).read_bytes()==b'original'
            db.write_bytes(b'tampered')
    assert not list(capture.glob('.native-final-*'))


def test_detached_copy_rejects_tampered_copy_before_sqlite(tmp_path,monkeypatch):
    capture=tmp_path/'capture';capture.mkdir();db=capture/'market-feed.sqlite';db.write_bytes(b'original')
    original=host.source_digest_manifest
    def corrupt_copy(path):
        if Path(path).name.startswith('.native-final-'):
            (Path(path)/db.name).write_bytes(b'tampered')
        return original(path)
    monkeypatch.setattr(host,'source_digest_manifest',corrupt_copy)
    with pytest.raises(ValueError,match='HOST_FINAL_COPY_DIGEST'):
        with host.detached_native_source(capture):pytest.fail('invalid copy yielded')
    assert db.read_bytes()==b'original' and not list(capture.glob('.native-final-*'))


def test_native_finalizer_uses_unchanged_verifier_on_detached_actual_store(tmp_path,monkeypatch):
    from tools.realtime_market_feed.service import Store,PRODUCER_CODE_SHA256
    capture=tmp_path/'capture';store=Store(capture/'market-feed.sqlite')
    run=store.begin_run(['btcusdt'],86400);store.end_run(run)
    pins=dict(code_sha256=PRODUCER_CODE_SHA256,config_sha256=store.db.execute('select config_sha256 from service_run').fetchone()[0])
    store.db.close();before=host.source_digest_manifest(capture)
    monkeypatch.setattr(host,'feed_processes',lambda:[])
    monkeypatch.setattr(host,'validate_checkout',lambda *args:None)
    state={};events=[]
    host.finalize_native_source_once(state,SimpleNamespace(poll=lambda:0),capture,ROOT,pins,'a'*40,events.append)
    assert state['result']['status']=='SOURCE_FINAL_EVIDENCE_COLLECTED',state
    result=state['result'];body=json.loads(Path(result['path']).read_text())
    assert body['run']['run_id']==run
    assert body['verification']['verified_at_ms']==result['verified_at_ms']
    assert result['source_snapshot_manifest']['source_files']==before
    assert host.source_digest_manifest(capture)==before
    assert result['operational_accepted'] is False
    assert not list(capture.glob('.native-final-*'))


def test_source_finalization_closes_monitor_during_handoff(monkeypatch):
    entering_handoff = threading.Event()
    release_handoff = threading.Event()
    cleanup_reached = threading.Event()
    finished = threading.Event()
    monitor = object()
    stopped = []
    results = []

    class PausedHandoff(queue.Queue):
        def put_nowait(self, value):
            if self.maxsize == 1:
                entering_handoff.set()
                assert release_handoff.wait(5)
            super().put_nowait(value)

    class HandoffLock:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            if self.lock.locked():
                cleanup_reached.set()
            self.lock.acquire()

        def __exit__(self, *_):
            self.lock.release()

    monkeypatch.setattr(host, 'queue', SimpleNamespace(
        Queue=PausedHandoff, Empty=queue.Empty, Full=queue.Full))
    monkeypatch.setattr(host, 'threading', SimpleNamespace(
        Thread=threading.Thread, Event=threading.Event, Lock=HandoffLock))
    monkeypatch.setattr(host, 'stop_owned_monitor',
                        lambda process: stopped.append(process) if process is not None else None)

    def final_tick(state):
        assert entering_handoff.wait(5)
        state['attempted'] = True

    def observe():
        try:
            results.append(host.observe_native_child(
                SimpleNamespace(poll=lambda: 0), final_tick=final_tick,
                start_monitor=lambda: monitor))
        finally:
            finished.set()

    controller = threading.Thread(target=observe)
    controller.start()
    try:
        assert cleanup_reached.wait(5), 'cleanup returned before claiming late monitor'
        assert not finished.is_set()
    finally:
        release_handoff.set()
        controller.join(5)
    assert results[0]['attempted']
    assert stopped == [monitor]


def test_native_finalizer_never_publishes_if_real_wal_changes_during_verification(tmp_path,monkeypatch):
    from tools.realtime_market_feed.service import Store,PRODUCER_CODE_SHA256
    capture=tmp_path/'capture'
    store=Store(capture/'market-feed.sqlite')
    run=store.begin_run(['btcusdt'],86400)
    store.end_run(run)
    pins=dict(code_sha256=PRODUCER_CODE_SHA256,config_sha256=store.db.execute('select config_sha256 from service_run').fetchone()[0])
    store.db.close()
    monkeypatch.setattr(host,'feed_processes',lambda:[])
    monkeypatch.setattr(host,'validate_checkout',lambda *args:None)
    original=host.collect_final_source
    def verify_then_write(*args,**kwargs):
        result=original(*args,**kwargs)
        with sqlite3.connect(capture/'market-feed.sqlite') as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute("INSERT INTO service_event(kind,detail,at_ms) VALUES('GENERATED_RACE','test',1)")
        assert (capture/'market-feed.sqlite-wal').exists()
        return result
    monkeypatch.setattr(host,'collect_final_source',verify_then_write)
    state={};events=[]
    host.finalize_native_source_once(state,SimpleNamespace(poll=lambda:0),capture,ROOT,pins,'a'*40,events.append)
    assert state['result']['reason']=='HOST_FINAL_SOURCE_CHANGED'
    assert not state['result']['operational_accepted']
    assert not list(capture.glob('source-final-*.json'))
    assert not list(capture.glob('.native-final-*'))


def test_retained_daily_tick_waits_and_replays_without_duplicate_source(tmp_path, monkeypatch):
    from hashlib import sha256

    from tests.test_warehouse import DAY, START, fixture, warehouse
    from tools.realtime_market_feed import continuous_daily

    tick = continuous_daily.tick

    roots = {name: tmp_path / name for name in ("archive", "report", "policy", "protected")}
    for root in roots.values():
        root.mkdir()
    wh = warehouse(tmp_path / "warehouse")
    with wh.writer():
        pass
    monkeypatch.setattr(continuous_daily, "HistoricalWarehouse", lambda root: warehouse(root))
    archive = roots["archive"] / "BTCUSDT-1m-2024-01-01.zip"
    raw, checksum = fixture()
    policy = dict(
        schema="aql.continuous-retained-daily.v1", trading_authority="NONE",
        rights_reference="GENERATED", custody_reference="GENERATED", source_day_ms=START,
        valid_until_ms=START + 2 * DAY, archive=str(archive),
        holdout_start_ms=1795392000000, forward_partition=None,
        zip_sha256=sha256(raw).hexdigest(), checksum_sha256=sha256(checksum).hexdigest(),
        warehouse_root=str(wh.root), report_root=str(roots["report"]),
        protected_roots=[str(roots["protected"])],
    )
    policy_path = roots["policy"] / "daily.json"
    config = json.dumps(policy).encode()
    policy_path.write_bytes(config)
    pin = sha256(config).hexdigest()
    assert tick(policy_path, pin, now_ms=START + DAY)["status"] == "WAIT_DAILY_PUBLICATION"
    assert not list(roots["report"].iterdir())
    archive.write_bytes(raw)
    archive.with_name(archive.name + ".CHECKSUM").write_bytes(checksum)
    first = tick(policy_path, pin, now_ms=START + DAY)
    replay = tick(policy_path, pin, now_ms=START + DAY + 1000)
    assert first == replay
    assert first["orders"] == 0
    assert len(list(roots["report"].glob("daily-*.json"))) == 1
    assert len(wh.report()["registry"]["sources"]) == 1
    blocked = json.dumps({**policy, "holdout_start_ms": START}).encode()
    policy_path.write_bytes(blocked)
    with pytest.raises(ValueError, match="CONTINUOUS_DAILY_HOLDOUT_SCOPE"):
        tick(policy_path, sha256(blocked).hexdigest(), now_ms=START + DAY)

    forward_day = 1795392000000
    forward_archive = roots["archive"] / "BTCUSDT-1m-2026-11-23.zip"
    key = "data/spot/daily/klines/BTCUSDT/1m/" + forward_archive.name
    raw, checksum = fixture(start=forward_day, key=key, unit=1000)
    forward_archive.write_bytes(raw)
    forward_archive.with_suffix(".zip.CHECKSUM").write_bytes(checksum)
    forward = json.dumps({
        **policy, "source_day_ms": forward_day, "valid_until_ms": forward_day + 2 * DAY,
        "warehouse_root": None, "archive": str(forward_archive),
        "zip_sha256": sha256(raw).hexdigest(), "checksum_sha256": sha256(checksum).hexdigest(),
        "forward_partition": {"dataset_id": "ATLAS-FORWARD-GENERATED", "earliest_open_ms": forward_day},
    }).encode()
    policy_path.write_bytes(forward)
    notice = tick(policy_path, sha256(forward).hexdigest(), now_ms=forward_day + DAY)
    assert notice["status"] == "FORWARD_DAILY_RETAINED_VERIFIED"
    assert notice["warehouse_status"] == "UNCHANGED"
    assert notice["source_class"] == "RETROSPECTIVE_NON_PIT"
    assert len(wh.report()["registry"]["sources"]) == 1
