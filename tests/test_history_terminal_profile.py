"""Pinned, unchanged terminal evidence within the existing total IO budget."""
import json
from pathlib import Path
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import atlas_early_observation as early
import atlas_mcp_refresh as refresh
import atlas_operational_016 as operational
import atlas_ops_watchdog as wd
import atlas_mcp_pilot as pilot

NOW=1_800_000_000_000


@pytest.fixture
def inputs(tmp_path):
    inp=tmp_path/'input';inp.mkdir();out=tmp_path/'output';out.mkdir()
    gaps=[[i*120000,(i*120000)+60000] for i in range(35)]
    history=dict(schema='aql.warehouse.full-history-continuation.v1',
        source_class='RETROSPECTIVE_NON_PIT',trading_authority='NONE',full_history_verified=False,
        started_ms=NOW-4_000_000,finished_ms=NOW-3_000_000,
        status='PUBLISHED_SOURCE_SCAN_FINISHED_WITH_QUARANTINED_PARTITIONS',
        unresolved_gap_ranges=gaps[:34],unresolved_source_obstacles=[{} for _ in range(28)],
        archives_imported=515,inserted_rows=4_851_907,source_scan_exhausted=True,
        all_published_partitions_ingested=False,latest_published_close_reached=True,
        unused_metadata='x'*270000)
    hp=inp/'terminal.json';hp.write_bytes(wd.canonical(history))
    reg=dict(schema='aql.warehouse.registry-snapshot.v1',trading_authority='NONE',
        source_class='RETROSPECTIVE_NON_PIT',event_watermark=576,physical_rows=4_853_347,
        sources=[],internal_gaps=gaps,archive_unavailable_boundaries=[],conflicts=[],as_of_ms=NOW-1000000)
    reg['snapshot_sha256']=wd.digest(wd.canonical(reg));rp=inp/'registry.json';rp.write_bytes(wd.canonical(reg))
    return inp,out,hp,rp,history,reg


def kwargs(hp,rp):
    return dict(paths={'history':hp,'registry':rp},now_ms=NOW,monotonic_ns=1,
        boot_id='generated',clock_uncertainty_ms=100)


def test_default_budget_unchanged_but_pinned_terminal_preserves_all_ranges(inputs):
    inp,out,hp,rp,history,reg=inputs;before=hp.read_bytes();pin=wd.digest(before)
    assert early.MAX_FILE_BYTES < len(before) < early.MAX_HISTORY_TERMINAL_BYTES
    with pytest.raises(ValueError,match='INPUT_BUDGET'):
        early.build(**kwargs(hp,rp))
    result=early.build(**kwargs(hp,rp),history_terminal_sha256=pin)
    lane=result['lanes']['history']
    assert lane['status']=='STALE'
    assert len(lane['reported']['unresolved_gap_ranges'])==34
    assert len(lane['reported']['registry_gap_ranges'])==35
    assert lane['reported']['source_obstacles']==28
    assert lane['reported']['status']==history['status']
    assert lane['observed_at_ms']==history['finished_ms']
    assert result['inputs']['history']['file_sha256']==pin
    assert result['measurements']['input_bytes'] < early.MAX_TOTAL_BYTES
    assert result['limits']['max_total_bytes']==early.MAX_TOTAL_BYTES
    assert result['limits']['max_file_bytes']==256*1024
    assert 'unused_metadata' not in json.dumps(result)
    assert hp.read_bytes()==before


@pytest.mark.parametrize('pin',['bad','f'*64,True])
def test_unmatched_terminal_pin_refused(inputs,pin):
    _,_,hp,rp,_,_=inputs
    with pytest.raises(ValueError,match='HISTORY_TERMINAL_PIN'):
        early.build(**kwargs(hp,rp),history_terminal_sha256=pin)


def test_large_input_other_lanes_and_terminal_max_still_refused(inputs):
    _,_,hp,rp,_,_=inputs;pin=wd.digest(hp.read_bytes())
    with pytest.raises(ValueError,match='INPUT_BUDGET'):
        early.build(**{**kwargs(hp,rp),'paths':{'history':hp,'registry':hp}},history_terminal_sha256=pin)
    hp.write_bytes(b' '*(early.MAX_HISTORY_TERMINAL_BYTES+1))
    with pytest.raises(ValueError,match='INPUT_BUDGET'):
        early.build(**kwargs(hp,rp),history_terminal_sha256=wd.digest(hp.read_bytes()))


def test_wrong_schema_cannot_gain_terminal_profile(inputs):
    _,_,hp,rp,doc,_=inputs
    doc['schema']='aql.mcp.producer-bounded-report.v1';hp.write_bytes(wd.canonical(doc))
    with pytest.raises(ValueError,match='TERMINAL_SCOPE'):
        early.build(**kwargs(hp,rp),history_terminal_sha256=wd.digest(hp.read_bytes()))


def test_range_limit_still_bounded_without_truncation(inputs):
    _,_,hp,rp,doc,_=inputs
    doc['unresolved_gap_ranges']=[[i*120000,i*120000+60000] for i in range(65)]
    hp.write_bytes(wd.canonical(doc))
    result=early.build(**kwargs(hp,rp),history_terminal_sha256=wd.digest(hp.read_bytes()))
    assert result['lanes']['history']['status']=='UNKNOWN'
    assert result['lanes']['history']['reason']=='HISTORY_EVIDENCE_UNTRUSTED'


def test_monitor_forwards_terminal_pin_and_real_stdio_reads_original_evidence(inputs):
    inp,out,hp,rp,_,_=inputs
    cfg=dict(schema='atlas.operational016.config.v1',activation_ref='owner',retention_authorization_ref='owner',
        input_root=str(inp),output_root=str(out),protected_roots=[str(inp.parent/'protected')],
        paths={'history':str(hp),'registry':str(rp)},clock_uncertainty_ms=100,
        history_terminal_sha256=wd.digest(hp.read_bytes()))
    values=operational.monitor(cfg,cycles=1,now=lambda:NOW)
    assert values[0]['status']=='REFRESH_PUBLISHED_REPORT_ONLY'
    assert values[0]['mcp_readback']['tools']==2 and values[0]['mcp_readback']['resources']==4
    assert values[0]['mcp_readback']['writes_refused']
    snapshot=json.loads((out/values[0]['snapshot_name']).read_bytes())
    assert snapshot['lanes']['history']['reported']['unresolved_gaps']==34
    public=pilot.SnapshotReader.project_early(snapshot,'f'*64)
    assert len(public['lanes']['history']['gaps']['unresolved_gap_ranges'])==34
    assert len(public['lanes']['history']['gaps']['registry_gap_ranges'])==35


def test_terminal_profile_does_not_increase_total_budget(inputs):
    inp,_,hp,rp,doc,_=inputs
    doc['unused_metadata']='x'*310000;hp.write_bytes(wd.canonical(doc))
    paths={'history':hp}
    for name in ('registry','daily','live','previous'):
        path=inp/(name+'-large.json');path.write_bytes(wd.canonical({'padding':'x'*260000}))
        paths[name]=path
    with pytest.raises(ValueError,match='INPUT_BUDGET'):
        early.build(**{**kwargs(hp,rp),'paths':paths},history_terminal_sha256=wd.digest(hp.read_bytes()))
