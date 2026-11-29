"""Generated subprocess faults; optional workers never own native queues/DBs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from aql.optional_report import OptionalReportIsolation


def wait_done(lane, seconds=4):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        value=lane.health
        if value['status']!='IN_FLIGHT':return value
        time.sleep(.01)
    raise AssertionError('OPTIONAL_WORKER_DID_NOT_FINISH')


def script(lane, tmp_path, body):
    path=tmp_path/'injected_worker.py';path.write_text(body)
    lane._command=lambda:[sys.executable,'-I',str(path)]


def success():
    return json.dumps(dict(schema='aql.optional-report.worker.v1',status='PUBLISHED',
        result=dict(name='generated.json',sha256='a'*64,sequence=0)))


def test_nonblocking_single_slot_deadline_reap_and_exact_owned_temp_cleanup(tmp_path):
    root=tmp_path/'reports';root.mkdir();unrelated=root/'.another-publisher.pending';unrelated.write_text('preserve')
    lane=OptionalReportIsolation(timeout_seconds=.3)
    script(lane,tmp_path,"import json,sys,time\nfrom pathlib import Path\nr=json.loads(sys.stdin.buffer.readline())\np=Path(r['namespace']['path'])/'pending'\np.write_text('owned')\ntime.sleep(10)\n")
    try:
        started=time.monotonic();assert lane.submit('warehouse',dict(report_root=str(root)))
        assert time.monotonic()-started<.2
        assert lane.submit('warehouse',dict(report_root=str(root))) is False
        result=wait_done(lane)
        assert result['status']=='DEGRADED' and result['reason']=='OPTIONAL_REPORT_TIMEOUT'
        assert result['worker_pid'] is None
        assert lane._process is None
        assert not list(root.glob('.optional-report-*.d'))
        assert unrelated.read_text()=='preserve'
        assert lane.submit('warehouse',dict(report_root=str(root))) is False
    finally:lane.close()


@pytest.mark.parametrize('payload',[
    'PRIVATE_PATH_C:/secret',
    json.dumps(dict(schema='bad',status='PUBLISHED',result={})),
    json.dumps(dict(schema='aql.optional-report.worker.v1',status='PUBLISHED',result=dict(name='ok.json',sha256='a'*64,sequence=True))),
    json.dumps(dict(schema='aql.optional-report.worker.v1',status='PUBLISHED',result=dict(name='ok.json',sha256='a'*64,replay='yes'))),
    json.dumps(dict(schema='aql.optional-report.worker.v1',status='PUBLISHED',result=dict(name='../escape',sha256='a'*64))),
])
def test_malformed_response_degrades_without_private_output(tmp_path,payload):
    lane=OptionalReportIsolation(timeout_seconds=3)
    script(lane,tmp_path,'import sys\nsys.stdin.buffer.readline()\nsys.stdout.write('+repr(payload)+')\n')
    try:
        assert lane.submit('warehouse',dict(report_root=str(tmp_path)))
        result=wait_done(lane)
        assert result['status']=='DEGRADED' and 'PRIVATE_PATH' not in json.dumps(result)
        assert 'result' not in result
    finally:lane.close()


def test_output_flood_is_bounded_and_worker_reaped(tmp_path):
    lane=OptionalReportIsolation(timeout_seconds=3)
    script(lane,tmp_path,"import sys,time\nsys.stdin.buffer.readline()\nsys.stdout.write('x'*20000);sys.stdout.flush();time.sleep(10)\n")
    try:
        lane.submit('warehouse',dict(report_root=str(tmp_path)))
        result=wait_done(lane)
        assert result['status']=='DEGRADED' and result['reason']=='OPTIONAL_REPORT_OUTPUT_BOUND'
        assert lane._process is None
    finally:lane.close()


def test_transition_does_not_retain_previous_healthy_result(tmp_path):
    lane=OptionalReportIsolation(timeout_seconds=3)
    script(lane,tmp_path,'import sys\nsys.stdin.buffer.readline()\nsys.stdout.write('+repr(success())+')\n')
    try:
        lane.submit('warehouse',dict(report_root=str(tmp_path)))
        result=wait_done(lane);assert result['status']=='PUBLISHED'
        result['result']['name']='mutated.json'
        assert lane.health['result']['name']=='generated.json'
        script(lane,tmp_path,'import sys\nsys.stdin.buffer.readline()\nsys.exit(17)\n')
        lane.submit('warehouse',dict(report_root=str(tmp_path)))
        assert 'result' not in lane.health
        result=wait_done(lane);assert result['status']=='DEGRADED' and 'result' not in result
    finally:lane.close()


def test_input_bound_and_no_implicit_queue_or_restart(tmp_path):
    lane=OptionalReportIsolation()
    try:
        assert lane.submit('unknown',{}) is False
        assert lane.health['status']=='DEGRADED'
        assert lane.submit('warehouse',dict(report_root=str(tmp_path))) is False
        assert lane._thread is None
    finally:lane.close()
    lane=OptionalReportIsolation()
    try:
        assert lane.submit('warehouse',{'report_root':str(tmp_path),'raw':'x'*5000}) is False
        assert lane.health['reason']=='OPTIONAL_REPORT_INPUT_BOUND'
    finally:lane.close()


def test_close_reaps_only_its_owned_worker(tmp_path):
    independent=subprocess.Popen([sys.executable,'-c','import time; time.sleep(10)'])
    lane=OptionalReportIsolation(timeout_seconds=3)
    script(lane,tmp_path,'import sys,time\nsys.stdin.buffer.readline()\ntime.sleep(10)\n')
    try:
        lane.submit('warehouse',dict(report_root=str(tmp_path)))
        lane.close(timeout_seconds=0)
        # Only the publisher child is eligible for termination.
        assert independent.poll() is None
        wait_done(lane)
        assert lane._process is None
    finally:
        lane.close();independent.terminate();independent.wait(timeout=3)


def test_submit_then_close_drains_accepted_real_publisher(tmp_path):
    root=tmp_path/'reports';root.mkdir()
    lane=OptionalReportIsolation(timeout_seconds=3)
    state=dict(run_id='a'*32,code_sha256='b'*64,config_sha256='c'*64,
        committed_final_bars_this_run=0,gaps_detected_this_run=0,last_committed_ms=None,
        last_final_close_ms=None,last_receipt_sha256=None,last_source_event_sha256=None,
        hold_reason=None,run_stopped=False)
    assert lane.submit('realtime',dict(report_root=str(root),protected_root=str(tmp_path/'source'),
        state=state,observed_ms=1800000000000,published_ms=1800000000000,sequence=0))
    lane.close(timeout_seconds=1.5)
    assert lane.health['status']=='PUBLISHED',lane.health
    assert len(list(root.glob('realtime-*.json')))==1
    assert not list(root.glob('.optional-report-*.d'))
    assert lane._process is None


def test_preexisting_nonce_collision_never_grants_cleanup_authority(tmp_path,monkeypatch):
    import aql.optional_report as isolation
    fixed='a'*32
    root=tmp_path/'reports';root.mkdir()
    old=root/('.optional-report-'+fixed+'.pending');old.write_bytes(b'foreign-old-file')
    namespace=root/('.optional-report-'+fixed+'.d');namespace.mkdir()
    sentinel=namespace/'pending';sentinel.write_bytes(b'foreign-private-file')
    monkeypatch.setattr(isolation.uuid,'uuid4',lambda:type('Fixed',(),{'hex':fixed})())
    lane=OptionalReportIsolation(timeout_seconds=3)
    try:
        assert lane.submit('warehouse',dict(report_root=str(root)))
        health=wait_done(lane)
        assert health['status']=='DEGRADED'
        assert old.read_bytes()==b'foreign-old-file'
        assert sentinel.read_bytes()==b'foreign-private-file'
        assert lane._process is None
    finally:lane.close()


def test_cleanup_refuses_namespace_identity_swap_and_preserves_foreign_contents(tmp_path):
    from aql.optional_report import _prepare_namespace,_owned_temp_cleanup
    root=tmp_path/'reports';root.mkdir();token='b'*32
    ownership=_prepare_namespace(root,token,())
    namespace=Path(ownership['path']);retained=namespace.with_name(namespace.name+'.retained')
    namespace.rename(retained);namespace.mkdir();sentinel=namespace/'pending';sentinel.write_bytes(b'foreign')
    with pytest.raises(ValueError,match='OWNERSHIP'):_owned_temp_cleanup(root,token,ownership)
    assert sentinel.read_bytes()==b'foreign'
    namespace.rmdir() if not sentinel.exists() else None
    own=root/('.optional-report-'+'c'*32+'.d')
    own_id=_prepare_namespace(root,'c'*32,())
    (own/'unexpected').write_bytes(b'preserve')
    with pytest.raises(OSError):_owned_temp_cleanup(root,'c'*32,own_id)
    assert (own/'unexpected').read_bytes()==b'preserve'


def test_namespace_prepare_rejects_overlap_and_link_without_source_mutation(tmp_path):
    from aql.optional_report import _prepare_namespace
    protected=tmp_path/'source';protected.mkdir()
    before=list(protected.iterdir())
    with pytest.raises(ValueError,match='UNSAFE'):_prepare_namespace(protected,'d'*32,(str(protected),))
    alias=tmp_path/'reports';alias.mkdir()
    overlapping=alias/'..'/'source'
    with pytest.raises(ValueError,match='UNSAFE'):_prepare_namespace(overlapping,'d'*32,(str(protected),))
    assert list(protected.iterdir())==before
    link=tmp_path/'link'
    try:link.symlink_to(protected,target_is_directory=True)
    except (OSError,NotImplementedError):pytest.skip('symlink unavailable on this executor')
    with pytest.raises(ValueError,match='UNSAFE'):_prepare_namespace(link,'d'*32,(str(protected),))
    assert list(protected.iterdir())==before


def test_protected_root_alias_rejected_before_namespace_mutation(tmp_path):
    from aql.optional_report import _prepare_namespace
    root=tmp_path/'reports';root.mkdir();alias=tmp_path/'protected-alias'
    try:alias.symlink_to(root,target_is_directory=True)
    except (OSError,NotImplementedError):pytest.skip('symlink unavailable on this executor')
    with pytest.raises(ValueError,match='UNSAFE'):_prepare_namespace(root,'e'*32,(str(alias),))
    assert list(root.iterdir())==[]
