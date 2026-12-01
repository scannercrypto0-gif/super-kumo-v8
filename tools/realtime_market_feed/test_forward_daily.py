"""Generated detached inputs only. No provider traffic or original storage."""
from hashlib import sha256

import pytest

from aql.research_timeframes import project_finalized_1m
from tests.test_warehouse import fixture
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed.close_dispatch import reconcile_close
from tools.realtime_market_feed.forward_daily import reconcile_forward_daily

START = 1796083200000
DAY = 86400000
HOLDOUT = 1795392000000
KEY = "data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2026-12-01.zip"


def _write(path, document):
    raw = fr._canonical(document)
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def detached_inputs(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    return inputs, output


@pytest.mark.parametrize("changed, result", [(None, "MATCH_IDEMPOTENT"), (14, "CONFLICT")])
def test_reconcile_forward_day_without_touching_history(detached_inputs, changed, result):
    _check_reconciliation(detached_inputs, changed, result)


def test_midday_partition_refuses_full_day_reconciliation(detached_inputs):
    _check_reconciliation(detached_inputs, None, None, start=START + 570 * 60000)


def _check_reconciliation(detached_inputs, changed, result, *, start=START):
    tmp_path, output = detached_inputs
    partition = {"dataset_id": "ATLAS-FORWARD-DAILY-FIXTURE", "earliest_open_ms": start}
    rows = [dict(symbol="BTCUSDT", interval="1m", open_ms=start + i * 60000,
                 final=True, o="1", h="2", l="1", c="1", v="3",
                 source_sha256=f"{i:064x}", available_at_ms=start + (i + 1) * 60000)
            for i in range(15)]
    row = project_finalized_1m(rows, "15m", source_class="FORWARD_UNQUALIFIED")
    dispatch = tmp_path / "dispatch.json"
    body = dict(schema="aql.forward.close-dispatch.v1",
                context_basis="15_COMMIT_WITNESSED_FORWARD_WAREHOUSE_BARS",
                warehouse_context_query_sha256=None, warehouse_context_registry_sha256=None,
                secretary_status="WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW",
                orders=0, trading_authority="NONE", latest_projected_bar=row,
                slot={"symbol": "BTCUSDT", "close_exclusive_ms": start + 900000},
                holdout_start_ms=HOLDOUT, forward_partition_sha256=fr._sha(partition))
    dispatch_pin = _write(dispatch, body)
    archive = tmp_path / "day.zip"
    checksum = tmp_path / "day.zip.CHECKSUM"
    raw, check = fixture(start=START, key=KEY, changed=changed, unit=1000)
    archive.write_bytes(raw)
    checksum.write_bytes(check)
    grant = tmp_path / "authority.json"
    authority = dict(schema="aql.forward.detached-daily-authority.v1", dispatch_sha256=dispatch_pin,
                     partition=partition, holdout_start_ms=HOLDOUT, archive_sha256=sha256(raw).hexdigest(),
                     checksum_sha256=sha256(check).hexdigest(), observed_ms=START + DAY,
                     rights_reference="GENERATED", custody_reference="GENERATED", trading_authority="NONE")

    def run(overrides=None):
        pin = _write(grant, {**authority, **(overrides or {})})
        return reconcile_forward_daily(dispatch, dispatch_pin, grant, pin, archive, checksum, output_root=output)

    with pytest.raises(ValueError, match="FORWARD_DAILY_PARTITION_SCOPE"):
        run({"holdout_start_ms": HOLDOUT + 1})
    assert not list(output.iterdir())
    float_pin = _write(dispatch, {**body, "holdout_start_ms": float(HOLDOUT)})
    float_authority = _write(grant, {**authority, "dispatch_sha256": float_pin})
    with pytest.raises(ValueError, match="FORWARD_DAILY_PARTITION_SCOPE"):
        reconcile_forward_daily(dispatch, float_pin, grant, float_authority,
                                archive, checksum, output_root=output)
    assert _write(dispatch, body) == dispatch_pin
    if start != START:
        with pytest.raises(ValueError, match="FORWARD_DAILY_PERIOD_SCOPE"):
            run()
        assert not list(output.iterdir())
        return

    pin = _write(grant, authority)
    with pytest.raises(ValueError, match="FORWARD_DAILY_OUTPUT_SCOPE"):
        reconcile_forward_daily(dispatch, dispatch_pin, grant, pin, archive, checksum,
                                output_root=tmp_path)
    checksum.unlink()
    with pytest.raises(ValueError, match="FORWARD_DAILY_PUBLICATION_PENDING"):
        run()
    checksum.write_bytes(check)

    with pytest.raises(ValueError, match="FORWARD_DAILY_HOLDOUT"):
        reconcile_close(dispatch, dispatch_pin, archive, authority["archive_sha256"],
                        tmp_path / "daily-reconciliation.json", holdout_start_ms=HOLDOUT)
    with pytest.raises(ValueError, match="FORWARD_DAILY_PARTITION_SCOPE"):
        run({"partition": {**partition, "earliest_open_ms": START - DAY}})
    with pytest.raises(ValueError, match="FORWARD_DAILY_PERIOD_SCOPE"):
        run({"observed_ms": START + DAY - 1})
    with pytest.raises(ValueError, match="FORWARD_DAILY_INPUT_PIN"):
        run({"checksum_sha256": "0" * 64})
    with pytest.raises(ValueError, match="FORWARD_FILE_PIN"):
        reconcile_forward_daily(dispatch, dispatch_pin, grant, "0" * 64, archive, checksum, output_root=output)
    bad_sidecar = check.replace(sha256(raw).hexdigest().encode(), b"0" * 64)
    checksum.write_bytes(bad_sidecar)
    with pytest.raises(ValueError, match="PUBLISHER_CHECKSUM_MISMATCH"):
        run({"checksum_sha256": sha256(bad_sidecar).hexdigest()})
    checksum.write_bytes(check)
    assert not (tmp_path / "forward-daily-reconciliation.json").exists()
    original = dispatch.read_bytes()
    first = run()
    assert first["match"]["status"] == result
    assert first["orders"] == 0 and first["trading_authority"] == "NONE"
    assert first == run()
    assert (output / "forward-daily-reconciliation.json").is_file()
    assert not (tmp_path / "forward-daily-reconciliation.json").exists()
    assert dispatch.read_bytes() == original
    assert archive.read_bytes() == raw and checksum.read_bytes() == check


def capture_synthetic_atlas_inputs(tmp_path, monkeypatch):
    """Drive the offline integration flow using real stage inputs and receipts."""
    from pathlib import Path

    from research_wp_r0.attempt_ledger import AttemptLedger
    from tools.realtime_market_feed.test_forward_research import STRATEGY_SHA256, run_generated_close

    state = run_generated_close(tmp_path, monkeypatch, continuous=True)
    start = state["start_ms"]
    close = state["close"]
    dispatch = Path(close["dispatch_file"])
    archive_root = tmp_path / "publisher"
    archive_root.mkdir()
    archive = archive_root / "BTCUSDT-1m-2026-11-23.zip"
    sidecar = archive.with_suffix(".zip.CHECKSUM")
    key = KEY.replace("2026-12-01", "2026-11-23")
    raw, checksum = fixture(start=start, key=key, unit=1000)
    archive.write_bytes(raw)
    sidecar.write_bytes(checksum)
    grant = archive_root / "daily-authority.json"
    authority = dict(
        schema="aql.forward.detached-daily-authority.v1", dispatch_sha256=close["dispatch_sha256"],
        partition=state["partition"], holdout_start_ms=state["holdout_start_ms"],
        archive_sha256=sha256(raw).hexdigest(), checksum_sha256=sha256(checksum).hexdigest(),
        observed_ms=start + DAY, rights_reference="GENERATED", custody_reference="GENERATED",
        trading_authority="NONE",
    )
    daily_output = tmp_path / "daily-match"
    daily_output.mkdir()
    ledger = AttemptLedger(tmp_path / "flow-attempts.sqlite")
    ledger.record_attempt(dict(
        state="INVALID", family_id="synthetic-flow", candidate_id="websocket-gap",
        input_digest=fr._sha(state["open_gap"]), strategy_digest=STRATEGY_SHA256,
        error_type="WEBSOCKET_OPEN_GAP",
    ))
    grant_pin = _write(grant, authority)
    args = (dispatch, close["dispatch_sha256"], grant)
    try:
        reconcile_forward_daily(*args, "0" * 64, archive, sidecar, output_root=daily_output)
    except ValueError as error:
        assert str(error) == "FORWARD_FILE_PIN"
        ledger.record_attempt(dict(
            state="INVALID", family_id="synthetic-flow", candidate_id="daily-pin",
            input_digest="0" * 64, strategy_digest=STRATEGY_SHA256, error_type=str(error),
        ))
    else:
        raise AssertionError("A Daily authority with a wrong pin was accepted")
    report = reconcile_forward_daily(*args, grant_pin, archive, sidecar, output_root=daily_output)
    assert report["forward_dispatch_sha256"] == close["dispatch_sha256"]
    assert report["daily_archive_sha256"] == authority["archive_sha256"]
    assert report["match"]["status"] == "MATCH_IDEMPOTENT"
    assert report["orders"] == 0 and report["trading_authority"] == "NONE"
    events, checkpoint = ledger.snapshot()
    assert [item["candidate_id"] for item in events] == ["websocket-gap", "daily-pin"]
    assert all(item["state"] == "INVALID" for item in events)
    assert events[0]["input_digest"] == fr._sha(state["open_gap"])
    return dict(state, daily=report, daily_path=daily_output / "forward-daily-reconciliation.json",
                archive=archive, daily_authority=authority, ledger=ledger, checkpoint=checkpoint)


def run_synthetic_atlas_flow(tmp_path, monkeypatch):
    """Rehearse the full chain without provider traffic or real qualification."""
    state = read_synthetic_core_flow(tmp_path, capture_synthetic_atlas_inputs(tmp_path, monkeypatch))
    state = run_synthetic_factory_flow(tmp_path, state)
    state = run_synthetic_shadow_flow(tmp_path, state, monkeypatch)
    return register_synthetic_paper_flow(tmp_path, state)


def test_synthetic_atlas_flow(tmp_path, monkeypatch):
    result = run_synthetic_atlas_flow(tmp_path, monkeypatch)
    assert result["paper"]["strategy_sha256"] == result["shadow"]["strategy_sha256"]
    assert result["paper"]["factory_evidence_sha256"] == result["shadow"]["factory_evidence_sha256"]
    assert result["paper"]["scientific_status"] == "REAL_PIT_OOS_BLOCKED"
    assert result["paper"]["orders"] == 0 and result["close"]["orders"] == 0


def read_synthetic_core_flow(tmp_path, state):
    """Route all three detached parents through the common Core contract."""
    from argparse import Namespace
    from pathlib import Path
    from time import time_ns

    from aql.research_forward_scanner_boundary import inspect_forward_15m
    from tools.atlas_017_core_source_export import export_and_prepare
    from tools.atlas_core_intake import read_core_input
    from tools.realtime_market_feed.test_forward_research import run_generated_daily_tick

    start = state["start_ms"]
    realtime_end = state["end_ms"]
    close = state["close"]
    dispatch = Path(close["dispatch_file"])
    retained = run_generated_daily_tick(tmp_path, state, state["archive"], observed_ms=start + DAY)
    assert retained["status"] == "FORWARD_DAILY_RETAINED_VERIFIED"
    assert state["daily"]["match"]["status"] == "MATCH_IDEMPOTENT"
    assert retained["archive_sha256"] == state["daily"]["daily_archive_sha256"]
    assert retained["member_sha256"] == state["daily"]["daily_member_sha256"]

    end = start - 40 * 900000
    begin = end - 32 * 900000
    now = time_ns() // 1000000
    wh = state["context_warehouse"]
    registry = wh.report()["registry"]["snapshot_sha256"]
    args = Namespace(
        source_root=wh.root, registry_sha256=registry, authorized_original_read=True,
        source_authorization_reference="GENERATED", custody_reference="GENERATED",
        rights_reference="GENERATED", allowed_start_ms=begin, allowed_end_ms=end,
        holdout_start_ms=state["holdout_start_ms"], valid_until_ms=now + 60000,
        escrow_root=tmp_path / "core-escrow", output_root=tmp_path / "core-intake",
    )
    intake = export_and_prepare(args, fixture_source=True)
    request_root = tmp_path / "core-requests"
    request_root.mkdir()
    common = dict(schema="aql.core.detached-read-request.v1", trading_authority="NONE",
                  max_age_ms=now - begin, valid_until_ms=args.valid_until_ms,
                  holdout_start_ms=state["holdout_start_ms"])

    def route(lane, consumer, source, parent, window, as_of, partition):
        path = request_root / (f"{lane.lower()}-{consumer.lower()}-{window[0]}.json")
        policy = dict(common, lane=lane, consumer=consumer, source=str(source), parent=str(parent),
                      source_sha256=sha256(source.read_bytes()).hexdigest(),
                      parent_sha256=sha256(parent.read_bytes()).hexdigest(),
                      start_ms=window[0], end_ms=window[1], as_of_ms=as_of,
                      forward_partition=partition)
        pin = _write(path, policy)
        result = read_core_input(path, pin, now_ms=now)
        assert result["status"] == "READY"
        assert result["request_sha256"] == pin and result["orders"] == 0
        return (path, pin, result)

    slot = (realtime_end - 900000, realtime_end)
    realtime = route("REALTIME", "SCANNER", dispatch, dispatch, slot, now, state["partition"])[2]
    daily = route("DAILY", "LAB", state["daily_path"], dispatch, slot, now, state["partition"])[2]
    factory = route("WAREHOUSE", "FACTORY", args.escrow_root / "native-query.json",
                    args.escrow_root / "custody.json", (begin, end), now, None)
    assert realtime["source_sha256"] == close["dispatch_sha256"]
    assert daily["payload"]["match"]["realtime_row"] == realtime["payload"]
    reporting = route("DAILY", "REPORTING", state["daily_path"], dispatch, slot, now, state["partition"])[2]
    assert reporting["payload"] == daily["payload"]
    scratch = Path(state["policy"]["job"]["research_database"])
    projected = scratch.with_name(f"{scratch.stem}-{realtime_end}{scratch.suffix}")
    boundary = inspect_forward_15m(projected, slot[0])
    assert boundary["scanner_e_historical_route"] == "WAIT_CORE_HISTORICAL_CONTRACT_NOT_SATISFIED"
    assert boundary["core_253_local_query_receipt"] is None and boundary["scanner_attempts"] == 0
    assert boundary["bar_sha256"] == realtime["payload"]["sha256"]
    assert daily["evidence_grade"] == "RETROSPECTIVE_NON_PIT"
    assert realtime["evidence_grade"] == "FORWARD_UNQUALIFIED"
    assert factory[2]["source_sha256"] == intake["export_sha256"]
    assert factory[2]["payload"]["manifest_integrity_sha256"] == registry
    return dict(state, realtime_core=realtime, daily_core=daily, factory_core=factory,
                intake_path=args.output_root / "private-owner-intake.json",
                intake_sha256=intake["private_intake_sha256"], intake_args=args,
                route_core=route)


def run_synthetic_factory_flow(tmp_path, state):
    """Dispatch the native Factory using the exact Warehouse receipt Core read."""
    from tools import atlas_018_research_tick as runner

    config = tmp_path / "factory-config"
    config.mkdir()
    manifest = config / "jobs.json"
    args = state["intake_args"]
    core_path, core_pin, core = state["factory_core"]
    job = dict(
        export=str(args.escrow_root / "native-query.json"), export_sha256=core["source_sha256"],
        registry_sha256=core["payload"]["manifest_integrity_sha256"],
        custody_reference=args.custody_reference, rights_reference=args.rights_reference,
        allowed_start_ms=core["start_ms"], allowed_end_ms=core["end_ms"],
        holdout_start_ms=args.holdout_start_ms, valid_until_ms=args.valid_until_ms,
    )
    manifest_pin = _write(manifest, {"schema": "atlas.018.detached-jobs.v1", "jobs": [job]})
    identity = sha256(runner.encode(job)).hexdigest()
    plan = config / "core-plan.json"
    plan_pin = _write(plan, {
        "schema": "atlas.018.core-requests.v1", "manifest_sha256": manifest_pin,
        "requests": {identity: {"path": str(core_path), "sha256": core_pin}},
    })
    output = tmp_path / "factory-backtests"
    factory = runner.tick_from_core(manifest, manifest_pin, output, plan, plan_pin)
    assert factory["status"] == "RESEARCH_JOB_COMPLETED"
    assert factory["job_id"] == identity and factory["export_sha256"] == core["source_sha256"]
    assert factory["orders"] == 0 and factory["secretary_status"] == "WAIT_RESEARCH_REVIEW"
    assert runner.tick_from_core(manifest, manifest_pin, output, plan, plan_pin)["status"] == (
        "WAIT_NO_NEW_ELIGIBLE_JOB")
    assert runner.report(manifest, manifest_pin, output)["completed"] == 1
    return dict(state, factory=factory, factory_output=output / identity)


def register_synthetic_paper_flow(tmp_path, state):
    """Register the exact Factory result under a generated, local-only approval."""
    from time import time_ns

    from tools.atlas_paper_registration import register, register_qualified

    approvals = tmp_path / "paper-approvals"
    approvals.mkdir()
    output = tmp_path / "paper-registrations"
    output.mkdir()
    now = time_ns() // 1000000
    factory_path = state.get("shadow_evidence", state["factory_output"] / "private-research-evidence.json")
    payload = fr.json.loads(factory_path.read_bytes())
    evidence_pin = sha256(factory_path.read_bytes()).hexdigest()
    assert evidence_pin == state["factory"]["evidence_sha256"]
    approval = approvals / "approval.json"
    body = dict(
        schema="aql.local-paper-approval.v1", scope="SYNTHETIC_TESTED",
        decision="APPROVED_SYNTHETIC_REHEARSAL", owner_reference="GENERATED_FIXTURE",
        expires_ms=now + 60000, output_root=str(output), factory_evidence=str(factory_path),
        factory_evidence_sha256=evidence_pin, strategy_sha256=payload["strategy_sha256"],
        factory_package_sha256=state["factory"]["factory_package_sha256"], policy={},
        trading_authority="NONE",
    )
    pin = _write(approval, body)
    with pytest.raises(ValueError, match="REAL_PIT_OOS_BLOCKED"):
        register_qualified(approval, pin, trust_pin="0" * 64, now_ms=now)
    assert not list(output.iterdir())
    registered = register(approval, pin, now_ms=now)
    assert registered == register(approval, pin, now_ms=now)
    assert registered["factory_evidence_sha256"] == evidence_pin
    assert registered["scientific_status"] == "REAL_PIT_OOS_BLOCKED"
    assert registered["orders"] == 0 and registered["trading_authority"] == "NONE"
    assert registered["status"] == "REGISTERED_SYNTHETIC_PAPER"
    assert (output / f"{pin}.json").is_file()
    with pytest.raises(ValueError, match="REGISTRATION_APPROVAL"):
        register(approval, pin, now_ms=body["expires_ms"])
    invalid_pin = _write(approval, {**body, "strategy_sha256": "f" * 64})
    with pytest.raises(ValueError, match="REGISTRATION_FACTORY_EVIDENCE"):
        register(approval, invalid_pin, now_ms=now)
    assert len(list(output.iterdir())) == 1
    return dict(state, paper=registered)


def run_synthetic_shadow_flow(tmp_path, state, monkeypatch):
    """Lab proposes a variant, Factory evaluates a fresh cohort, Paper takes that result."""
    from argparse import Namespace
    from datetime import datetime, timezone
    from time import time_ns

    from research_wp_r0.attempt_ledger import AttemptLedger
    from tools import atlas_shadow_cycle as shadow
    from tools.atlas_017_core_source_export import export_and_prepare

    settings = state["intake_args"]
    base_core_path, base_core_pin, base_core = state["factory_core"]
    base = state["factory_output"] / "private-research-evidence.json"
    base_pin = state["factory"]["evidence_sha256"]
    config = tmp_path / "shadow-config"
    config.mkdir()
    output = tmp_path / "shadow-backtests"
    output.mkdir()
    proposal = shadow.propose(base, base_pin, base_end_ms=base_core["end_ms"], slow_period=9)
    assert proposal["parent_factory_package_sha256"] == state["factory"]["factory_package_sha256"]
    assert proposal["strategy_sha256"] != proposal["parent_strategy_sha256"]
    proposal_path = config / "proposal.json"
    proposal_pin = _write(proposal_path, proposal)

    begin = settings.allowed_end_ms + 8 * 900000
    end = begin + 32 * 900000
    fresh = Namespace(**{
        **vars(settings), "allowed_start_ms": begin, "allowed_end_ms": end,
        "escrow_root": tmp_path / "shadow-escrow", "output_root": tmp_path / "shadow-intake",
    })
    export = export_and_prepare(fresh, fixture_source=True)
    new_path, new_pin, new_core = state["route_core"](
        "WAREHOUSE", "FACTORY", fresh.escrow_root / "native-query.json", fresh.escrow_root / "custody.json",
        (begin, end), int(datetime.now(timezone.utc).timestamp() * 1000) - 10000, None)
    assert new_core["source_sha256"] == export["export_sha256"]

    approval = config / "approval.json"
    auth = dict(
        schema="aql.lab.shadow-approval.v1", scope="SYNTHETIC_TESTED", trading_authority="NONE",
        decision="APPROVED_DETACHED_SHADOW_EVALUATION", owner_reference="GENERATED",
        expires_ms=settings.valid_until_ms, proposal=str(proposal_path), proposal_sha256=proposal_pin,
        base=str(base), base_sha256=base_pin, base_request=str(base_core_path),
        base_request_sha256=base_core_pin, rights_reference=settings.rights_reference,
        custody_reference=settings.custody_reference, core_request=str(new_path),
        core_request_sha256=new_pin, output_root=str(output),
    )
    now = time_ns() // 1000000
    bad = _write(approval, {**auth, "core_request": str(base_core_path), "core_request_sha256": base_core_pin})
    with pytest.raises(ValueError, match="SHADOW_FRESH_DISJOINT_COHORT"):
        shadow.evaluate(approval, bad, now_ms=now)

    def simulated_factory_failure(*args, **kwargs):
        raise OSError("GENERATED_FACTORY_WRITE_FAILURE")

    failed_pin = _write(approval, {**auth, "owner_reference": "GENERATED_FAILURE_SCENARIO"})
    with monkeypatch.context() as patch:
        patch.setattr(shadow.factory, "execute", simulated_factory_failure)
        with pytest.raises(OSError, match="GENERATED_FACTORY_WRITE_FAILURE"):
            shadow.evaluate(approval, failed_pin, now_ms=now)
    with pytest.raises(ValueError, match="SHADOW_FAILED_ATTEMPT_REQUIRES_NEW_APPROVAL"):
        shadow.evaluate(approval, failed_pin, now_ms=now)
    ledger = AttemptLedger(output / "shadow-attempts.sqlite")
    assert [event["state"] for event in ledger.snapshot()[0]] == ["PENDING", "FAILED"]
    assert ledger.snapshot()[0][-1]["input_digest"] == failed_pin

    pin = _write(approval, auth)
    result, evidence = shadow.evaluate(approval, pin, now_ms=now)
    assert (result, evidence) == shadow.evaluate(approval, pin, now_ms=now)
    assert result["factory_package_sha256"] != state["factory"]["factory_package_sha256"]
    assert result["proposal_sha256"] == proposal_pin and result["core_receipt_sha256"] == new_core["receipt_sha256"]
    assert sha256(evidence.read_bytes()).hexdigest() == result["factory_evidence_sha256"]
    assert result["status"] == "SHADOW_BACKTEST_COMPLETED"
    assert [event["state"] for event in ledger.snapshot()[0]] == ["PENDING", "FAILED", "PENDING"]
    assert result["orders"] == 0 and result["trading_authority"] == "NONE"
    return dict(state, shadow=result, shadow_evidence=evidence, factory={**state["factory"], **result,
                "evidence_sha256": result["factory_evidence_sha256"]})


def test_retained_next_day_policy_preserves_scope_and_requires_pin(tmp_path):
    import json

    from tools.realtime_market_feed.continuous_daily import generate_next_policy, tick

    from tools.realtime_market_feed.day_approval_package import prepare_package

    dirs = {name: tmp_path / name for name in ("current", "archives", "next", "report", "protected", "review")}
    for root in dirs.values():
        root.mkdir()
    partition = {"dataset_id": "ATLAS-FORWARD-DAILY-RENEWAL", "earliest_open_ms": START}
    previous = dirs["current"] / "policy.json"
    policy = dict(
        schema="aql.continuous-retained-daily.v1", source_day_ms=START,
        holdout_start_ms=HOLDOUT, forward_partition=partition, valid_until_ms=START+DAY,
        archive=str(dirs["archives"] / "BTCUSDT-1m-2026-12-01.zip"),
        zip_sha256="0" * 64, checksum_sha256="0" * 64, warehouse_root=None,
        report_root=str(dirs["report"]), protected_roots=[str(dirs["protected"])],
        rights_reference="GENERATED", custody_reference="GENERATED", trading_authority="NONE",
    )
    previous_pin = _write(previous, policy)
    archive = dirs["archives"] / "BTCUSDT-1m-2026-12-02.zip"
    sidecar = archive.with_suffix(".zip.CHECKSUM")
    raw, checksum = fixture(start=START+DAY, key=KEY.replace("12-01", "12-02"), unit=1000)
    archive.write_bytes(raw)
    sidecar.write_bytes(checksum)
    output = dirs["next"] / "candidate.json"
    now = START + 2 * DAY
    kwargs = dict(now_ms=now, expires_ms=now+60000)
    wrong_pin = _write(previous, {**policy, "holdout_start_ms": HOLDOUT + 1})
    with pytest.raises(ValueError, match="CONTINUOUS_DAILY_HOLDOUT_SCOPE"):
        generate_next_policy(previous, wrong_pin, archive, output, **kwargs)
    assert not output.exists()
    assert _write(previous, policy) == previous_pin
    with pytest.raises(ValueError, match="CONTINUOUS_DAILY_NEXT_DAY_CLOCK"):
        generate_next_policy(previous, previous_pin, archive, output, **{**kwargs, "now_ms": now-1})
    sidecar.write_bytes(checksum.replace(sha256(raw).hexdigest().encode(), b"0" * 64))
    with pytest.raises(ValueError, match="PUBLISHER_CHECKSUM_MISMATCH"):
        generate_next_policy(previous, previous_pin, archive, output, **kwargs)
    assert not output.exists()
    sidecar.write_bytes(checksum)
    result = generate_next_policy(previous, previous_pin, archive, output, **kwargs)
    assert result == generate_next_policy(previous, previous_pin, archive, output, **kwargs)
    assert result["status"] == "DAILY_POLICY_CANDIDATE_REQUIRES_OWNER_PIN"
    assert not list(dirs["report"].iterdir())
    candidate = json.loads(output.read_bytes())
    assert {k: v for k, v in policy.items() if k not in {
        "archive", "source_day_ms", "valid_until_ms", "zip_sha256", "checksum_sha256",
    }} == {k: v for k, v in candidate.items() if k not in {
        "archive", "source_day_ms", "valid_until_ms", "zip_sha256", "checksum_sha256",
    }}
    receipt = dirs["next"] / "generator.json"
    receipt_pin = _write(receipt, result)
    package_path = dirs["review"] / "review.json"
    before = output.read_bytes()
    with pytest.raises(ValueError, match="DAY_PACKAGE_OUTPUT_SCOPE"):
        prepare_package(output, receipt, receipt_pin, dirs["protected"] / "review.json")
    with pytest.raises(ValueError, match="FORWARD_FILE_PIN"):
        prepare_package(output, receipt, "0" * 64, package_path)
    output.write_bytes(before + b" ")
    with pytest.raises(ValueError, match="FORWARD_FILE_PIN"):
        prepare_package(output, receipt, receipt_pin, package_path)
    assert not package_path.exists()
    output.write_bytes(before)
    other_pin = _write(output, {**candidate, "holdout_start_ms": HOLDOUT + 1})
    other_receipt = _write(receipt, {**result, "candidate_sha256": other_pin})
    with pytest.raises(ValueError, match="DAY_PACKAGE_HOLDOUT_SCOPE"):
        prepare_package(output, receipt, other_receipt, package_path)
    assert not package_path.exists()
    output.write_bytes(before)
    assert _write(receipt, result) == receipt_pin
    package = prepare_package(output, receipt, receipt_pin, package_path)
    assert prepare_package(output, receipt, receipt_pin, package_path) == package
    assert json.loads(package_path.read_bytes()) == package
    assert package["status"] == "REVIEW_ONLY_OWNER_DECISION_REQUIRED"
    assert package["execution_authority"] == package["trading_authority"] == "NONE"
    assert package["orders"] == 0 and package["candidate_sha256"] == result["candidate_sha256"]
    assert package["forward_partition"] == partition and package["source_date_utc"] == "2026-12-02"
    assert output.read_bytes() == before
    assert not list(dirs["report"].iterdir())
    with pytest.raises(ValueError, match="CONTINUOUS_DAILY_POLICY"):
        tick(package_path, sha256(package_path.read_bytes()).hexdigest(), now_ms=now)
    with pytest.raises(ValueError, match="FORWARD_FILE_PIN"):
        tick(output, previous_pin, now_ms=now)
    assert tick(output, result["candidate_sha256"], now_ms=now)["status"] == "FORWARD_DAILY_RETAINED_VERIFIED"
