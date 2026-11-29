"""Optional failures cannot erase native commitment; native guard failures remain fatal."""
import json
from pathlib import Path
import pytest
from aql.warehouse import daily, full_history as fh, report_boundary
from aql.warehouse.storage import seal
from tests.test_warehouse import fixture, warehouse, START, DAY


def inputs(tmp_path):
    folder=tmp_path/'input';folder.mkdir()
    raw,checksum=fixture();p=folder/'BTCUSDT-1m-2024-01-01.zip'
    p.write_bytes(raw);p.with_name(p.name+'.CHECKSUM').write_bytes(checksum)
    reports=tmp_path/'reports';reports.mkdir()
    return warehouse(tmp_path/'warehouse'),p,reports,dict(source_day_ms=START,
        expected_zip_sha256=seal(raw),expected_checksum_sha256=seal(checksum),observed_ms=START+DAY)


def test_optional_worker_failure_after_daily_commit_is_degraded(tmp_path,monkeypatch):
    w,p,reports,kwargs=inputs(tmp_path)
    monkeypatch.setattr(report_boundary,'start',lambda:None)
    result=daily.import_one_retained(w,p,report_root=reports,capture_completion=True,**kwargs)
    assert result['status']=='DAILY_RETAINED_IMPORT_FINISHED'
    assert result['one_minute_rows']==1440
    assert result['optional_publication']['final']['status']=='DEGRADED'
    assert w.path('receipts/'+result['warehouse_receipt_sha256']+'.json').is_file()
    assert result['completion_timing']['import_started_ms']==START+DAY


def test_arbitrary_callback_is_denied_before_import(tmp_path):
    w,p,reports,kwargs=inputs(tmp_path)
    with pytest.raises(ValueError,match='DAILY_CALLBACK_UNSUPPORTED'):
        daily.import_one_retained(w,p,report_root=reports,completion_observer=lambda *a:None,**kwargs)
    assert not list(w.path('bars').glob('*.sqlite'))


def test_native_registry_failure_remains_fatal(tmp_path,monkeypatch):
    w,p,reports,kwargs=inputs(tmp_path)
    def fail():raise ValueError('REGISTRY_NATIVE_FAILURE')
    monkeypatch.setattr(w,'report',fail)
    with pytest.raises(ValueError,match='REGISTRY_NATIVE_FAILURE'):
        daily.import_one_retained(w,p,report_root=reports,**kwargs)


def test_optional_reporting_adds_no_catalog_read_after_native_commit(tmp_path,monkeypatch):
    w,p,reports,kwargs=inputs(tmp_path)
    old=Path.read_bytes
    def read(path):
        if path.parent==w.path('catalog') and path.name==kwargs['expected_zip_sha256']+'.json':
            if any(b'DAILY_RETAINED_IMPORT_FINISHED' in old(p) for p in w.path('receipts').glob('*.json')):
                pytest.fail('OPTIONAL_POSTCOMMIT_CATALOG_READ')
        return old(path)
    monkeypatch.setattr(Path,'read_bytes',read)
    monkeypatch.setattr(report_boundary,'start',lambda:None)
    r=daily.import_one_retained(w,p,report_root=reports,**kwargs)
    assert r['status']=='DAILY_RETAINED_IMPORT_FINISHED'
    assert r['optional_publication']['final']['status']=='DEGRADED'


def test_history_optional_publication_failure_preserves_terminal_native_receipt(tmp_path,monkeypatch):
    w=warehouse(tmp_path)
    with w.writer():
        pass
    monkeypatch.setattr(fh,'protected_snapshot',lambda _: {'protected':True})
    monkeypatch.setattr(fh,'admitted_gap_ranges',lambda *a:[fh.GAP])
    monkeypatch.setattr(fh,'catalog_index',lambda *a:{})
    def run(*a,progress,**kw):
        with w.writer():
            for i in range(3):progress(dict(event='ARCHIVE_IMPORTED',key='fixture'+str(i),inserted_rows=1))
        return dict(internal_gaps=[fh.GAP],acquisition_plan_exhausted=True,
                    latest_published_close_reached=True,failures=[])
    monkeypatch.setattr(fh,'run',run)
    monkeypatch.setattr(report_boundary,'start',lambda:None)
    r=fh.continue_history(w,object(),clock_ms=lambda:START+DAY,report_root=tmp_path/'offline')
    assert r['accepted_prefix_unchanged'] and r['all_published_partitions_ingested']
    assert r['optional_publication']['final']['status']=='DEGRADED'
    assert w.path('receipts/'+r['receipt_file']).is_file()


def test_named_status_wrapper_preserves_commit_when_optional_worker_unavailable(tmp_path,monkeypatch):
    import atlas_daily_status as status
    from aql.warehouse import engine
    w,p,reports,kwargs=inputs(tmp_path)
    with w.writer():pass
    monkeypatch.setattr(engine,'HistoricalWarehouse',lambda root:w)
    monkeypatch.setattr(report_boundary,'start',lambda:None)
    config=seal(json.dumps(dict(day=START,zip=kwargs['expected_zip_sha256'],
        checksum=kwargs['expected_checksum_sha256']),sort_keys=True,separators=(',',':')).encode())
    r=status.observe_new_import(warehouse_root=w.root,archive=p,source_day_ms=START,
        zip_sha256=kwargs['expected_zip_sha256'],checksum_sha256=kwargs['expected_checksum_sha256'],
        source_code_sha256=seal(Path(daily.__file__).read_bytes()),source_config_sha256=config,
        output_root=reports,protected_roots=[w.root],sequence=0,clock=lambda:START+DAY)
    assert r['status']=='NATIVE_COMMITTED_OPTIONAL_STATUS_DEGRADED'
    assert r['native_status']=='DAILY_RETAINED_IMPORT_FINISHED'
    assert w.path('receipts/'+r['warehouse_receipt_sha256']+'.json').is_file()
