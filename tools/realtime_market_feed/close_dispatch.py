"""Dispatch externally pinned 15-minute forward research jobs and daily matches."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.atlas_holdout import required_holdout

from tools.realtime_market_feed.close_io import read, write_immutable
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed.atlas_integration import reconcile_daily_bar
from tools.realtime_market_feed.native_consumers import (
    _safe_generated_path, run_authorized_native_chain,
)


def _pinned(path, pin):
    fr._need(type(pin) is str and len(pin) == 64 and set(pin) <= fr._HEX,
             "FORWARD_JOB_EXTERNAL_PIN_REQUIRED")
    return read(path, pin)


def query_export(path, *, expected_sha256, include_native_rows=False):
    from research_wp_r0.aql_warehouse_research_export_v1 import query_export as read_export

    return read_export(path, expected_sha256=expected_sha256, max_end_ms=required_holdout(),
                       include_native_rows=include_native_rows)


def valid_forward_partition(partition, start, historical_holdout_start):
    return (type(partition) is dict and set(partition) == {"dataset_id", "earliest_open_ms"}
            and type(partition["dataset_id"]) is str
            and partition["dataset_id"].startswith("ATLAS-FORWARD-")
            and 14 < len(partition["dataset_id"]) <= 128
            and type(partition["earliest_open_ms"]) is int
            and type(historical_holdout_start) is int
            and historical_holdout_start == required_holdout() <= partition["earliest_open_ms"] <= start
            and partition["earliest_open_ms"] % fr.STEP_MS == 0)


def dispatch_close(job_path, expected_job_sha256):
    job = _pinned(job_path, expected_job_sha256)
    fields = {
        "schema", "feed_database", "research_database", "output_root",
        "authorization_file", "authorization_sha256", "analysis",
        "context_file", "context_sha256", "context_registry_sha256", "context_end_ms", "holdout_start_ms",
    }
    fr._need(type(job) is dict and (set(job) == fields or set(job) == fields | {"forward_partition"})
             and job["schema"] == "aql.forward.close-job.v1", "FORWARD_JOB_SCHEMA")
    fr._need(type(job["holdout_start_ms"]) is int and job["holdout_start_ms"] == required_holdout(),
             "FORWARD_JOB_HOLDOUT_SCOPE")
    scope = _pinned(job["authorization_file"], job["authorization_sha256"])
    args = job["analysis"]
    fr._need(type(args) is dict and set(args) == {
        "symbol", "start_ms", "bar_count", "decision_cutoff_ms", "clock_evidence",
        "config", "expected_config_sha256", "expected_ws_producer_code_sha256",
        "expected_rest_producer_code_sha256", "baseline_root", "dependency_root", "warehouse_root",
    }, "FORWARD_JOB_ANALYSIS_FIELDS")
    start, count, cutoff = args["start_ms"], args["bar_count"], args["decision_cutoff_ms"]
    fr._need(all(type(n) is int for n in (start, count, cutoff, job["holdout_start_ms"]))
             and start >= 0 and start % fr.STEP_MS == 0
             and 8 <= count <= fr.MAX_15M_BARS_PER_READ
             and start + count * fr.STEP_MS <= cutoff, "FORWARD_JOB_CLOSE_SCOPE")
    partition = job.get("forward_partition")
    context = None
    if partition is None:
        fr._need(type(job["context_end_ms"]) is int
                 and 0 < job["context_end_ms"] == start <= job["holdout_start_ms"],
                 "FORWARD_JOB_CLOSE_SCOPE")
        context = query_export(job["context_file"], expected_sha256=job["context_sha256"])
        fr._need(context["manifest_integrity_sha256"] == job["context_registry_sha256"]
                 and args["symbol"] == "BTCUSDT"
                 and context["end_exclusive_ms"] == job["context_end_ms"]
                 and context["decision_cutoff_ms"] <= cutoff,
                 "FORWARD_JOB_WAREHOUSE_CONTEXT_UNAVAILABLE")
    else:
        fr._need(valid_forward_partition(partition, start, job["holdout_start_ms"])
                 and count == 15 and args["symbol"] == "BTCUSDT"
                 and all(job[key] is None for key in (
                     "context_file", "context_sha256", "context_registry_sha256", "context_end_ms")),
                 "FORWARD_JOB_PARTITION_SCOPE")
    out = _safe_generated_path(job["output_root"], generated=False)
    fr._need(scope.get("output_root") == str(out), "FORWARD_JOB_OUTPUT_SCOPE")
    end = start + count * fr.STEP_MS
    slot = {"symbol": args["symbol"], "close_exclusive_ms": end}
    result_path = _safe_generated_path(out / fr._sha(slot) / "dispatch.json", generated=False)
    result = run_authorized_native_chain(
        job["feed_database"], job["research_database"], output_root=out,
        authorization=scope, expected_authorization_sha256=job["authorization_sha256"],
        warehouse_context=context, **args)
    receipt = result["receipt"]
    latest = result["latest_projected_bar"]
    native = result["native_consumers"]
    fr._need(receipt["window"]["projected_bar_sha256"][-1] == latest["sha256"]
             and latest["close_exclusive_ms"] == end and latest["symbol"] == args["symbol"]
             and native["orders"] == 0 and native["trading_authority"] == "NONE"
             and native["secretary"]["state"] == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW",
             "FORWARD_DISPATCH_RESULT_BINDING")
    body = {"schema": "aql.forward.close-dispatch.v1",
            "job_sha256": expected_job_sha256, "slot": slot,
            "warehouse_context_query_sha256": None if context is None else context["query_sha256"],
            "warehouse_context_registry_sha256": None if context is None else context["manifest_integrity_sha256"],
            "holdout_start_ms": job["holdout_start_ms"],
            "analysis_receipt_sha256": receipt["receipt_sha256"],
            "latest_projected_bar": latest,
            "factory_package_sha256": native["factory_package_sha256"],
            "secretary_sha256": native["secretary"]["sha256"],
            "secretary_status": native["secretary"]["state"],
            "orders": 0, "trading_authority": "NONE"}
    if partition is not None:
        body["forward_partition_sha256"] = fr._sha(partition)
        body["context_basis"] = "15_COMMIT_WITNESSED_FORWARD_WAREHOUSE_BARS"
    write_immutable(result_path, fr._canonical(body))
    return body


def reconcile_close(result_path, expected_result_sha256, daily_path, daily_sha256,
                    output_path, *, holdout_start_ms):
    saved = _pinned(result_path, expected_result_sha256)
    fr._need(saved.get("schema") == "aql.forward.close-dispatch.v1", "FORWARD_DISPATCH_SCHEMA")
    row = saved["latest_projected_bar"]
    fr._need(type(holdout_start_ms) is int
             and type(saved["holdout_start_ms"]) is int
             and holdout_start_ms == saved["holdout_start_ms"] == required_holdout()
             and row["symbol"] == saved["slot"]["symbol"]
             and row["close_exclusive_ms"] == saved["slot"]["close_exclusive_ms"]
             and row["close_exclusive_ms"] <= holdout_start_ms,
             "FORWARD_DAILY_HOLDOUT")
    # A distinct sealed artifact preserves the original decision unchanged.
    daily, projections = query_export(daily_path, expected_sha256=daily_sha256,
                                     include_native_rows=True)
    fr._need(daily["end_exclusive_ms"] <= holdout_start_ms,
             "FORWARD_DAILY_HOLDOUT")
    rows = [bar for bar in projections if bar["open_ms"] == row["open_ms"]]
    fr._need(len(rows) == 1, "FORWARD_DAILY_BAR_MISSING")
    match = reconcile_daily_bar(row, rows[0])
    report = {"schema": "aql.forward.daily-match.v1",
              "forward_dispatch_sha256": expected_result_sha256,
              "daily_export_sha256": daily_sha256,
              "daily_query_sha256": daily["query_sha256"], "match": match}
    target = _safe_generated_path(output_path, generated=False)
    fr._need(target.parent == _safe_generated_path(result_path, generated=False).parent
             and target.name == "daily-reconciliation.json",
             "FORWARD_DAILY_OUTPUT_SCOPE")
    write_immutable(target, fr._canonical(report))
    return report


def dispatch_batch(plan_path, expected_plan_sha256):
    """One scheduler tick admits at most one exact close job."""
    plan = _pinned(plan_path, expected_plan_sha256)
    fr._need(type(plan) is dict and set(plan) == {"schema", "job", "job_sha256"}
             and plan["schema"] == "aql.forward.close-tick.v1", "FORWARD_TICK_SCHEMA")
    if plan["job"] is None:
        fr._need(plan["job_sha256"] is None, "FORWARD_TICK_EMPTY_PIN")
        return {"status": "WAIT_NO_ELIGIBLE_CLOSE", "orders": 0}
    result = dispatch_close(plan["job"], plan["job_sha256"])
    return {"status": "FORWARD_CLOSE_RESEARCH_COMPLETED", "slot": result["slot"],
            "dispatch_sha256": fr._sha(result), "orders": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    close = sub.add_parser("close")
    close.add_argument("job", type=Path)
    close.add_argument("job_sha256")
    tick = sub.add_parser("tick")
    tick.add_argument("plan", type=Path)
    tick.add_argument("plan_sha256")
    daily = sub.add_parser("daily")
    daily.add_argument("result", type=Path)
    daily.add_argument("result_sha256")
    daily.add_argument("archive", type=Path)
    daily.add_argument("archive_sha256")
    daily.add_argument("output", type=Path)
    daily.add_argument("--holdout-start-ms", type=int, required=True)
    args = parser.parse_args()
    if args.mode == "close":
        result = dispatch_close(args.job, args.job_sha256)
        summary = {"slot": result["slot"], "orders": 0,
                   "dispatch_sha256": fr._sha(result)}
    elif args.mode == "tick":
        summary = dispatch_batch(args.plan, args.plan_sha256)
    else:
        result = reconcile_close(args.result, args.result_sha256, args.archive,
                                 args.archive_sha256, args.output,
                                 holdout_start_ms=args.holdout_start_ms)
        summary = {"status": result["match"]["status"], "orders": 0,
                   "reconciliation_sha256": fr._sha(result)}
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
