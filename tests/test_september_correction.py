"""Generated-only policy fixtures. Never downloads publisher data during CI."""
import copy
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_STORED

import pytest

from aql.warehouse import september_correction as sc
from aql.warehouse.engine import parse_archive
from aql.warehouse.storage import seal
from tests.test_warehouse import fixture, warehouse
from tests.test_eth_legacy_metadata import legacy_metadata, retain_pair


def pack(csv):
    out = BytesIO()
    with ZipFile(out,'w',compression=ZIP_STORED) as z:
        z.writestr(sc.NAME[:-4]+'.csv',csv)
    raw=out.getvalue()
    return raw,(seal(raw)+'  '+sc.NAME).encode()


@pytest.fixture(scope='module')
def generated_source():
    records=[]
    for opened in range(sc.START,sc.END,60000):
        if sc.GAP[0] <= opened < sc.GAP[1]:
            continue
        closed=opened+59999
        if opened == 1504713540000:
            closed=1504713600000
        records.append(f'{opened},1,2,1,1,3,{closed},4,1,2,3,0\n')
    csv=''.join(records).encode()
    raw,checksum=pack(csv)
    return raw,checksum,csv


@pytest.fixture
def policy(monkeypatch,generated_source):
    raw,checksum,csv=generated_source
    # TEST_ONLY substitution: production constants remain exact publisher pins.
    monkeypatch.setattr(sc,'SEPT_PIN',seal(raw))
    monkeypatch.setattr(sc,'CHECKSUM_PIN',seal(checksum))
    monkeypatch.setattr(sc,'CSV_PIN',seal(csv))
    return raw,checksum,csv


def test_exact_transform_preserves_every_other_native_field_and_byte(policy):
    raw,checksum,csv=policy
    derived,local_check,lineage=sc.derive(raw,checksum)
    with ZipFile(BytesIO(derived)) as z:
        changed=z.read(z.namelist()[0])
    before,after=csv.splitlines(keepends=True),changed.splitlines(keepends=True)
    assert before[:8159] == after[:8159] and before[8160:] == after[8160:]
    a,b=before[8159].split(b','),after[8159].split(b',')
    assert a[:6] == b[:6] and a[7:] == b[7:]
    assert (a[6],b[6]) == (b'1504713600000',b'1504713599999')
    assert sc.derive(raw,checksum) == (derived,local_check,lineage)
    assert lineage['version'] == 1 and lineage['authorizing_decision'] == sc.DECISION
    assert lineage['missing_minutes'] == 420 and not lineage['full_history_verified']
    assert lineage['derived_csv_sha256'] == seal(changed)
    with pytest.raises(ValueError,match='NATIVE_TIME_OR_MARKET_FIELDS'):
        parse_archive(raw,checksum,sc.SEPT_KEY,sc.END)
    rows,_=parse_archive(derived,local_check,sc.SEPT_KEY,sc.END)
    assert len(rows) == 42780


@pytest.mark.parametrize('field', ['original_zip','original_checksum','original_csv'])
def test_each_original_pin_is_mandatory(policy,monkeypatch,field):
    raw,checksum,_=policy
    if field == 'original_zip':raw+=b'x'
    elif field == 'original_checksum':checksum+=b'\n'
    else:monkeypatch.setattr(sc,'CSV_PIN','0'*64)
    with pytest.raises(ValueError,match='PIN_MISMATCH'):
        sc.derive(raw,checksum)


@pytest.mark.parametrize('kind',['target_field','target_open','extra_price_anomaly','row_census'])
def test_policy_never_corrects_extra_anomalies(policy,monkeypatch,kind):
    _,_,csv=policy
    records=csv.splitlines(keepends=True)
    if kind == 'row_census':records.pop()
    else:
        idx=8159 if kind != 'extra_price_anomaly' else 100
        row=records[idx].split(b',')
        if kind == 'target_field':row[6]=b'1504713600001'
        elif kind == 'target_open':row[0]=b'1504713480000'
        else:row[1]=b'-1'
        records[idx]=b','.join(row)
    csv=b''.join(records)
    raw,checksum=pack(csv)
    monkeypatch.setattr(sc,'SEPT_PIN',seal(raw));monkeypatch.setattr(sc,'CHECKSUM_PIN',seal(checksum))
    monkeypatch.setattr(sc,'CSV_PIN',seal(csv))
    with pytest.raises(ValueError):sc.derive(raw,checksum)


@pytest.mark.parametrize('kind',['lineage','derived_bytes','checksum','wrong_source'])
def test_unapproved_derivation_or_artifact_rejected_before_store_mutation(policy,tmp_path,kind):
    original,check,_=policy
    derived,local,lineage=sc.derive(original,check)
    w=warehouse(tmp_path)
    with w.writer():
        w.write_once(f'raw/{sc.SEPT_PIN}.zip',original)
        w.write_once(f'raw/{sc.CHECKSUM_PIN}.CHECKSUM',check)
        key=sc.SEPT_KEY
        if kind=='lineage':lineage={**lineage,'authorizing_decision':'UNAPPROVED'}
        elif kind=='derived_bytes':derived+=b'x'
        elif kind=='checksum':local+=b'\n'
        else:key=key.replace('2017-09.zip','2017-10.zip')
        with pytest.raises(ValueError):sc.verify_derivative(w,derived,local,key,lineage)
        assert not list((tmp_path/'bars').glob('*.sqlite'))


def initialize(w,policy,monkeypatch):
    original,check,_=policy
    key=sc.SEPT_KEY.replace('2017-09.zip','2017-08.zip')
    august,augcheck=fixture(1502942400000,key,count=21360)
    with w.writer():
        w.import_archive(august,augcheck,key,observed_ms=sc.END)
        w.write_once(f'raw/{sc.SEPT_PIN}.zip',original)
        w.write_once(f'raw/{sc.CHECKSUM_PIN}.CHECKSUM',check)
    monkeypatch.setattr(sc,'AUGUST_PIN',seal(august))
    monkeypatch.setattr(sc,'AUGUST_SHARDS',sc._august_snapshot(w)['shard_sha256'])


def test_apply_replay_restart_and_retained_runner_preserve_august_and_gap(policy,tmp_path,monkeypatch):
    w=warehouse(tmp_path)
    initialize(w,policy,monkeypatch)
    before={p.name:p.read_bytes() for p in (tmp_path/'bars').glob('*.sqlite')}
    result=sc.apply_correction(w,observed_ms=sc.END)
    assert result['september_rows'] == 42780 and result['missing_minutes'] == 420
    assert result['august_unchanged'] and result['original_bytes_unchanged']
    assert result['warehouse']['one_minute_rows'] == 64140
    registry = result['warehouse']['registry']
    assert registry['physical_rows'] == 64140 and registry['internal_gaps'] == [sc.GAP]
    correction = [s for s in registry['sources'] if s['derivation'] is not None]
    assert len(correction) == 1 and correction[0]['derivation'] == result['lineage']
    from aql.warehouse.registry import history
    corrected_events = [e for e in history(w) if e['event_type'] == 'APPROVED_DERIVED_CORRECTION']
    assert len(corrected_events) == 1 and corrected_events[0]['policy_ref'] == sc.POLICY
    from aql.warehouse.registry import adopt_existing
    adoption = adopt_existing(w)
    assert adoption['admission_operations'] == adoption['source_network_calls'] == 0
    assert adoption['warehouse']['registry'] == registry
    assert result['september_gaps'] == result['warehouse']['internal_gaps'] == [sc.GAP]
    assert result['full_history_verified'] is False
    for name,raw in before.items():assert (tmp_path/'bars'/name).read_bytes() == raw
    replay=sc.apply_correction(warehouse(tmp_path),observed_ms=sc.END+86400000)
    assert replay['import_result']['inserted_rows'] == 0
    assert replay['import_result']['duplicate_rows'] == 42780
    from aql.warehouse.runner import run
    class Source:
        authority={}
        def discover(self,now_ms):
            return [dict(key=sc.SEPT_KEY,start_ms=sc.START,end_ms=sc.END,size=100)]
        def acquire(self,*a,**k):raise AssertionError('RETAINED_DERIVATIVE_MUST_NOT_REDOWLOAD_ORIGINAL')
    retained=run(w,Source(),now_ms=sc.END)
    assert not retained['full_history_verified'] and retained['internal_gaps'] == [sc.GAP]
    import json
    catalog=json.loads((tmp_path/f"catalog/{result['lineage']['derived_zip_sha256']}.json").read_bytes())
    assert catalog['source_kind'] == 'OWNER_AUTHORIZED_DERIVATIVE'
    assert catalog['publisher_integrity'] == 'ORIGINAL_PINNED_DERIVATIVE_LOCAL_CHECKSUM'


def test_crash_after_some_september_shards_recovers_without_touching_august(policy,tmp_path,monkeypatch):
    from aql.warehouse import commit

    w=warehouse(tmp_path);initialize(w,policy,monkeypatch)
    replace=commit.durable_replace
    def crash(source,target):
        if Path(target).name == '2017-09-03.sqlite':raise OSError('TEST_ONLY_POWER_INTERRUPTION')
        return replace(source,target)
    monkeypatch.setattr(commit,'durable_replace',crash)
    with pytest.raises(OSError,match='POWER_INTERRUPTION'):
        sc.apply_correction(w,observed_ms=sc.END)
    monkeypatch.setattr(commit,'durable_replace',replace)
    result=sc.apply_correction(warehouse(tmp_path),observed_ms=sc.END+86400000)
    assert result['september_rows'] == 42780 and result['august_unchanged']
    assert result['september_gaps'] == [sc.GAP]


def test_prior_owner_august_hash_mismatch_stops_before_derivative_writes(policy,tmp_path,monkeypatch):
    w=warehouse(tmp_path);initialize(w,policy,monkeypatch)
    monkeypatch.setattr(sc,'AUGUST_SHARDS',{})
    before={str(p.relative_to(tmp_path)):p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    with pytest.raises(ValueError,match='AUGUST_BASELINE_MISMATCH'):
        sc.apply_correction(w,observed_ms=sc.END)
    after={str(p.relative_to(tmp_path)):p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert before == after


def test_derivative_budget_failure_never_imports_september(policy,tmp_path,monkeypatch):
    w=warehouse(tmp_path);initialize(w,policy,monkeypatch)
    before=sc._august_snapshot(w)
    original_budget=w.budget
    def bounded(size):
        if size > 1000000:raise ValueError('WAREHOUSE_BUDGET_EXCEEDED')
        return original_budget(size)
    monkeypatch.setattr(w,'budget',bounded)
    with pytest.raises(ValueError,match='BUDGET_EXCEEDED'):
        sc.apply_correction(w,observed_ms=sc.END)
    assert sc._august_snapshot(w) == before
    assert not list((tmp_path/'bars').glob('2017-09-*.sqlite'))


def test_existing_bar_inside_authorized_missing_gap_is_never_hidden(policy,tmp_path,monkeypatch):
    w=warehouse(tmp_path);initialize(w,policy,monkeypatch)
    from aql.research_bar_store import ResearchBarStore
    path=tmp_path/'bars/2017-09-06.sqlite'
    with ResearchBarStore(path) as store:
        store.insert_1m(dict(symbol='BTCUSDT',interval='1m',open_ms=sc.GAP[0],final=True,
                            o='1',h='2',l='1',c='1',v='0',source_sha256='9'*64,
                            available_at_ms=sc.END),source_class='RETROSPECTIVE_NON_PIT')
    before={p.name:p.read_bytes() for p in (tmp_path/'bars').glob('*.sqlite')}
    with pytest.raises(ValueError,match='UNEXPECTED_EXISTING_SEPTEMBER_BAR'):
        sc.apply_correction(w,observed_ms=sc.END)
    assert before == {p.name:p.read_bytes() for p in (tmp_path/'bars').glob('*.sqlite')}


def pack_eth(csv):
    out = BytesIO()
    with ZipFile(out, 'w', compression=ZIP_STORED) as archive:
        archive.writestr(sc.ETH_NAME[:-4] + '.csv', csv)
    raw = out.getvalue()
    return raw, f'{seal(raw)}  {sc.ETH_NAME}'.encode()


@pytest.fixture
def eth_source(monkeypatch, generated_source):
    csv = generated_source[2]
    raw, checksum = pack_eth(csv)
    monkeypatch.setattr(sc, 'ETH_ZIP_PIN', seal(raw))
    monkeypatch.setattr(sc, 'ETH_CHECKSUM_PIN', seal(checksum))
    return raw, checksum, csv


@pytest.mark.parametrize('mismatch', ['zip', 'checksum', 'line', 'value'])
def test_eth_derivation_rejects_out_of_scope_original(monkeypatch, eth_source, mismatch):
    raw, checksum, csv = eth_source
    if mismatch in ('line', 'value'):
        lines = csv.splitlines(keepends=True)
        fields = lines[8159].split(b',')
        fields[6] = b'1504713599999' if mismatch == 'line' else b'1504713600001'
        lines[8159] = b','.join(fields)
        if mismatch == 'line':
            fields = lines[8158].split(b',')
            fields[6] = b'1504713540000'
            lines[8158] = b','.join(fields)
        raw, checksum = pack_eth(b''.join(lines))
        monkeypatch.setattr(sc, 'ETH_ZIP_PIN', seal(raw))
        monkeypatch.setattr(sc, 'ETH_CHECKSUM_PIN', seal(checksum))
    elif mismatch == 'zip':
        raw += b'changed'
    else:
        checksum += b'\n'
    with pytest.raises(ValueError, match='EXACT_ROW_FIELD_REQUIRED|ORIGINAL_PIN_MISMATCH'):
        sc.derive_eth(raw, checksum)


def test_eth_candidate_cannot_admit_while_decision_pending(tmp_path, monkeypatch, eth_source):
    monkeypatch.setattr(sc, 'ETH_DECISION', 'PENDING')
    raw, checksum, _ = eth_source
    target = warehouse(tmp_path / 'trial', symbol='ETHUSDT')
    candidate, local_check, lineage = sc.derive_eth(raw, checksum)
    assert lineage['authorizing_decision'] == 'PENDING'
    with pytest.raises(ValueError, match='ETH_CORRECTION_OWNER_DECISION_PENDING'):
        sc.verify_derivative(target, candidate, local_check, sc.ETH_KEY, lineage)
    with pytest.raises(ValueError, match='ETH_CORRECTION_OWNER_DECISION_PENDING'):
        sc.apply_eth_correction(target, observed_ms=sc.END)
    assert not target.base_root.exists()


@pytest.mark.parametrize(('symbol', 'month'), [('BTCUSDT', '2017-09'), ('ETHUSDT', '2017-10')])
def test_eth_candidate_rejects_other_symbol_or_month(tmp_path, monkeypatch, eth_source, symbol, month):
    monkeypatch.setattr(sc, 'ETH_DECISION', 'SYNTHETIC_TEST_ONLY')
    candidate, local_check, lineage = sc.derive_eth(*eth_source[:2])
    target = warehouse(tmp_path, symbol=symbol)
    key = sc.ETH_KEY.replace('2017-09', month)
    with pytest.raises(ValueError, match='DERIVATION_SCOPE_REQUIRED'):
        sc.verify_derivative(target, candidate, local_check, key, lineage)


def legacy_eth_rejection():
    return dict(schema='aql.warehouse.rejection.v1', key=sc.ETH_KEY,
                source_sha256=sc.ETH_ZIP_PIN, checksum_sha256=sc.ETH_CHECKSUM_PIN,
                observed_ms=sc.END, reason='NATIVE_TIME_OR_MARKET_FIELDS',
                policy_ref='STRICT_NATIVE_VALIDATION', trading_authority='NONE')


@pytest.mark.parametrize(('field', 'value'), [
    ('key', sc.ETH_KEY.replace('2017-09', '2017-10')),
    ('reason', 'SOURCE_BAR_CONFLICT'),
    ('source_sha256', '0' * 64),
    ('checksum_sha256', '0' * 64),
    ('schema', None),
    ('schema', 'aql.warehouse.rejection.v2'),
    ('schema', 'aql.warehouse.rejection.v1.extra'),
    ('symbol', 'BTCUSDT'),
])
def test_eth_legacy_rejection_scope_mismatch(tmp_path, eth_source, field, value):
    from tools.warehouse_nine import quarantine_census

    record = legacy_eth_rejection()
    target = warehouse(tmp_path, symbol=value if field == 'symbol' else sc.ETH_SYMBOL)
    if field == 'schema' and value is None:
        record.pop(field)
    elif field != 'symbol':
        record[field] = value
    with target.writer():
        target.document('quarantine', record)
    census = quarantine_census(target)
    assert census['integrity_quarantine_records'] == 1
    assert census['documented_eth_anomaly_records'] == 0


@pytest.mark.parametrize('change', [
    'null-diagnostic', 'empty-diagnostic', 'false-diagnostic', 'populated-diagnostic',
    'key-alias', 'reason-alias',
])
def test_eth_legacy_rejection_requires_exact_engine_fields(tmp_path, eth_source, change):
    from tools.warehouse_nine import quarantine_census, recognized_eth_rejection

    row = legacy_eth_rejection()
    if change == 'key-alias':
        row['source_key'] = row.pop('key')
    elif change == 'reason-alias':
        row['validator_error'] = row.pop('reason')
    else:
        row['native_diagnostic'] = {
            'null-diagnostic': None,
            'empty-diagnostic': {},
            'false-diagnostic': False,
            'populated-diagnostic': dict(source_zip_sha256=sc.ETH_ZIP_PIN,
                                         checksum_sha256=sc.ETH_CHECKSUM_PIN),
        }[change]
    target = warehouse(tmp_path, symbol=sc.ETH_SYMBOL)
    raw, checksum, _ = eth_source
    with target.writer():
        target.write_once(f'raw/{sc.ETH_ZIP_PIN}.zip', raw)
        target.write_once(f'raw/{sc.ETH_CHECKSUM_PIN}.CHECKSUM', checksum)
        target.document('quarantine', row)
    assert not recognized_eth_rejection(target, row)
    census = quarantine_census(target)
    assert census['integrity_quarantine_records'] == 1
    assert census['documented_eth_anomaly_records'] == 0


@pytest.mark.parametrize('change', ['missing', 'altered'])
def test_eth_legacy_rejection_needs_retained_publisher_bytes(tmp_path, eth_source, change):
    from tools.warehouse_nine import quarantine_census

    original, checksum, _ = eth_source
    target = warehouse(tmp_path, symbol=sc.ETH_SYMBOL)
    with target.writer():
        target.document('quarantine', legacy_eth_rejection())
        target.write_once(f'raw/{sc.ETH_CHECKSUM_PIN}.CHECKSUM', checksum)
        if change == 'altered':
            target.write_once(f'raw/{sc.ETH_ZIP_PIN}.zip', original + b'changed')
    with pytest.raises((FileNotFoundError, ValueError)):
        quarantine_census(target)


def test_eth_exact_derivation_ingest_and_native_readback(tmp_path, eth_source):
    assert sc.ETH_DECISION == 'ACCEPT_AND_DOCUMENT_GAPS'
    with pytest.raises(ValueError, match='ETH_CORRECTION_REQUIRE_AUTHORIZED_NINE_ACQUISITION'):
        sc.apply_eth_correction(warehouse(tmp_path, symbol='ETHUSDT'), observed_ms=sc.END)
    original, checksum, csv = eth_source
    from tools import warehouse_nine as nine

    root = tmp_path / 'DataWarehouse'
    with warehouse(root).writer():
        pass
    target = warehouse(root, symbol='ETHUSDT')
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(nine.canonical(nine.AUTHORITY))
    with pytest.raises(ValueError, match='NATIVE_TIME_OR_MARKET_FIELDS'):
        parse_archive(original, checksum, sc.ETH_KEY, sc.END, symbol='ETHUSDT')
    with target.writer():
        archived = target.write_once(f'raw/{sc.ETH_ZIP_PIN}.zip', original)
        manifest = target.write_once(f'raw/{sc.ETH_CHECKSUM_PIN}.CHECKSUM', checksum)
    from aql.warehouse import gap_registry
    from aql.warehouse.runner import catalog_index
    from tools.warehouse_nine import quarantine_census

    class Publisher:
        symbol = sc.ETH_SYMBOL
        authority = nine.AUTHORITY

        def discover(self, *, now_ms):
            return [dict(key=sc.ETH_KEY, size=len(original), start_ms=sc.START, end_ms=sc.END)]

        def acquire(self, _store, key, *, expected_size):
            assert key == sc.ETH_KEY and expected_size == len(original)
            return archived, checksum

    with target.writer():
        target.document('quarantine', dict(
            key=sc.ETH_KEY, reason='NATIVE_TIME_OR_MARKET_FIELDS',
            native_diagnostic=dict(source_zip_sha256=sc.ETH_ZIP_PIN,
                                   checksum_sha256=sc.ETH_CHECKSUM_PIN)))
        target.document('quarantine', legacy_eth_rejection())
    before = {path.name: seal(path.read_bytes()) for path in target.path('quarantine').iterdir()}
    assert len(before) == 2
    assert nine.recognized_eth_rejection(target, legacy_eth_rejection())
    census = quarantine_census(target)
    assert census['integrity_quarantine_records'] == 0
    assert census['documented_eth_anomaly_records'] == 2
    with pytest.raises(ValueError, match='REGISTRY_COMMITTED_EVIDENCE_PENDING_SYNC'):
        target.report()
    # A completed runner/import records these immutable incidents in registry history.
    with target.writer():
        target.rebuild_registry()
    assert target.path('catalog/warehouse-policy.json').is_file()
    compact = nine.compact_report(target, target.report())
    assert all(compact[key] == value for key, value in census.items())
    assert compact['quarantine_zip_count'] == 0

    calls = []
    def source_factory(**kwargs):
        calls.append(kwargs)
        return Publisher()

    free_space = lambda _: 2 * nine.RESERVE_BYTES
    assert nine.check_prerequisites(tmp_path, 'trial', factory=warehouse,
                                    free_space=free_space) == nine.AUTHORITY
    kwargs = dict(mode='trial', factory=warehouse, source_factory=source_factory,
                  free_space=free_space, now_ms=sc.END)
    blocked = nine.execute(tmp_path, **kwargs)
    assert blocked['status'] == 'STOP' and blocked['reason'] == 'BACKFILL_TRIAL_PROGRESS_REQUIRED'
    assert {path.name: seal(path.read_bytes()) for path in target.path('quarantine').iterdir()} == before

    # Exercise the separate resume case with a valid synthetic checkpoint.
    from aql.warehouse.resume import BackfillProgress
    with target.writer():
        BackfillProgress(target).refresh(catalog_index(target))
    trial = nine.execute(tmp_path, **kwargs)
    assert trial['status'] == 'PASS', trial.get('reason')
    assert calls == [dict(authority=nine.AUTHORITY, symbol=sc.ETH_SYMBOL)] * 2
    assert trial['symbol_reports'][0]['documented_eth_anomaly_records'] == 2
    report = target.report()
    lineage = catalog_index(target)[sc.ETH_KEY][0]['derivation']
    assert lineage['symbol'] == 'ETHUSDT' and lineage['source_key'] == sc.ETH_KEY
    assert lineage['authorizing_decision'] == 'ACCEPT_AND_DOCUMENT_GAPS'
    assert lineage['missing_open_time_ranges'] == [sc.GAP]
    assert lineage['missing_minutes'] == 420 and lineage['provisional_pending_final_g0']
    assert lineage['trading_authority'] == 'NONE' and lineage['pit_oos'] == 'NOT_ATTESTED'
    assert lineage['checksum_kind'] == 'LOCAL_DERIVATIVE_DIGEST_NOT_PUBLISHER_CHECKSUM'
    assert archived.read_bytes() == original and manifest.read_bytes() == checksum

    lines = csv.splitlines(keepends=True)
    fields = lines[8159].split(b',')
    fields[6] = b'1504713599999'
    lines[8159] = b','.join(fields)
    corrected = target.path(f"raw/{lineage['derived_zip_sha256']}.zip")
    with ZipFile(corrected) as archive:
        assert archive.read(sc.ETH_NAME[:-4] + '.csv') == b''.join(lines)
    local = target.path(f"raw/{lineage['derived_local_checksum_sha256']}.CHECKSUM").read_bytes()
    expected, _ = parse_archive(corrected.read_bytes(), local, sc.ETH_KEY, sc.END, symbol='ETHUSDT')
    actual = []
    for day in range(sc.START, sc.END, 86_400_000):
        actual.extend(target._existing(day))
    assert [row['constituent_sha256'] for row in actual] == [
        row['constituent_sha256'] for row in expected
    ]
    assert [row['open_ms'] for row in actual] == [row['open_ms'] for row in expected]
    assert report['one_minute_rows'] == 42780 and report['internal_gaps'] == [sc.GAP]
    ledger = gap_registry.read(target)
    assert ledger['status'] == 'ACQUIRED_WITH_GAPS'
    assert ledger['incidents'][0]['source'] == sc.ETH_KEY
    assert {path.name: seal(path.read_bytes()) for path in target.path('quarantine').iterdir()} == before
    assert ledger['missing_candles'] == 420
    assert ledger['source_archives'][0]['anomaly']['native_csv_line'] == 8160
    assert ledger['source_archives'][0]['publisher_zip_sha256'] == sc.ETH_ZIP_PIN


def test_legacy_eth_trial_adopts_verified_august_without_rewriting(tmp_path, eth_source, monkeypatch, legacy_metadata):
    from aql.warehouse.resume import BackfillProgress, PROGRESS
    from aql.warehouse.runner import catalog_index
    from tools import warehouse_nine as nine

    root = tmp_path / 'DataWarehouse'
    with warehouse(root).writer():
        pass
    target = warehouse(root, symbol=sc.ETH_SYMBOL)
    august_key = sc.ETH_KEY.replace('2017-09', '2017-08')
    august_end = sc.START
    august_start = august_end - 31 * 86_400_000
    raw, checksum = fixture(start=august_end - 21360 * 60000, key=august_key, count=21360)
    september, manifest, _ = eth_source
    with target.writer():
        target.import_archive(raw, checksum, august_key, observed_ms=august_end)
        target.write_once(f'raw/{sc.ETH_ZIP_PIN}.zip', september)
        target.write_once(f'raw/{sc.ETH_CHECKSUM_PIN}.CHECKSUM', manifest)
        other = target.document('quarantine', legacy_eth_rejection())
        failure = dict(key=sc.ETH_KEY, reason='NATIVE_TIME_OR_MARKET_FIELDS',
                       native_diagnostic=dict(source_zip_sha256=sc.ETH_ZIP_PIN,
                                              checksum_sha256=sc.ETH_CHECKSUM_PIN))
        target.document('quarantine', failure)
        target.rebuild_registry()
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'warehouse-gap-authority.json').write_bytes(nine.canonical(nine.AUTHORITY))
    assert not target.path(PROGRESS).exists()
    assert len(list(target.path('bars').glob('*.sqlite'))) == 15
    assert len(list(target.path('catalog/registry').glob('event-*.json'))) == 3
    source, = catalog_index(target)[august_key]
    listing, historical = legacy_metadata(target, source, failure, other.stem)
    retain_pair(target, monkeypatch, listing, historical)
    before = {p: seal(p.read_bytes()) for p in target._owned_paths() if p.is_file()}

    class RetainedPublisher:
        authority = nine.AUTHORITY
        symbol = sc.ETH_SYMBOL

        def discover(self, *, now_ms):
            assert now_ms >= august_end
            return [dict(key=august_key, size=len(raw), start_ms=august_start, end_ms=august_end)]

        def acquire(self, *_args, **_kwargs):
            pytest.fail('retained August archive must not be downloaded')

    extra = target.path('catalog/' + 'a' * 64 + '.json')
    extra.write_bytes(b'{}')
    blocked = nine.execute(tmp_path, mode='trial', factory=warehouse,
                           source_factory=lambda **_: RetainedPublisher(),
                           free_space=lambda _: 2 * nine.RESERVE_BYTES, now_ms=sc.END)
    assert blocked['status'] == 'STOP' and blocked['reason'] == 'BACKFILL_TRIAL_PROGRESS_REQUIRED'
    assert not target.path(PROGRESS).exists()
    assert {p: seal(p.read_bytes()) for p in before} == before
    extra.unlink()  # Remove the synthetic test injection only.

    result = nine.execute(tmp_path, mode='trial', factory=warehouse,
                          source_factory=lambda **_: RetainedPublisher(),
                          free_space=lambda _: 2 * nine.RESERVE_BYTES, now_ms=sc.END)
    assert result['status'] == 'PASS', result.get('reason')
    assert result['symbol_reports'][0]['one_minute_rows'] == 21360
    assert result['symbol_reports'][0]['documented_eth_anomaly_records'] == 2
    progress = BackfillProgress(target)
    assert progress.last['2017-08']['key'] == august_key
    progress.validate(catalog_index(target))
    assert {p: seal(p.read_bytes()) for p in before} == before
