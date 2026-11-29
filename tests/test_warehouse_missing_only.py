"""Generated source plans and sealed rejection replay; no provider or host calls."""
from io import BytesIO
import json
import pytest
from aql.warehouse import resilient
from aql.warehouse.source import TransferBudget, VisionHTTP
from aql.warehouse.storage import canonical, seal
from tests.test_full_history import Source, source_object
from tests.test_resilient_history import malformed, invoke, two_days
from tests.test_warehouse import fixture, warehouse, START, DAY, KEY, AUTH


def test_exact_plan_bypasses_discovery_and_never_proves_global_history(tmp_path):
    raw, checksum = fixture()
    key2 = KEY.replace('2024-01-01', '2024-01-02')
    r2, c2 = fixture(START+DAY, key2)
    s = Source([], {KEY:(raw,checksum),key2:(r2,c2)})
    s.discover = lambda **kw: pytest.fail('NO_LISTING_NETWORK')
    r = invoke(warehouse(tmp_path), s, source_plan=[source_object(raw=raw)])
    assert s.calls == [KEY] and r['one_minute_rows'] == 1440
    assert r['source_plan_mode'] == 'EXACT_KEYS' and not r['full_history_verified']


def test_plan_pin_authority_duplicates_finality_and_path_guards(tmp_path):
    p=tmp_path/'plan.json'
    doc=dict(schema='aql.warehouse.exact-source-plan.v1',authority_sha256=seal(canonical(AUTH)),
             archives=[dict(key=KEY,size=100)])
    def load(body=doc, authority=AUTH, now=START+DAY):
        raw=canonical(body);p.write_bytes(raw)
        return resilient.load_plan(p,seal(raw),authority,now)
    assert load()[0]['key']==KEY
    with pytest.raises(ValueError,match='SOURCE_PLAN_AUTHORITY'):load(authority={**AUTH,'source_rights_ref':'different'})
    with pytest.raises(ValueError,match='NOT_FINAL'):load(now=START)
    with pytest.raises(ValueError,match='DUPLICATE'):load({**doc,'archives':doc['archives']*2})
    with pytest.raises(ValueError,match='SOURCE_PLAN_PIN'):resilient.load_plan(p,'0'*64,AUTH,START+DAY)


def test_persisted_native_rejection_has_no_reacquisition_and_stays_missing(tmp_path):
    listing, objects, k2=two_days();w=warehouse(tmp_path)
    first=invoke(w,Source(listing,objects));before=w.path('bars/2024-01-02.sqlite').read_bytes()
    s=Source(listing,{})
    second=invoke(w,s)
    assert s.calls==[] and second['one_minute_rows']==1440
    assert second['unresolved_source_obstacles'][0]['reused_rejection']
    assert second['pending_source_partitions']==[KEY]
    assert w.path('bars/2024-01-02.sqlite').read_bytes()==before
    assert not second['full_history_verified']


def test_explicit_unchanged_publisher_recheck_fetches_metadata_not_archive(tmp_path):
    bad,check=malformed(KEY);listing=[source_object(raw=bad)];w=warehouse(tmp_path)
    invoke(w,Source(listing,{KEY:(bad,check)}))
    s=Source(listing,{})
    seen=[]
    s.publisher_pin=lambda key:(seen.append(key) or seal(bad))
    r=invoke(w,s,recheck_rejected=True)
    assert seen==[KEY] and s.calls==[] and r['one_minute_rows']==0


def test_changed_publisher_identity_retries_strict_original(tmp_path):
    bad,bc=malformed(KEY);w=warehouse(tmp_path)
    invoke(w,Source([source_object(raw=bad)],{KEY:(bad,bc)}))
    good,gc=fixture();s=Source([source_object(raw=good)],{KEY:(good,gc)})
    s.publisher_pin=lambda key:seal(good)
    r=invoke(w,s,recheck_rejected=True)
    assert s.calls==[KEY] and r['one_minute_rows']==1440 and not r['failures']


def test_corrupt_rejection_evidence_fails_before_network(tmp_path):
    bad,bc=malformed(KEY);w=warehouse(tmp_path)
    invoke(w,Source([source_object(raw=bad)],{KEY:(bad,bc)}))
    p=next(p for p in w.path('quarantine').glob('*.json') if b'source-obstacle.v1' in p.read_bytes())
    p.write_bytes(p.read_bytes()+b' ')
    s=Source([source_object(raw=bad)],{})
    with pytest.raises(ValueError,match='OBSTACLE_OBJECT_PIN'):invoke(w,s)
    assert s.calls==[]


def test_body_wire_limit_includes_metadata_and_deadline_is_fail_closed():
    clock=[0.0];b=TransferBudget(max_seconds=2,max_bytes=5,clock=lambda:clock[0])
    assert b.read(BytesIO(b'abcdef'),20)==b'abcde' and b.received==5
    with pytest.raises(ValueError,match='SOURCE_RUN_BYTES'):b.read(BytesIO(b'x'),1)
    b=TransferBudget(max_seconds=2,max_bytes=10,clock=lambda:clock[0]);clock[0]=2
    with pytest.raises(ValueError,match='SOURCE_RUN_DEADLINE'):b.read(BytesIO(b'x'),1)


def test_budget_exhaustion_is_not_retried_as_source_obstacle(tmp_path):
    raw,c=fixture();s=Source([source_object(raw=raw)],{})
    def stop(*a,**kw):raise ValueError('SOURCE_RUN_BYTES')
    s.acquire=stop
    r=invoke(warehouse(tmp_path),s)
    assert r['failures'][0]['reason']=='SOURCE_RUN_BYTES' and not r['source_scan_exhausted']


def test_checksum_cannot_accept_budget_truncated_valid_prefix():
    from contextlib import closing
    body = ('a'*64+'  '+KEY.rsplit('/',1)[1]+'\n').encode()
    class Response(BytesIO):
        status=200
    source=VisionHTTP(authority=AUTH, opener=lambda *a,**k:Response(body+b'INVALID_EXTRA_DATA'),
                      budget=TransferBudget(max_seconds=2,max_bytes=len(body)))
    with pytest.raises(ValueError,match='SOURCE_RUN_BYTES'):source.publisher_pin(KEY)
    assert source.checksums=={}


def test_rejected_only_recheck_never_reacquires_accepted_source(tmp_path):
    raw,check=fixture();w=warehouse(tmp_path)
    invoke(w,Source([source_object(raw=raw)],{KEY:(raw,check)}))
    s=Source([source_object(raw=raw)],{})
    s.publisher_pin=lambda key:pytest.fail('ACCEPTED_SOURCE_MUST_NOT_BE_RECHECKED')
    r=invoke(w,s,recheck_rejected=True)
    assert s.calls==[] and r['one_minute_rows']==1440
