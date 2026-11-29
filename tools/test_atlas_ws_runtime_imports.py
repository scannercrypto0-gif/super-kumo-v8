"""Actual isolated child processes; no source/clock probes or host mutation."""
import json
import os
from pathlib import Path
import sys

import pytest

from tools import atlas_ws_runtime_imports as probe


@pytest.fixture
def runtime(tmp_path,monkeypatch):
    tree=tmp_path/'deployed';(tree/'src/aql/observation').mkdir(parents=True);(tree/'tools').mkdir()
    for path in ('src/aql/__init__.py','src/aql/observation/__init__.py'):(tree/path).write_text('')
    (tree/'src/aql/observation/contracts.py').write_text('VALUE=1\n')
    (tree/'tools/atlas_live_research_cycle.py').write_text(
        'from aql.observation.contracts import VALUE\nimport argparse\n'
        'if __name__=="__main__":\n    argparse.ArgumentParser().parse_args()\n')
    cfg=dict(tree=str(tree),python=sys.executable,files=[dict(path=str(p),sha256=probe.sha(p.read_bytes())) for p in tree.rglob('*.py')])
    monkeypatch.setattr(probe,'REQUIRED_MODULES',('aql.observation.contracts','tools.atlas_live_research_cycle'))
    monkeypatch.setattr(probe,'expected_pin',lambda *a,**k:None)
    return cfg,tree


def inventory(tree):return {str(p.relative_to(tree)):p.read_bytes() for p in tree.rglob('*') if p.is_file()}


def test_production_help_import_parity_is_readonly_and_requires_pins(runtime):
    cfg,tree=runtime;before=inventory(tree);r=probe.probe(cfg,tree)
    assert r['status']=='PASS' and r['help_exit_code']==0
    assert r['network_calls']==r['writes']==r['source_invocations']==0
    assert r['root_cause']=='ROOT_CAUSE_NOT_PROVEN' and inventory(tree)==before
    assert not list(tree.rglob('__pycache__'))
    assert next(x for x in r['modules'] if x['module']=='tools')['status']=='VERIFIED_NAMESPACE'
    assert 'deployed' not in json.dumps(r) and str(tree) not in json.dumps(r)


def test_missing_observation_package_blocks_before_help(runtime):
    cfg,tree=runtime;(tree/'src/aql/observation/contracts.py').unlink()
    r=probe.probe(cfg,tree);assert r['status']=='BLOCKED' and 'help_exit_code' not in r
    assert any(x['status']=='MISSING' for x in r['modules'])


def test_mismatched_parent_package_pin_is_not_executed(runtime):
    cfg,tree=runtime;sentinel=tree/'SHOULD_NOT_EXIST'
    (tree/'src/aql/__init__.py').write_text(f'from pathlib import Path\nPath({str(sentinel)!r}).write_text("executed")\n')
    r=probe.probe(cfg,tree);assert r['status']=='BLOCKED' and not sentinel.exists()
    assert next(x for x in r['modules'] if x['module']=='aql')['status']=='UNPINNED_OR_MISMATCHED'


def test_production_import_error_has_private_hashes_not_raw_trace(runtime):
    cfg,tree=runtime;p=tree/'tools/atlas_live_research_cycle.py'
    p.write_text('raise ModuleNotFoundError("PRIVATE_HOST_PATH_OR_SECRET")\n')
    for binding in cfg['files']:
        if binding['path']==str(p):binding['sha256']=probe.sha(p.read_bytes())
    r=probe.probe(cfg,tree);assert r['status']=='BLOCKED' and r['help_exit_code']!=0
    assert r['exception_class']=='ModuleNotFoundError' and 'PRIVATE_HOST' not in json.dumps(r)
    assert len(r['help_stderr_sha256'])==64


def test_bounded_child_kills_timeout_and_output_overflow(tmp_path):
    env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
    r=probe.bounded_child([sys.executable,'-B','-c','import time;time.sleep(10)'],cwd=tmp_path,env=env,timeout=.1)
    assert r['timed_out']
    r=probe.bounded_child([sys.executable,'-B','-c','import sys;sys.stdout.write("x"*1000000)'],cwd=tmp_path,env=env,stdout_cap=32,timeout=3)
    assert r['output_bound_exceeded'] and len(r['stdout'])==33


def test_unpinned_runtime_origin_never_becomes_import_authority(runtime):
    cfg,tree=runtime;cfg['files']=[b for b in cfg['files'] if not b['path'].endswith('contracts.py')]
    r=probe.probe(cfg,tree);assert r['status']=='BLOCKED' and 'help_exit_code' not in r
    assert next(x for x in r['modules'] if x['module']=='aql.observation.contracts')['status']=='UNPINNED_OR_MISMATCHED'


def test_new_failure_envelope_inventory_is_read_only_and_explicit_when_absent(tmp_path):
    slot=1795587300000;root=tmp_path/'owner';state=root/'segments'/str(slot);state.mkdir(parents=True)
    r=probe.failure_evidence(root,slot,'a'*64,'b'*64)
    assert r['status']=='NOT_RETAINED' and r['records']==[] and r['historical_causality']=='NOT_INFERRED'
    body=dict(schema='atlas.ws.child-failure.v1',phase='LIVE',child_exit_code=7,slot_ms=slot,observed_ms=slot+1000,
        config_sha256='a'*64,cycle_sha256='b'*64,exception_class='ModuleNotFoundError',missing_module='aql.observation',
        captured_lines=1,capture_utf16_units=20,capture_truncated=False,
        digest_scope='BOUNDED_NORMALIZED_MERGED_STREAM_PREFIX',capture_sha256='c'*64,
        raw_output_retained=False,historical_causality='NOT_INFERRED',orders=0,trading_authority='NONE')
    seal=probe.sha(json.dumps(body,separators=(',',':')).encode());body['sha256']=seal
    path=state/f'child-failure-LIVE-{seal}.json';path.write_text(json.dumps(body,separators=(',',':')))
    before=inventory(root);r=probe.failure_evidence(root,slot,'a'*64,'b'*64)
    assert r['status']=='VERIFIED_LOCAL_ENVELOPE' and r['records'][0]['matches_current_runtime']
    assert inventory(root)==before
    stale=probe.failure_evidence(root,slot,'f'*64,'b'*64)
    assert not stale['records'][0]['matches_current_runtime']
    path.write_text(path.read_text().replace('ModuleNotFoundError','UNCLASSIFIED'))
    assert probe.failure_evidence(root,slot,'a'*64,'b'*64)['status']=='BLOCKED'


def test_exact_reused_runtime_import_closure_before_any_collector(tmp_path,monkeypatch):
    # Same frozen #286/#305 code assembly as the existing native WS CI.
    from tools import atlas_ws_offline_acceptance as acceptance
    source=Path(os.environ.get('ATLAS_WS_CODE_CHECKOUT',str(Path(__file__).resolve().parents[1])))
    monkeypatch.setattr(acceptance,'ROOT',source)
    tree=acceptance.stage(tmp_path/'runtime')
    cfg=dict(tree=str(tree),python=sys.executable,
             files=[dict(path=str(p),sha256=probe.sha(p.read_bytes())) for p in tree.rglob('*.py')])
    before=inventory(tree)
    r=probe.probe(cfg,source)
    assert r['status']=='PASS',r
    assert r['collector_operational_readiness']=='NOT_ATTESTED'
    assert inventory(tree)==before
    assert any(x['module']=='tools.binance_live_feed.run_pilot' and x['status']=='VERIFIED' for x in r['modules'])


def test_inherited_descendant_pipe_does_not_defeat_deadline(tmp_path):
    import signal,time
    pidfile=tmp_path/'owned-child.pid'
    code=('import subprocess,sys;from pathlib import Path;'
          'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(10)"]);'
          f'Path({str(pidfile)!r}).write_text(str(p.pid))')
    started=time.monotonic()
    try:
        r=probe.bounded_child([sys.executable,'-B','-c',code],cwd=tmp_path,env=dict(os.environ),timeout=1)
        assert time.monotonic()-started<2
        assert r['pipe_drain_incomplete']
    finally:
        if pidfile.exists():
            try:os.kill(int(pidfile.read_text()),signal.SIGTERM)
            except ProcessLookupError:pass
