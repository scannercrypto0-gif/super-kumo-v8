"""Frozen synthetic upstream read schema, integrity and denominator guards."""
from copy import deepcopy
import pytest
from aql.observation.contracts import digest
from aql.paper_sim.adapter import signals_from_prospective


def document():
    run=dict(strategy_id="fixture",strategy_version="v1",definition_sha256="a"*64,
             config_sha256="b"*64,evaluator_sha256="c"*64,strategy_fixture_sha256="d"*64,
             journal_instance="synthetic-journal",evidence_mode="SYNTHETIC_TESTED")
    rows=[]
    for i,state in enumerate(("ENTRY_SIGNAL","EXIT_SIGNAL","NO_SIGNAL","REJECTED","UNKNOWN")):
        parent=dict(key=f"BTCUSDT:15m:{i*900000}",close_ms=(i+1)*900000-1,
                    open_ms=i*900000,ingested_ms=(i+1)*900000,commit_ms=(i+1)*900000+1,
                    bar_checksum="a"*64,content_sha256="b"*64,g1_receipt_sha256="c"*64)
        decision=dict(run=run,parent=parent,cutoff_ms=(i+1)*900000+2,state=state,
                      reason=None,inputs=[],trading_authority="NONE")
        decision["opportunity_id"]=digest(decision) if state in {"ENTRY_SIGNAL","EXIT_SIGNAL"} else None
        rows.append(dict(decision=decision,decision_sha256=digest(decision),source_valid=True,
                         horizons=[{"value":"THIS_FUTURE_LABEL_MUST_NOT_BE_USED"}]))
    body=dict(schema="aql.g2.prospective-verified-read.v1",run=run,as_of_ms=6000000,
              rows=rows,visible_sha256=digest(rows),trading_authority="NONE")
    return {**body,"sha256":digest(body)}


def reseal(d):
    for row in d["rows"]:
        row["decision_sha256"]=digest(row["decision"])
    d["visible_sha256"]=digest(d["rows"])
    d["sha256"]=digest({k:v for k,v in d.items() if k!="sha256"})
    return d


def read(d,**changes):
    args=dict(expected_sha=d["sha256"],expected_run=deepcopy(d["run"]),as_of_ms=d["as_of_ms"])
    args.update(changes)
    return signals_from_prospective(d,**args)


def test_all_states_counted_only_entry_creates_sim_signal_no_horizon_leak():
    d=document();out=read(d)
    assert len(out["signals"])==1 and sum(out["census"].values())==5
    assert set(out["census"])=={"ENTRY_SIGNAL","EXIT_SIGNAL","NO_SIGNAL","REJECTED","UNKNOWN"}
    assert out["horizon_values_used"] is False and out["trading_authority"]=="NONE"
    d["rows"][0]["horizons"]=[{"value":"DIFFERENT_FUTURE_OUTCOME"}]
    reseal(d)
    assert read(d)["signals"]==out["signals"]


def test_expected_run_and_independently_retained_digest_are_mandatory():
    d=document()
    with pytest.raises(ValueError):read(d,expected_sha="f"*64)
    bad=deepcopy(d["run"]);bad["config_sha256"]="e"*64
    with pytest.raises(ValueError):read(d,expected_run=bad)
    d["rows"][0]["decision"]["state"]="NO_SIGNAL"
    with pytest.raises(ValueError):read(d)


@pytest.mark.parametrize("change",["source","live","future","row_sha","duplicate","opportunity","authority"])
def test_negative_source_and_identity_guards(change):
    d=document()
    if change=="source":d["rows"][0]["source_valid"]=False
    elif change=="live":d["run"]["evidence_mode"]="PUBLIC_WS_OBSERVATION"
    elif change=="future":d["rows"][0]["decision"]["cutoff_ms"]=999999999
    elif change=="row_sha":d["rows"][0]["decision"]["run"]={**d["run"],"strategy_version":"v2"}
    elif change=="duplicate":d["rows"].append(deepcopy(d["rows"][0]))
    elif change=="opportunity":d["rows"][0]["decision"]["opportunity_id"]="f"*64
    elif change=="authority":d["trading_authority"]="PAPER"
    reseal(d)
    with pytest.raises(ValueError):read(d)


def test_paper_registration_refuses_real_scope_before_opening_factory(tmp_path):
    from hashlib import sha256
    import json

    from tools.atlas_paper_registration import register

    path = tmp_path / "approval.json"
    raw = json.dumps(dict(
        schema="aql.local-paper-approval.v1", scope="PROSPECTIVE", decision="APPROVED",
        owner_reference="test", expires_ms=1000, output_root=str(tmp_path / "missing"),
        factory_evidence=str(tmp_path / "missing-factory.json"), factory_evidence_sha256="a" * 64,
        strategy_sha256="b" * 64, factory_package_sha256="c" * 64, policy={},
        trading_authority="NONE",
    )).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="REAL_PIT_OOS_BLOCKED"):
        register(path, sha256(raw).hexdigest(), now_ms=1)
    assert list(tmp_path.iterdir()) == [path]


def test_qualified_paper_refuses_synthetic_approval_before_trust_or_output(tmp_path):
    from hashlib import sha256
    from tools.atlas_paper_registration import register_qualified

    approval = tmp_path / "generated-approval.json"
    raw = b'{"schema":"aql.local-paper-approval.v1","scope":"SYNTHETIC_TESTED"}'
    approval.write_bytes(raw)
    with pytest.raises(ValueError, match="REAL_PIT_OOS_BLOCKED"):
        register_qualified(approval, sha256(raw).hexdigest(), trust_pin="0" * 64, now_ms=1)
    assert list(tmp_path.iterdir()) == [approval]


@pytest.mark.parametrize(("case", "reason"), [
    ("trust_hash_only", "QUALIFIED_OWNER_TRUST_APPROVAL_REQUIRED"),
    ("separate_unapproved_trust", "QUALIFIED_TRUST_NOT_OWNER_APPROVED"),
    ("substituted_approval", "FORWARD_FILE_PIN"),
    ("colocated_trust", "QUALIFIED_TRUST_COLOCATED"),
])
def test_qualified_paper_rejects_self_pinned_trust(tmp_path, case, reason):
    from hashlib import sha256
    import json

    from tools.atlas_paper_registration import register_qualified

    submission = tmp_path / "submission"
    custody = tmp_path / "custody"
    owner = tmp_path / "owner"
    for directory in (submission, custody, owner):
        directory.mkdir()

    def write(path, value):
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    trust = (submission if case == "colocated_trust" else custody) / "trust.json"
    trust_pin = write(trust, {"owner": "self-issued"})
    approval = owner / "approved-trust.json"
    approval_body = {"schema": "aql.paper.owner-trust-approval.v1", "trust_sha256": "a" * 64}
    if case == "colocated_trust":
        approval_body["trust_sha256"] = trust_pin
    approval_pin = write(approval, approval_body)
    if case == "substituted_approval":
        write(approval, {**approval_body, "trust_sha256": trust_pin})

    authorization = submission / "paper.json"
    authorization_pin = write(authorization, {
        "schema": "aql.pit-qualified-paper-request.v1", "trust": str(trust),
        "bundle": None, "bundle_sha256": None, "plan": None, "plan_sha256": None,
        "factory_result": None, "factory_result_sha256": None, "audit": None, "owner": None,
        "output_root": str(tmp_path / "output"), "protected_roots": [], "policy": {},
    })
    approval_args = {} if case == "trust_hash_only" else {
        "trust_approval_path": approval, "trust_approval_pin": approval_pin,
    }
    with pytest.raises(ValueError, match=reason):
        register_qualified(authorization, authorization_pin, trust_pin=trust_pin, **approval_args)
    assert not (tmp_path / "output").exists()
