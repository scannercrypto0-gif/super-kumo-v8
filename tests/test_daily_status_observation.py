"""Generated native Daily/Registry -> timed status, never owner data."""
import copy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import atlas_daily_status as status
import atlas_early_observation as early
import atlas_ops_watchdog as wd
import atlas_producer_report_adapter as adapter
from aql.warehouse import daily
from aql.warehouse.storage import seal
from tests.test_warehouse import fixture, warehouse, START, DAY


def reseal(doc):
    doc.pop('report_sha256', None)
    doc['report_sha256'] = wd.digest(wd.canonical(doc))
    return doc


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    clock = [START + DAY]
    monkeypatch.setattr(daily.time, 'time_ns', lambda: clock[0] * 1_000_000)
    inp = tmp_path / 'input'; inp.mkdir()
    raw, checksum = fixture()
    archive = inp / 'BTCUSDT-1m-2024-01-01.zip'
    archive.write_bytes(raw); archive.with_name(archive.name + '.CHECKSUM').write_bytes(checksum)
    wh = warehouse(tmp_path / 'warehouse')
    reports = tmp_path / 'reports'; reports.mkdir()
    observations = tmp_path / 'observations'; observations.mkdir()
    old_report = wh.report
    def slow_report():
        clock[0] += 2_656_862
        return old_report()
    monkeypatch.setattr(wh, 'report', slow_report)
    callback_results = []
    inputs = {}
    def completed(report, completion):
        original = reports / f'daily-{seal(seal(raw).encode())[:16]}-{START:015d}.json'
        source = json.loads(original.read_bytes())
        catalog = wh.root / 'catalog' / (seal(raw) + '.json')
        inputs.update(original_path=original, original_sha256=seal(original.read_bytes()),
            catalog_path=catalog, catalog_sha256=seal(catalog.read_bytes()),
            warehouse_path=wh.root / 'receipts' / (report['warehouse_receipt_sha256'] + '.json'),
            warehouse_sha256=report['warehouse_receipt_sha256'],
            registry_path=wh.root / 'catalog' / 'registry' / ('snapshot-' + report['registry']['snapshot_sha256'] + '.json'),
            registry_sha256=report['registry']['snapshot_sha256'],
            source_code_sha256=source['code_sha256'], source_config_sha256=source['config_sha256'],
            output_root=observations, protected_roots=[wh.root], clock=lambda: clock[0])
        callback_results.append(status.publish_observation(**inputs, sequence=0, completion=completion))
    report = daily.import_one_retained(wh, archive, source_day_ms=START,
        expected_zip_sha256=seal(raw), expected_checksum_sha256=seal(checksum),
        observed_ms=START + DAY, report_root=reports, capture_completion=True)
    completed(report, report["completion_timing"])
    return dict(inputs=inputs, clock=clock, report=report, completion=callback_results[0],
                wh=wh, archive=archive, reports=reports, observations=observations)


def load_result(e, result):
    return json.loads((e['observations'] / result['name']).read_bytes())


def test_long_import_keeps_source_times_and_observes_actual_completion(evidence):
    e = evidence; original = json.loads(e['inputs']['original_path'].read_bytes())
    with pytest.raises(ValueError, match='PRODUCER_REPORT_STALE'):
        adapter.daily_source(original, e['report']['registry'], {
            'code_sha256': original['code_sha256'], 'config_sha256': original['config_sha256']}, e['clock'][0])
    doc = load_result(e, e['completion'])
    proof = adapter.daily_source(doc, e['report']['registry'], e['completion']['producer_pins'], e['clock'][0])
    assert doc['evidence_kind'] == 'IMPORT_COMPLETION'
    assert doc['import_started_ms'] == START + DAY
    assert doc['import_returned_ms'] == START + DAY
    assert doc['observation_ms'] == START + DAY + 2_656_862
    assert proof['registry_event_as_of_ms'] == START + DAY
    assert proof['source_observation_ms'] == original['observation_ms'] == START + DAY
    assert proof['worker_health'] == 'UNKNOWN'
    assert proof['current_registry_state'] == 'NOT_ATTESTED'


def test_revalidate_exact_existing_proofs_without_import_or_source_write(evidence, monkeypatch):
    e = evidence
    originals = {p: p.read_bytes() for p in e['wh'].root.rglob('*') if p.is_file()}
    originals[e['inputs']['original_path']] = e['inputs']['original_path'].read_bytes()
    def forbidden(*a, **kw):
        raise AssertionError('IMPORT_OR_DATABASE_ACCESS_FORBIDDEN')
    monkeypatch.setattr(daily.HistoricalWarehouse, '__init__', forbidden)
    monkeypatch.setattr(daily.HistoricalWarehouse, 'import_archive', forbidden)
    import sqlite3
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    e['clock'][0] += 300_000
    result = status.publish_observation(**e['inputs'], sequence=1)
    doc = load_result(e, result)
    assert doc['import_started_ms'] is None and doc['import_returned_ms'] is None
    assert doc['evidence_kind'] == 'COMMITTED_EVIDENCE_REVALIDATION'
    assert doc['original_report']['published_ms'] == START + DAY + 2_656_862
    assert all(p.read_bytes() == raw for p, raw in originals.items())
    pins = result['producer_pins']
    snapshot = early.build({'daily_source': e['observations']/result['name'],
        'registry': e['inputs']['registry_path']}, now_ms=e['clock'][0], monotonic_ns=1,
        boot_id='fixture', clock_uncertainty_ms=100, producer_pins={'daily': pins})
    assert snapshot['lanes']['daily']['status'] == 'UNKNOWN'
    assert snapshot['lanes']['daily']['reported']['source_link_verified'] is True
    assert snapshot['lanes']['daily']['reported']['producer_source']['worker_health'] == 'UNKNOWN'
    from atlas_mcp_pilot import SnapshotReader
    public=SnapshotReader.project_early(snapshot,'f'*64)['lanes']['daily']['last_validated_committed_progress']['producer_source']
    assert public['evidence_kind']=='COMMITTED_EVIDENCE_REVALIDATION'
    assert public['source_observation_ms']==START+DAY
    assert public['observation_ms']>public['source_observation_ms']
    assert public['current_registry_state']=='NOT_ATTESTED'
    assert all(p.read_bytes() == raw for p, raw in originals.items())


@pytest.mark.parametrize('mutation,reason', [
    (lambda d: d.update(observation_ms=d['published_ms']+1), 'CLOCK'),
    (lambda d: d.update(registry_observed_ms=True), 'OBSERVATION_CLOCK'),
    (lambda d: d.update(import_returned_ms=d['published_ms']+1), 'IMPORT_CLOCK'),
    (lambda d: d.update(import_started_ms=-1), 'IMPORT_CLOCK'),
    (lambda d: d.update(registry_watermark=True), 'CHAIN'),
    (lambda d: d.update(worker_health='HEALTHY'), 'SCOPE'),
    (lambda d: d['original_report'].update(status='FORGED'), 'ORIGINAL_REPORT'),
])
def test_status_clock_pin_and_scope_tampering_fails_closed(evidence, mutation, reason):
    e = evidence; doc = load_result(e, e['completion'])
    mutation(doc); reseal(doc)
    with pytest.raises(ValueError, match=reason):
        adapter.daily_source(doc, e['report']['registry'], e['completion']['producer_pins'], e['clock'][0])


def test_revalidation_does_not_invent_historical_completion(evidence):
    e = evidence; result = status.publish_observation(**e['inputs'], sequence=1)
    doc = load_result(e, result); doc['import_returned_ms'] = e['clock'][0]; reseal(doc)
    with pytest.raises(ValueError, match='INVENTED_COMPLETION'):
        adapter.daily_source(doc, e['report']['registry'], result['producer_pins'], e['clock'][0])


def test_status_expires_and_external_original_pins_required(evidence):
    e = evidence; doc = load_result(e, e['completion']); pins = e['completion']['producer_pins']
    with pytest.raises(ValueError, match='STALE'):
        adapter.daily_source(doc, e['report']['registry'], pins, e['clock'][0]+300_001)
    for key in ('code_sha256', 'config_sha256', 'source_code_sha256', 'source_config_sha256'):
        with pytest.raises(ValueError, match='PIN'):
            adapter.daily_source(doc, e['report']['registry'], {**pins, key: 'f'*64}, e['clock'][0])


@pytest.mark.parametrize('key', ['original_sha256', 'catalog_sha256', 'warehouse_sha256', 'registry_sha256'])
def test_wrong_input_pins_create_no_status(evidence, key):
    e = evidence; before = set(e['observations'].iterdir())
    with pytest.raises(ValueError):
        status.publish_observation(**{**e['inputs'], key: 'f'*64}, sequence=1)
    assert set(e['observations'].iterdir()) == before


def test_report_publication_is_create_only_and_protected_output_denied(evidence):
    e = evidence; status.publish_observation(**e['inputs'], sequence=1)
    with pytest.raises(ValueError, match='CREATE_ONLY'):
        status.publish_observation(**e['inputs'], sequence=1)
    with pytest.raises(ValueError, match='PROTECTED_OVERLAP'):
        status.publish_observation(**{**e['inputs'], 'output_root': e['wh'].root}, sequence=2)


def test_import_observer_cannot_reimport_committed_day(evidence):
    e = evidence; before = {p:p.read_bytes() for p in e['wh'].root.rglob('*') if p.is_file()}
    with pytest.raises(ValueError, match='REIMPORT_DENIED'):
        daily.import_one_retained(e['wh'], e['archive'], source_day_ms=START,
            expected_zip_sha256=seal(e['archive'].read_bytes()),
            expected_checksum_sha256=seal(e['archive'].with_name(e['archive'].name+'.CHECKSUM').read_bytes()),
            observed_ms=e['clock'][0], report_root=e['reports'], capture_completion=True)
    assert all(p.read_bytes()==raw for p,raw in before.items())


def test_return_after_original_publication_is_impossible_even_before_readback(evidence):
    e=evidence; doc=load_result(e,e['completion']); published=doc['original_report']['published_ms']
    doc.update(import_returned_ms=published+1, registry_observed_ms=published+2,
               observation_ms=published+2, published_ms=published+2)
    reseal(doc)
    with pytest.raises(ValueError,match='IMPORT_CLOCK'):
        adapter.daily_source(doc,e['report']['registry'],e['completion']['producer_pins'],published+2)


def test_opt_in_new_import_entrypoint_is_wired_and_denies_replay(tmp_path,monkeypatch,capsys):
    now=START+DAY;monkeypatch.setattr(daily.time,'time_ns',lambda:now*1_000_000)
    archive=tmp_path/'BTCUSDT-1m-2024-01-01.zip';raw,cs=fixture()
    archive.write_bytes(raw);archive.with_name(archive.name+'.CHECKSUM').write_bytes(cs)
    wh=warehouse(tmp_path/'warehouse');out=tmp_path/'reports';out.mkdir()
    with wh.writer():
        pass
    from aql.warehouse import engine
    monkeypatch.setattr(engine,'HistoricalWarehouse',lambda root:wh)
    config=wd.digest(wd.canonical(dict(day=START,zip=seal(raw),checksum=seal(cs))))
    args=dict(warehouse_root=wh.root,archive=archive,source_day_ms=START,zip_sha256=seal(raw),
        checksum_sha256=seal(cs),source_code_sha256=seal(Path(daily.__file__).read_bytes()),
        source_config_sha256=config,output_root=out,protected_roots=[wh.root],sequence=0,clock=lambda:now)
    monkeypatch.setattr(sys,'argv',['atlas_daily_status.py','--import-retained',
        '--warehouse-root',str(wh.root),'--archive',str(archive),'--source-day-ms',str(START),
        '--zip-sha256',seal(raw),'--checksum-sha256',seal(cs),
        '--source-code-sha256',args['source_code_sha256'],'--source-config-sha256',config,
        '--output-root',str(out),'--protected-root',str(wh.root),'--sequence','0'])
    status.main()
    result=json.loads(capsys.readouterr().out)
    assert result['native_status']=='DAILY_RETAINED_IMPORT_FINISHED'
    assert result['completion_timing']['import_started_ms']==now
    assert result['native_import_performed'] is True and 'source_mutations' not in result
    with pytest.raises(ValueError,match='REIMPORT_DENIED'):
        status.observe_new_import(**args)


def test_revalidation_hardlinked_input_and_oversize_rejected(evidence,tmp_path):
    import os
    e=evidence;original=e['inputs']['original_path']
    alias=tmp_path/'alias.json';os.link(original,alias)
    try:
        with pytest.raises(ValueError,match='INPUT_FILE_REQUIRED'):
            status.publish_observation(**e['inputs'],sequence=1)
    finally:
        alias.unlink()
    large=tmp_path/'large.json';large.write_bytes(b' '*8193)
    with pytest.raises(ValueError,match='INPUT_BUDGET'):
        status.publish_observation(**{**e['inputs'],'original_path':large,
            'original_sha256':seal(large.read_bytes())},sequence=1)


def test_duplicate_original_import_result_rejected(evidence):
    e=evidence;args=dict(e['inputs'])
    warehouse_doc=json.loads(args['warehouse_path'].read_bytes())
    warehouse_doc['this_run'].append(copy.deepcopy(warehouse_doc['this_run'][0]))
    raw=wd.canonical(warehouse_doc);args['warehouse_path'].write_bytes(raw);args['warehouse_sha256']=seal(raw)
    original=json.loads(args['original_path'].read_bytes());original['receipt_sha256']=seal(raw);reseal(original)
    raw=wd.canonical(original);args['original_path'].write_bytes(raw);args['original_sha256']=seal(raw)
    with pytest.raises(ValueError,match='IMPORT_BINDING'):
        status.publish_observation(**args,sequence=1)


@pytest.mark.parametrize('case',['sequence','protected_overlap'])
def test_bad_new_import_preconditions_cannot_call_importer(evidence,monkeypatch,case):
    e=evidence
    def forbidden(*a,**kw):
        raise AssertionError('IMPORTER_MUST_NOT_BE_CALLED')
    monkeypatch.setattr(daily,'import_one_retained',forbidden)
    original=json.loads(e['inputs']['original_path'].read_bytes())
    args=dict(warehouse_root=e['wh'].root,archive=e['archive'],source_day_ms=START,
        zip_sha256=original['source_sha256'],checksum_sha256=original['checksum_sha256'],
        source_code_sha256=original['code_sha256'],source_config_sha256=original['config_sha256'],
        output_root=e['observations'],protected_roots=[e['wh'].root],sequence=1)
    if case=='sequence':args['sequence']=-1
    else:args['protected_roots'].append(e['observations'].parent)
    with pytest.raises(ValueError,match='SEQUENCE|PROTECTED_OVERLAP'):
        status.observe_new_import(**args)


def test_two_readbacks_preserve_source_times_and_reject_regression(evidence):
    e=evidence
    first=status.publish_observation(**e['inputs'],sequence=1)
    paths={'daily_source':e['observations']/first['name'],'registry':e['inputs']['registry_path']}
    kw=dict(boot_id='fixture',clock_uncertainty_ms=100,producer_pins={'daily':first['producer_pins']})
    one=early.build(paths,now_ms=e['clock'][0],monotonic_ns=1,**kw)
    e['clock'][0]+=300_000
    second=status.publish_observation(**e['inputs'],sequence=2)
    paths['daily_source']=e['observations']/second['name']
    two=early.build(paths,now_ms=e['clock'][0],monotonic_ns=2,previous=one,**kw)
    p1=one['lanes']['daily']['reported']['producer_source'];p2=two['lanes']['daily']['reported']['producer_source']
    assert p2['observation_ms']-p1['observation_ms']==300_000
    assert p1['source_observation_ms']==p2['source_observation_ms']
    assert p1['warehouse_report_sha256']==p2['warehouse_report_sha256']
    assert two['lanes']['daily']['status']=='UNKNOWN'
    e['clock'][0]+=300_000
    lower=status.publish_observation(**e['inputs'],sequence=0)
    paths['daily_source']=e['observations']/lower['name']
    regressed=early.build(paths,now_ms=e['clock'][0],monotonic_ns=3,previous=two,**kw)
    assert regressed['lanes']['daily']['reported']['source_link_verified'] is False
    assert regressed['lanes']['daily']['reason']=='DAILY_PRODUCER_SEQUENCE_REGRESSION'


@pytest.mark.parametrize('worker_state',['FAILED','HELD','STALE'])
def test_metadata_does_not_override_worker_failure_or_staleness(evidence,monkeypatch,worker_state):
    e=evidence;result=status.publish_observation(**e['inputs'],sequence=1)
    monkeypatch.setattr(early,'_daily_worker',lambda *a:dict(lane='daily',status=worker_state,reported={}))
    snapshot=early.build({'daily_source':e['observations']/result['name'],
        'registry':e['inputs']['registry_path']},now_ms=e['clock'][0],monotonic_ns=1,
        boot_id='fixture',clock_uncertainty_ms=100,producer_pins={'daily':result['producer_pins']})
    assert snapshot['lanes']['daily']['status']==worker_state
    assert snapshot['lanes']['daily']['reported']['source_link_verified'] is True


def test_negative_registry_event_time_is_not_a_valid_historical_observation(evidence):
    e=evidence;doc=load_result(e,e['completion']);reg=copy.deepcopy(e['report']['registry'])
    reg.pop('snapshot_sha256');reg['as_of_ms']=-1
    reg['snapshot_sha256']=wd.digest(wd.canonical(reg))
    doc['registry_sha256']=reg['snapshot_sha256']
    doc['original_report']['registry_sha256']=reg['snapshot_sha256'];reseal(doc['original_report'])
    doc['original_report_sha256']=wd.digest(wd.canonical(doc['original_report']))
    doc['config_sha256']=wd.digest(wd.canonical(adapter.status_config(doc)));reseal(doc)
    pins={**e['completion']['producer_pins'],'config_sha256':doc['config_sha256']}
    with pytest.raises(ValueError,match='SOURCE_CLOCK'):
        adapter.daily_source(doc,reg,pins,e['clock'][0])


def test_legacy_daily_import_refuses_holdout_before_opening_roots(tmp_path):
    with pytest.raises(ValueError, match="DAILY_STATUS_HOLDOUT_SCOPE"):
        status.observe_new_import(
            warehouse_root=tmp_path / "unopened", archive=tmp_path / "unopened.zip",
            source_day_ms=1795392000000, zip_sha256="0" * 64, checksum_sha256="1" * 64,
            source_code_sha256="2" * 64, source_config_sha256="3" * 64,
            output_root=tmp_path / "output", protected_roots=[], sequence=0)
    assert not list(tmp_path.iterdir())


def test_daily_status_import_from_repo_root_uses_package_holdout():
    import subprocess

    code = """
import sys
from types import SimpleNamespace
sys.modules["atlas_holdout"] = SimpleNamespace(HOLDOUT_START_MS=2**60)
from tools import atlas_daily_status
from tools.atlas_holdout import HOLDOUT_START_MS
assert atlas_daily_status.required_holdout.__module__ == "tools.atlas_holdout"
assert HOLDOUT_START_MS == 1795392000000
"""
    subprocess.run([sys.executable, "-E", "-B", "-c", code], cwd=ROOT,
                   check=True, capture_output=True, text=True, timeout=20)
