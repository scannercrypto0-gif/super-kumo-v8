"""Mocked Windows handoff safety checks; never touch an owner host or source."""
import io
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import atlas_operational_016_host as host
# Existing legacy016 qualification fixture explicitly initializes its optional stack.
host._monitor_module()
from tools.realtime_market_feed.producer_report import RealtimeReporter


def samples(count=4, *, leap=0, offset='.02', delay='.04'):
    return '\n'.join(f'''12:00:00, d:+{delay}s o:+{offset}s
Leap Indicator: {leap}(no warning)
Root Delay: 0x0000.0010 (+0.010s)
Root Dispersion: 0x0000.0001 (0.001s)''' for _ in range(count))


def test_exact_clock_formula_with_four_packet_samples():
    value = host.parse_clock(samples())
    assert value['uncertainty_ms'] == math.ceil(20 + 1000 * (.02 + .04 / 2 + .010 / 2 + .001))
    assert value['scope'] == 'STARTUP_ONLY'


@pytest.mark.parametrize('text', [samples(3), samples(leap=3), samples(offset='1.0'), ''])
def test_missing_unsynced_or_uncertain_clock_refused(text):
    with pytest.raises(ValueError, match='HOST_CLOCK_'):
        host.parse_clock(text)


def test_clock_retries_at_most_three_without_system_clock_changes(monkeypatch):
    calls = []; events = []
    def failed(args, **kwargs):
        calls.append((args, kwargs)); raise ValueError('HOST_CHILD_PREFLIGHT_FAILED')
    monkeypatch.setattr(host, 'run_checked', failed)
    with pytest.raises(ValueError, match='HOST_CLOCK_PREFLIGHT_BLOCKED'):
        host.qualified_clock(events.append)
    assert len(calls) == len(events) == 3
    assert all(x[1]['timeout'] == 15 and '/stripchart' in x[0] for x in calls)
    assert all('/resync' not in x[0] and '/config' not in x[0] for x in calls)


def test_cim_query_returns_only_pids_and_uses_no_mutator(monkeypatch):
    calls = []
    def read(args, **kwargs):
        calls.append(args); return '[123,456]'
    monkeypatch.setattr(host, 'run_checked', read)
    assert host.feed_processes() == [123, 456]
    command = calls[0][-1]
    assert 'Get-CimInstance Win32_Process' in command and 'CommandLine' in command
    assert 'Stop-Process' not in command and 'Start-Process' not in command
    assert 'ConvertTo-Json -InputObject $p' in command


@pytest.mark.parametrize('raw', ['null', '{}', '[true]', '[-1]'])
def test_incomplete_cim_result_is_blocked(monkeypatch, raw):
    monkeypatch.setattr(host, 'run_checked', lambda *a, **kw: raw)
    with pytest.raises(ValueError, match='HOST_CIM_RESULT_INVALID'):
        host.feed_processes()


def test_child_preflight_failure_redacts_stderr(monkeypatch):
    monkeypatch.setattr(host.subprocess, 'run', lambda *a, **kw: SimpleNamespace(
        returncode=2, stdout='', stderr='private-path-and-arguments'))
    with pytest.raises(ValueError, match='^HOST_CHILD_PREFLIGHT_FAILED$'):
        host.run_checked(['not-executed'])


def test_checkout_requires_exact_head_and_clean_tools_src(monkeypatch, tmp_path):
    values = iter(['a'*40, ' M tools/changed.py'])
    monkeypatch.setattr(host, 'run_checked', lambda *a, **kw: next(values))
    with pytest.raises(ValueError, match='HOST_CODE_NOT_CLEAN'):
        host.validate_checkout(tmp_path, 'a'*40)
    with pytest.raises(ValueError, match='HOST_COMMIT_REQUIRED'):
        host.validate_checkout(tmp_path, 'main')


def test_durable_source_claim_is_create_only_and_never_replaced(tmp_path):
    target = tmp_path / 'claim.json'
    body = dict(authorization_ref=host.SOURCE_AUTH, source_launches=1)
    host.new_json(target, body); original = target.read_bytes()
    with pytest.raises(FileExistsError): host.new_json(target, dict(source_launches=2))
    assert target.read_bytes() == original


def test_direct_input_inventory_is_bounded_and_does_not_recurse(tmp_path):
    (tmp_path / 'directory').mkdir(); (tmp_path / 'directory' / 'not-read.sqlite').touch()
    assert len(host.direct_inventory(tmp_path)) == 1
    for index in range(512): (tmp_path / str(index)).touch()
    with pytest.raises(ValueError, match='HOST_REPORT_ENTRY_BOUND'):
        host.direct_inventory(tmp_path)


def report(tmp_path, run='c'*32):
    root = tmp_path / 'reports'; root.mkdir()
    protected = tmp_path / 'capture'; protected.mkdir()
    reporter = RealtimeReporter(root, protected)
    state = dict(run_id=run, code_sha256='a'*64, config_sha256='b'*64,
        committed_final_bars_this_run=0, gaps_detected_this_run=0, last_committed_ms=None,
        last_final_close_ms=None, last_receipt_sha256=None, last_source_event_sha256=None,
        run_stopped=False, hold_reason=None)
    result = reporter.publish(state, observed_ms=1000, published_ms=1000)
    return root, root / result['name']


def test_startup_report_binds_current_launch_file_run_and_external_pins(tmp_path, monkeypatch):
    root, path = report(tmp_path)
    monkeypatch.setattr(host, 'utc_ms', lambda: 1100)
    proof, digest = host.startup_report(root, dict(code_sha256='a'*64, config_sha256='b'*64),
        900, SimpleNamespace(pid=5), lambda x: None)
    assert proof['run_id'] == 'c'*32 and digest == host.wd.digest(path.read_bytes())


def test_startup_file_run_mismatch_and_code_pin_fail_closed(tmp_path, monkeypatch):
    root, path = report(tmp_path)
    monkeypatch.setattr(host, 'utc_ms', lambda: 1100)
    with pytest.raises(ValueError, match='EXTERNAL_PIN'):
        host.startup_report(root, dict(code_sha256='d'*64, config_sha256='b'*64),
            900, SimpleNamespace(pid=5), lambda x: None)
    path.rename(root / ('realtime-' + 'd'*32 + '-000000.json'))
    with pytest.raises(ValueError, match='HOST_STARTUP_SCOPE'):
        host.startup_report(root, dict(code_sha256='a'*64, config_sha256='b'*64),
            900, SimpleNamespace(pid=5), lambda x: None)


def test_old_startup_is_not_bound_to_new_launch_and_dead_child_is_blocked(tmp_path, monkeypatch):
    root, path = report(tmp_path)
    monkeypatch.setattr(host, 'utc_ms', lambda: 2100)
    with pytest.raises(ValueError, match='HOST_SOURCE_EXITED_BEFORE_REPORT'):
        host.startup_report(root, dict(code_sha256='a'*64, config_sha256='b'*64),
            2000, SimpleNamespace(pid=5, poll=lambda: 1), lambda x: None)


def test_clock_uncertainty_is_terminal_not_retried(monkeypatch):
    calls = []; events = []
    def read(args, **kwargs): calls.append(args); return samples(offset='1.0')
    monkeypatch.setattr(host, 'run_checked', read)
    with pytest.raises(ValueError, match='^HOST_CLOCK_UNCERTAINTY$'):
        host.qualified_clock(events.append)
    assert len(calls) == len(events) == 1


def test_monitor_stderr_is_drained_but_retained_bytes_are_bounded(tmp_path):
    path = tmp_path / 'stderr'; state = dict(observed_bytes=0, retained_bytes=0)
    stream = io.BytesIO(b'x' * 100000)
    host.bounded_stderr(stream, path, state, limit=8192)
    assert path.stat().st_size == state['retained_bytes'] == 8192
    assert state['observed_bytes'] == 100000 and stream.closed


def test_full_orchestration_waits_claims_once_and_resumes_only_monitor(tmp_path,monkeypatch):
    import os
    import hashlib
    base=tmp_path/'mcp';inp=base/'input';inp.mkdir(parents=True)
    runtime=tmp_path/'runtime'/'env'/'Scripts'/'python.exe';runtime.parent.mkdir(parents=True);runtime.write_bytes(b'fixture')
    atlas=tmp_path/'atlas';atlas.mkdir()
    pin=hashlib.sha256(b'{}').hexdigest();(inp/(pin+'.json')).write_bytes(b'{}')
    monkeypatch.setattr(host,'BASE',base);monkeypatch.setattr(host,'WAREHOUSE',tmp_path/'warehouse')
    monkeypatch.setattr(host,'OLD_CAPTURE',tmp_path/'old-capture');monkeypatch.setattr(host,'HISTORY',pin)
    actual_path=Path
    monkeypatch.setattr(host,'Path',lambda value:atlas if str(value)=='E:/ATLAS' else actual_path(value))
    platform=SimpleNamespace(**{k:getattr(os,k) for k in dir(os) if not k.startswith('__')})
    platform.name='nt';monkeypatch.setattr(host,'os',platform)
    monkeypatch.setattr(host,'sys',SimpleNamespace(executable=str(runtime),version_info=(3,12,0)))
    checks=[];monkeypatch.setattr(host,'validate_checkout',lambda *a:checks.append(a))
    monkeypatch.setattr(host.shutil,'disk_usage',lambda p:SimpleNamespace(free=300_000_000_000))
    ticks=[0.0]
    monkeypatch.setattr(host,'time',SimpleNamespace(monotonic=lambda:ticks[0],
        monotonic_ns=lambda:int(ticks[0]*1e9),
        time=lambda:1_800_000_000+ticks[0],time_ns=lambda:int((1_800_000_000+ticks[0])*1e9),
        sleep=lambda seconds:ticks.__setitem__(0,ticks[0]+seconds)))
    process_states=iter([[111,112],[],[]])
    monkeypatch.setattr(host,'feed_processes',lambda:next(process_states))
    monkeypatch.setattr(host,'qualified_clock',lambda notify:dict(uncertainty_ms=100,checked_ms=host.utc_ms(),scope='STARTUP_ONLY'))
    monkeypatch.setattr(host,'runtime_pins',lambda *a:dict(code_sha256='a'*64,config_sha256='b'*64))
    metadata=[]
    def revalidate(**kw):
        metadata.append(kw)
        return dict(name='new-metadata.json',producer_identity=host.STATUS_ID,producer_pins=dict(
            code_sha256=host.wd.digest(actual_path(host.daily_status.__file__).read_bytes()),config_sha256=host.STATUS_CONFIG))
    monkeypatch.setattr(host.daily_status,'publish_observation',revalidate)
    monkeypatch.setattr(host.early,'build',lambda *a,**kw:dict(profile='EARLY_OBSERVATION'))
    monkeypatch.setattr(host.wd,'host_boot_id',lambda:'fixture')
    def cycles(config,*,cycles,wait,notify):
        assert cycles==2
        wait(300)
        values=[dict(status='REFRESH_PUBLISHED_REPORT_ONLY',sequence=n,mcp_readback=dict(writes_refused=True)) for n in (0,1)]
        for value in values:notify(value)
        return values
    monkeypatch.setattr(host.operational,'monitor',cycles)
    monkeypatch.setattr(host,'controller_exclusive',host.operational.exclusive)
    monkeypatch.setattr(host,'freeze_acceptance',lambda *a:dict(pair_file='generated-orchestration-mock-only.json'))
    monkeypatch.setattr(host,'startup_report',lambda *a:(dict(run_id='c'*32),'d'*64))
    launches=[]
    source=SimpleNamespace(pid=201,poll=lambda:None)
    resumed=dict(status='REFRESH_PUBLISHED_REPORT_ONLY',sequence=2,mcp_readback=dict(writes_refused=True))
    monitor=SimpleNamespace(pid=202,poll=lambda:0,stdout=io.StringIO(json.dumps(resumed)+'\n'),stderr=io.StringIO(''))
    def popen(args,**kw):
        launches.append((args,kw));return source if len(launches)==1 else monitor
    monkeypatch.setattr(host.subprocess,'Popen',popen)
    args=SimpleNamespace(execute_approved=True,expected_commit='a'*40,
        python_mcp=str(runtime),python_realtime=str(runtime),mcp_mode="legacy016")
    with pytest.raises(ValueError,match='HOST_CONTINUOUS_MONITOR_EXITED'):
        host.execute(args)
    assert len(launches)==2 and launches[0][0][3:5]==['-m','tools.realtime_market_feed.service']
    assert '--observe-seconds' in launches[0][0] and '--continuous' in launches[1][0]
    assert launches[0][1]['stdout']==host.subprocess.DEVNULL
    assert len(metadata)==3 and len({m['sequence'] for m in metadata})==3
    assert metadata[0]['sequence']<metadata[1]['sequence']<metadata[2]['sequence']
    assert len(checks)==2 and ticks[0]>=630
    claim=json.loads((base/'source-authorization-7239944212.claim.json').read_bytes())
    assert claim['policy']=='ONE_NEW_SESSION_NO_AUTOMATIC_RELAUNCH'
    proof=actual_path(args.proof_directory)
    assert (proof/'two-cycles.json').is_file() and (proof/'first-resumed-readback.json').is_file()
    assert not (tmp_path/'warehouse').exists() and not (tmp_path/'old-capture').exists()
    with pytest.raises(ValueError,match='HOST_SOURCE_AUTHORIZATION_ALREADY_CONSUMED'):
        host.execute(args)
    assert len(launches)==2 and len(metadata)==3



@pytest.fixture
def frozen_run(tmp_path, monkeypatch):
    from tests.test_daily_status_observation import evidence as daily_evidence
    e = daily_evidence.__wrapped__(tmp_path, monkeypatch)
    inp = e['observations']; output = tmp_path / 'native-monitor'; output.mkdir()
    evidence = tmp_path / 'host-evidence'; evidence.mkdir()
    original = e['inputs']['original_path'].read_bytes()
    (inp / 'daily-38cd0008a93fca70-001795651200000.json').write_bytes(original)
    reg = e['report']['registry']; rp = inp / ('snapshot-' + reg['snapshot_sha256'] + '.json')
    rp.write_bytes(e['inputs']['registry_path'].read_bytes())
    history = dict(schema='aql.warehouse.full-history-continuation.v1', source_class='RETROSPECTIVE_NON_PIT',
        trading_authority='NONE', full_history_verified=False, finished_ms=e['clock'][0]-1000000,
        unresolved_gap_ranges=[], unresolved_source_obstacles=[], archives_imported=1,
        inserted_rows=12, source_scan_exhausted=True, all_published_partitions_ingested=False)
    history_raw = json.dumps(history, indent=2).encode()  # Preserve noncanonical originals too.
    history_pin = host.wd.digest(history_raw); hp = inp / (history_pin + '.json'); hp.write_bytes(history_raw)
    feed_dir = tmp_path / 'generated-feed'; feed_dir.mkdir()
    realtime_root, lp = report(feed_dir)
    (inp / lp.name).write_bytes(lp.read_bytes())
    for key, value in dict(HISTORY=history_pin, REGISTRY=reg['snapshot_sha256'],
        ORIGINAL=e['inputs']['original_sha256'], CATALOG=e['inputs']['catalog_sha256'],
        WAREHOUSE_RECEIPT=e['inputs']['warehouse_sha256'], WAREHOUSE=e['wh'].root,
        ZIP=e['report']['this_run'][0]['source_sha256'], STATUS_ID=e['completion']['producer_identity']).items():
        monkeypatch.setattr(host, key, value)
    config = dict(input_root=str(inp), output_root=str(output), paths=dict(history=str(hp), registry=str(rp)),
        producer_selectors=dict(daily_source='daily-' + host.STATUS_ID + '-', live='realtime-' + 'c'*32 + '-'),
        producer_pins=dict(daily=e['completion']['producer_pins'],
                           live=dict(code_sha256='a'*64, config_sha256='b'*64, run_id='c'*32)))
    def produce(sequence, *, elapsed_ms=None, previous_name=None):
        elapsed_ms = sequence * 300_000 if elapsed_ms is None else elapsed_ms
        return host.operational.refresh.refresh_once(config['paths'], approved_input_root=inp,
            approved_output_root=output, sequence=sequence, now_ms=e['clock'][0] + elapsed_ms,
            monotonic_ns=1 + elapsed_ms * 1_000_000, boot_id='generated', clock_uncertainty_ms=100,
            previous_name=previous_name,
            producer_pins=config['producer_pins'], producer_selectors=config['producer_selectors'],
            history_terminal_sha256=history_pin)
    return dict(evidence=evidence, output=output, inputs=inp, config=config,
                history_raw=history_raw, history=hp, live=inp/lp.name, produce=produce)


def freeze(run, result):
    return host.freeze_acceptance(run['evidence'], run['output'], run['inputs'], run['config'], result)


def test_freeze_retains_exact_native_pairs_and_all_original_proofs(frozen_run):
    r = frozen_run; result = r['produce'](0)
    frozen = freeze(r, result); root = r['evidence'] / 'acceptance'
    index = json.loads((root/frozen['pair_file']).read_bytes())
    assert len(index['references']) == 9  # Pair + four inputs + three original Daily proofs.
    assert (root/index['references']['history']['file']).read_bytes() == r['history_raw']
    snap = root/index['references']['snapshot']['file']
    manifest = root/index['references']['manifest']['file']
    assert snap.read_bytes() == (r['output']/result['snapshot_name']).read_bytes()
    assert manifest.read_bytes() == (r['output']/result['manifest_name']).read_bytes()
    # Original output may later be pruned; the frozen artifact remains independent.
    (r['output']/result['snapshot_name']).unlink(); (r['output']/result['manifest_name']).unlink()
    assert snap.is_file() and manifest.is_file() and index['operational_accepted'] is False


def test_freeze_three_pair_maximum_and_no_repeat(frozen_run):
    r = frozen_run
    for sequence in range(3): freeze(r, r['produce'](sequence))
    with pytest.raises(ValueError, match='PAIR_BOUND'): freeze(r, r['produce'](3))
    assert len(list((r['evidence']/'acceptance').glob('pair-*.json'))) == 3


@pytest.mark.parametrize('fault', ['tamper', 'missing', 'hardlink'])
def test_freeze_missing_changed_or_linked_source_never_commits_pair(frozen_run, fault):
    r = frozen_run; result = r['produce'](0)
    if fault == 'tamper': r['history'].write_bytes(r['history_raw'] + b' ')
    elif fault == 'missing': r['history'].unlink()
    else:
        import os
        os.link(r['live'], r['inputs']/'unexpected-hardlink')
    with pytest.raises((ValueError, OSError)): freeze(r, result)
    assert not list((r['evidence']/'acceptance').glob('pair-*.json'))


def test_freeze_manifest_pin_and_native_name_binding(frozen_run):
    r = frozen_run; result = r['produce'](0)
    bad = dict(result, snapshot_name='../arbitrary.sqlite')
    with pytest.raises(ValueError, match='NATIVE_NAME'): freeze(r, bad)
    manifest = r['output']/result['manifest_name']; manifest.write_bytes(manifest.read_bytes()+b' ')
    with pytest.raises(ValueError, match='HOST_FREEZE_PIN'): freeze(r, result)


@pytest.mark.parametrize('fault', ['files', 'bytes'])
def test_freeze_acceptance_caps_are_enforced(frozen_run, fault):
    r = frozen_run; result = r['produce'](0); root = r['evidence']/'acceptance'; root.mkdir()
    if fault == 'files':
        for i in range(65): (root/str(i)).write_bytes(b'{}')
    else: (root/'too-big').write_bytes(b'x'*(3*1024*1024+1))
    with pytest.raises(ValueError, match='HOST_ACCEPTANCE_'): freeze(r, result)
    assert not list(root.glob('pair-*.json'))


def test_whole_host_evidence_budget_is_independently_bounded(tmp_path):
    (tmp_path/'too-big').write_bytes(b'x'*(8*1024*1024+1))
    with pytest.raises(ValueError, match='HOST_EVIDENCE_BUDGET'): host.evidence_budget(tmp_path)


def test_successful_clock_preserves_private_recomputable_transcript(monkeypatch):
    raw = samples()
    monkeypatch.setattr(host, 'run_checked', lambda *a, **kw: raw)
    value = host.qualified_clock(lambda event: None)
    assert value['raw_samples'] == raw and value['raw_sha256'] == host.wd.digest(raw.encode('utf-8'))
    assert value['scope'] == 'STARTUP_ONLY' and value['attempts'] == 1


def test_evidence_budget_tolerates_native_pruning_race(tmp_path, monkeypatch):
    monkeypatch.setattr(host.os, 'walk', lambda *a, **kw: [(str(tmp_path), [], ['already-pruned.json'])])
    assert host.evidence_budget(tmp_path) == 0


@pytest.fixture
def final_source(tmp_path, monkeypatch):
    capture = tmp_path/'realtime-market-feed-016-generated'; capture.mkdir()
    database = capture/'market-feed.sqlite'; database.write_bytes(b'generated-not-a-database')
    repo = tmp_path/'candidate'; verifier_path = repo/'tools/realtime_market_feed/observation_evidence.py'
    verifier_path.parent.mkdir(parents=True); verifier_path.write_bytes(b'generated-verifier-code')
    code = host.wd.digest(verifier_path.read_bytes()); calls = []
    pins = dict(code_sha256='a'*64, config_sha256='b'*64)
    core = dict(schema='atlas.realtime-market-feed.observation-evidence.v2',
        run=dict(run_id='c'*32, producer_code_sha256='a'*64, config_sha256='b'*64,
            symbols=['btcusdt'], requested_observe_seconds=86400, source_id='BINANCE_SPOT_PUBLIC_WEBSOCKET'),
        orders=0, trading_authority='NONE', events=[], events_complete=True)
    body = dict(core, verification=dict(run_id='c'*32, verifier_code_sha256=code,
        method='READ_ONLY_SQLITE_REOPEN_AND_RECOMPUTE', verified_at_ms=123456,
        evidence_sha256=host.wd.digest(host.wd.canonical(core))))
    def build(path, run_id): calls.append((path,run_id)); return body
    module = SimpleNamespace(__file__=str(verifier_path), VERIFIER_CODE_SHA256=code,
                             build_observation_evidence=build)
    monkeypatch.setattr(host,'validate_checkout',lambda *a:None)
    monkeypatch.setattr(host,'load_final_verifier',lambda *a:module)
    return dict(capture=capture,database=database,repo=repo,pins=pins,body=body,calls=calls,module=module)


def final_collect(e):
    return host.collect_final_source(e['capture'],e['repo'],'c'*32,e['pins'],0,'d'*40)


def test_own_source_final_native_time_and_body_preserved_once(final_source):
    e=final_source; raw=host.wd.canonical(e['body']); result=final_collect(e)
    assert e['calls']==[(e['database'],'c'*32)]
    assert Path(result['path']).read_bytes()==raw and result['sha256']==host.wd.digest(raw)
    assert result['verified_at_ms']==123456 and result['operational_accepted'] is False
    assert result['operational_24h']=='NOT_ATTESTED_PENDING_AUDIT'


@pytest.mark.parametrize('fault',['code','run','orders','seal','oversize'])
def test_final_source_wrong_proof_rejected_without_native_output(final_source,fault):
    e=final_source
    if fault=='code': e['body']['run']['producer_code_sha256']='f'*64
    elif fault=='run': e['body']['run']['run_id']='f'*32
    elif fault=='orders': e['body']['orders']=True
    elif fault=='seal': e['body']['verification']['evidence_sha256']='f'*64
    else:
        e['body']['large']='x'*(8*1024*1024+1)
        e['body']['verification']['evidence_sha256']=host.wd.digest(host.wd.canonical({k:v for k,v in e['body'].items() if k!='verification'}))
    with pytest.raises(ValueError,match='HOST_FINAL_'): final_collect(e)
    assert not list(e['capture'].glob('source-final-*.json'))


def test_final_source_size_link_and_file_mutation_fail_closed(final_source,monkeypatch):
    e=final_source
    def mutate(path,run_id): path.write_bytes(b'changed'); return e['body']
    e['module'].build_observation_evidence=mutate
    with pytest.raises(ValueError,match='SOURCE_CHANGED'): final_collect(e)
    e['database'].write_bytes(b'x'*(64*1024*1024+1))
    with pytest.raises(ValueError,match='SOURCE_SIZE'): final_collect(e)


def test_final_hook_waits_without_loading_verifier_then_attempts_only_once(final_source,monkeypatch):
    e=final_source; state={}; events=[]; child=SimpleNamespace(poll=lambda:0)
    pids=iter([[9],[]]); monkeypatch.setattr(host,'feed_processes',lambda:next(pids))
    host.finalize_source_once(state,child,e['capture'],e['repo'],'c'*32,e['pins'],'d'*40,events.append)
    assert not state and not e['calls'] and events[-1]['status']=='SOURCE_FINAL_WAIT_FOR_CIM_QUIESCENCE'
    host.finalize_source_once(state,child,e['capture'],e['repo'],'c'*32,e['pins'],'d'*40,events.append)
    host.finalize_source_once(state,child,e['capture'],e['repo'],'c'*32,e['pins'],'d'*40,events.append)
    assert len(e['calls'])==1 and state['attempted'] and state['result']['source_exit_code']==0
    assert (e['capture']/'final-source-result.json').is_file()


def test_final_hook_unknown_cim_never_reads_database(final_source,monkeypatch):
    e=final_source; events=[]; state={}
    def no_access(): raise OSError('CIM_UNAVAILABLE')
    monkeypatch.setattr(host,'feed_processes',no_access)
    host.finalize_source_once(state,SimpleNamespace(poll=lambda:0),e['capture'],e['repo'],'c'*32,e['pins'],'d'*40,events.append)
    assert not state and not e['calls'] and events[-1]['status']=='SOURCE_FINAL_WAIT_CIM_UNAVAILABLE'


def test_fixed_final_bundle_excludes_active_monitor_and_database(frozen_run,tmp_path):
    r=frozen_run
    for sequence in range(3): freeze(r,r['produce'](sequence))
    for name in ('deployment.json','monitor-config.json','two-cycles.json','first-resumed-readback.json','current-status.json'):
        host.new_json(r['evidence']/name,dict(schema='generated',operational_accepted=False))
    capture=tmp_path/'new-capture'; capture.mkdir(); native=capture/'native.json'; host.new_json(native,dict(verified_at_ms=123456))
    host.new_json(capture/'final-source-result.json',dict(status='SOURCE_FINAL_EVIDENCE_COLLECTED'))
    (capture/'market-feed.sqlite').write_bytes(b'never-archive-database')
    claim=tmp_path/'claim.json';host.new_json(claim,dict(source_launches=1))
    result=host.fixed_final_bundle(r['evidence'],capture,dict(path=str(native),sha256=host.wd.digest(native.read_bytes())),claim)
    import zipfile
    with zipfile.ZipFile(result['path']) as archive:
        names=archive.namelist(); manifest=json.loads(archive.read('bundle-manifest.json'))
        assert 'source/native-observation.json' in names and 'host/source-claim.json' in names
        assert all('.sqlite' not in name and not name.startswith('monitor/') for name in names)
        for item in manifest['files']:
            assert host.wd.digest(archive.read(item['name']))==item['sha256']
    assert result['operational_accepted'] is False and Path(result['path']).stat().st_size<128*1024*1024


def test_fresh_readbacks_of_five_cycles_keep_stale_source_evidence(frozen_run):
    run = frozen_run
    pilot = host.operational.pilot
    previous = None
    for sequence, elapsed_ms in enumerate((0, 300_609, 602_040, 902_296, 1_202_820)):
        result = run['produce'](sequence, elapsed_ms=elapsed_ms, previous_name=previous)
        previous = result['snapshot_name']
        assert result['sequence'] == sequence
        assert result['status'] == 'REFRESH_PUBLISHED_REPORT_ONLY'
        reader = pilot.SnapshotReader(run['output'] / result['manifest_name'],
                                      result['manifest_sha256'], profile='early',
                                      approved_output_root=run['output'])
        observed = reader.view['observed_at_ms']
        clock = [observed, 0]
        server = pilot.MCPServer(reader, clock=lambda: tuple(clock))
        clock[:] = [observed + 1, 1_000_000]
        view = server.current_view()
        assert view['status'] == 'STALE'
        assert any(lane["status"] == "STALE" for lane in view["lanes"].values())
        assert view['request_freshness']['snapshot_status'] == 'FRESH'
        assert view['trading_authority'] == 'NONE'


@pytest.mark.parametrize(('age_ms', 'expected'), [
    (299_999, 'FRESH'),
    (300_000, 'FRESH'),
    (300_001, 'STALE'),
    (600_000, 'STALE'),
    (-1, 'UNKNOWN'),
])
def test_mcp_snapshot_freshness_boundary(frozen_run, age_ms, expected):
    run = frozen_run
    pilot = host.operational.pilot
    result = run['produce'](0)
    reader = pilot.SnapshotReader(run['output'] / result['manifest_name'],
                                  result['manifest_sha256'], profile='early',
                                  approved_output_root=run['output'])
    check_ms = reader.view['observed_at_ms'] + age_ms
    view = pilot.MCPServer(reader, clock=lambda: (check_ms, 0)).current_view()
    assert view['request_freshness']['snapshot_status'] == expected
    assert view['request_freshness']['snapshot_age_ms'] == age_ms
    if age_ms > 300_000:
        assert view['status'] == 'STALE'
        assert view['reason'] == 'SNAPSHOT_TTL_EXCEEDED'
