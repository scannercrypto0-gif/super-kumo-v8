"""Versioned Lab proposals and explicitly approved detached Shadow backtests."""
import argparse
import json
import sys
from argparse import Namespace
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from time import time_ns

from research_wp_r0.attempt_ledger import AttemptLedger
from research_wp_r0.strategy_definition import StrategyDefinition
from tools import atlas_017_owner_one_shot as factory
from tools.atlas_core_intake import read_core_input
from tools.realtime_market_feed.close_io import exclusive, read, write_immutable
from tools.realtime_market_feed.forward_research import _canonical, _is_under, _need
from tools.realtime_market_feed.native_consumers import _safe_generated_database, _safe_generated_path


def propose(base_path, base_pin, *, base_end_ms, slow_period):
    """Derive one proposed version from the exact Factory/Lab parent."""
    base_path = _safe_generated_path(base_path)
    base = read(base_path, base_pin)
    _need(base.get("schema") == "aql.017.owner-private-research-evidence.v1"
          and base.get("strategy_sha256") == factory.STRATEGY_SHA
          and base.get("secretary_status") == "WAIT_RESEARCH_REVIEW"
          and base.get("scientific_oos") == "NOT_ATTESTED"
          and base.get("trading_authority") == "NONE" and base.get("orders") == 0
          and base.get("modeled_summary", {}).get("insufficient_sample") is True,
          "SHADOW_BASE_LAB_EVIDENCE")
    _need(type(base_end_ms) is int and base_end_ms % factory.STEP == 0
          and type(slow_period) is int and 4 <= slow_period <= 20 and slow_period != 8,
          "SHADOW_VARIANT_SCOPE")
    draft = deepcopy(factory.STRATEGY)
    draft["strategy_version"] = f"shadow-slow-{slow_period}-v1"
    draft["indicators"][1]["parameters"]["period"] = slow_period
    definition = StrategyDefinition(draft)
    return dict(
        schema="aql.lab.shadow-proposal.v1", status="PROPOSED_UNTESTED",
        parent_evidence_sha256=base_pin, parent_factory_package_sha256=base["factory_package_sha256"],
        parent_strategy_sha256=base["strategy_sha256"], parent_query_sha256=base["query_sha256"],
        parent_window_end_ms=base_end_ms, slow_period=slow_period,
        reason="LAB_INSUFFICIENT_SAMPLE_REQUIRES_NEW_COHORT", strategy_definition=draft,
        strategy_sha256=definition.digest, orders=0, trading_authority="NONE",
    )


def evaluate(approval_path, approval_pin, *, now_ms=None):
    """Send one approved proposal through the existing native Factory path."""
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    approval_path = _safe_generated_path(approval_path)
    approval = read(approval_path, approval_pin)
    _need(type(approval) is dict and set(approval) == {
        "schema", "scope", "decision", "owner_reference", "expires_ms",
        "proposal", "proposal_sha256", "base", "base_sha256", "base_request", "base_request_sha256",
        "core_request", "core_request_sha256", "output_root",
        "rights_reference", "custody_reference", "trading_authority",
    } and approval["schema"] == "aql.lab.shadow-approval.v1"
        and approval["scope"] == "SYNTHETIC_TESTED"
        and approval["decision"] == "APPROVED_DETACHED_SHADOW_EVALUATION"
        and approval["trading_authority"] == "NONE"
        and type(approval["expires_ms"]) is int and now < approval["expires_ms"]
        and all(type(approval[key]) is str and 0 < len(approval[key].strip()) <= 1024
                for key in ("owner_reference", "rights_reference", "custody_reference")),
        "SHADOW_APPROVAL_REQUIRED")
    protected = [_safe_generated_path(approval[key]) for key in ("proposal", "base", "base_request", "core_request")]
    proposal_path, base_path, base_request, core_request = protected
    proposal = read(proposal_path, approval["proposal_sha256"])
    base_core = read_core_input(base_request, approval["base_request_sha256"], now_ms=now)
    _need(base_core["status"] == "READY" and base_core["lane"] == "WAREHOUSE"
          and base_core["payload"]["query_sha256"] == proposal.get("parent_query_sha256")
          and proposal == propose(base_path, approval["base_sha256"], base_end_ms=base_core["end_ms"],
                                   slow_period=proposal["slow_period"]), "SHADOW_PROPOSAL_BINDING")
    core = read_core_input(core_request, approval["core_request_sha256"], now_ms=now)
    _need(core["status"] == "READY" and core["consumer"] == "FACTORY" and core["lane"] == "WAREHOUSE"
          and core["start_ms"] >= base_core["end_ms"]
          and core["payload"]["query_sha256"] != base_core["payload"]["query_sha256"],
          "SHADOW_FRESH_DISJOINT_COHORT")
    request = read(core_request, approval["core_request_sha256"])
    source = _safe_generated_path(request["source"])
    output = _safe_generated_path(approval["output_root"])
    _need(output.is_dir() and all(not _is_under(output, item.parent) and not _is_under(item, output)
                                 for item in (approval_path, source, *protected)), "SHADOW_OUTPUT_SCOPE")

    attempt = dict(
        family_id="synthetic-lab-shadow", candidate_id="shadow-" + approval_pin[:40],
        input_digest=approval_pin, strategy_digest=proposal["strategy_sha256"],
    )
    with exclusive(output):
        ledger = AttemptLedger(_safe_generated_database(output / "shadow-attempts.sqlite"))
        _need(not any(event["candidate_id"] == attempt["candidate_id"] and event["state"] == "FAILED"
                      for event in ledger.snapshot()[0]), "SHADOW_FAILED_ATTEMPT_REQUIRES_NEW_APPROVAL")
        return execute_attempt(
            output, ledger, attempt, approval, approval_pin, proposal, source, core, request)


def execute_attempt(output, ledger, attempt, approval, approval_pin, proposal, source, core, request):
    pending = {**attempt, "state": "PENDING"}
    ledger.record_attempt(pending)
    attempt_sha256 = ledger.event_id(pending)
    target = output / approval_pin
    try:
        result = factory.execute(Namespace(
            export=source, export_sha256=core["source_sha256"], detached_root=None,
            registry_sha256=core["payload"]["manifest_integrity_sha256"],
            custody_reference=approval["custody_reference"], rights_reference=approval["rights_reference"],
            allowed_start_ms=core["start_ms"], allowed_end_ms=core["end_ms"],
            holdout_start_ms=request["holdout_start_ms"], valid_until_ms=approval["expires_ms"],
            output=target, preflight_only=False,
        ), _fixture_shadow_definition={"definition": proposal["strategy_definition"],
                                        "digest": proposal["strategy_sha256"]})
    except (ValueError, OSError, RuntimeError) as error:
        ledger.record_attempt({**attempt, "state": "FAILED", "error_type": type(error).__name__})
        raise
    _need(result["strategy_sha256"] == proposal["strategy_sha256"] and result["orders"] == 0
          and result["secretary_status"] == "WAIT_RESEARCH_REVIEW", "SHADOW_RESULT_BINDING")
    receipt = dict(
        schema="aql.lab.shadow-evaluation.v1", status="SHADOW_BACKTEST_COMPLETED",
        proposal_sha256=approval["proposal_sha256"], approval_sha256=approval_pin,
        attempt_sha256=attempt_sha256,
        strategy_sha256=result["strategy_sha256"], core_receipt_sha256=core["receipt_sha256"],
        factory_evidence_sha256=result["private_evidence_sha256"],
        factory_package_sha256=result["factory_package_sha256"], orders=0,
        trading_authority="NONE", scientific_status="REAL_PIT_OOS_BLOCKED",
    )
    write_immutable(output / f"{approval_pin}.json", _canonical(receipt))
    return receipt, target / "private-research-evidence.json"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    paired_commands = {"paired-freeze": "freeze", "paired-evaluate": "evaluate"}
    if argv and argv[0] in paired_commands:
        from tools import btc_frozen_plan

        return btc_frozen_plan.main([paired_commands[argv[0]], *argv[1:]])
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Retrospective BTC paired commands: paired-freeze and paired-evaluate. "
               "Use either with --help for its frozen-plan options.",
    )
    stages = parser.add_subparsers(dest="stage", required=True)
    lab = stages.add_parser("propose")
    lab.add_argument("base", type=Path)
    lab.add_argument("base_sha256")
    lab.add_argument("--base-end-ms", type=int, required=True)
    lab.add_argument("--slow-period", type=int, required=True)
    lab.add_argument("--output", type=Path, required=True)
    backtest = stages.add_parser("evaluate")
    backtest.add_argument("approval", type=Path)
    backtest.add_argument("approval_sha256")
    args = parser.parse_args(argv)
    if args.stage == "propose":
        output = _safe_generated_path(args.output)
        base = _safe_generated_path(args.base)
        _need(output.parent.is_dir() and not _is_under(output, base.parent),
              "SHADOW_PROPOSAL_OUTPUT_SCOPE")
        result = propose(base, args.base_sha256, base_end_ms=args.base_end_ms, slow_period=args.slow_period)
        raw = _canonical(result)
        write_immutable(output, raw)
        result = {"status": result["status"], "proposal_sha256": sha256(raw).hexdigest(), "orders": 0}
    else:
        result, _ = evaluate(args.approval, args.approval_sha256)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
