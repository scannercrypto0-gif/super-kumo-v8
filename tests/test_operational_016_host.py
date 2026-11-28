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
    monkeypatch.setattr(host,'startup_report',lambda *a:(dict(run_id='c'*32),'d'*64))
    launches=[]
    source=SimpleNamespace(pid=201,poll=lambda:None)
    resumed=dict(status='REFRESH_PUBLISHED_REPORT_ONLY',sequence=2,mcp_readback=dict(writes_refused=True))
    monitor=SimpleNamespace(pid=202,poll=lambda:0,stdout=io.StringIO(json.dumps(resumed)+'\n'),stderr=io.StringIO(''))
    def popen(args,**kw):
        launches.append((args,kw));return source if len(launches)==1 else monitor
    monkeypatch.setattr(host.subprocess,'Popen',popen)
    args=SimpleNamespace(execute_approved=True,expected_commit='a'*40,
        python_mcp=str(runtime),python_realtime=str(runtime))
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

