"""Read approved detached Core inputs with a consistent consumer receipt."""
import argparse
import json
from pathlib import Path
from time import time_ns

from tools.atlas_holdout import required_holdout

from tools.realtime_market_feed.atlas_integration import _verified_projection, _verify_reconciliation
from tools.realtime_market_feed.close_dispatch import query_export, valid_forward_partition
from tools.realtime_market_feed.close_io import read
from tools.realtime_market_feed.forward_research import STEP_MS, _need, _sha

CONSUMERS = {
    "SCANNER": {"REALTIME"},
    "FACTORY": {"WAREHOUSE"},
    "LAB": {"REALTIME", "WAREHOUSE", "DAILY"},
    "REPORTING": {"REALTIME", "WAREHOUSE", "DAILY"},
}


def read_core_input(request_path, request_pin, *, now_ms=None):
    request = read(request_path, request_pin)
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    _need(type(request) is dict and set(request) == {
        "schema", "consumer", "lane", "source", "source_sha256", "parent", "parent_sha256",
        "start_ms", "end_ms", "as_of_ms", "valid_until_ms", "max_age_ms",
        "holdout_start_ms", "forward_partition", "trading_authority",
    } and request["schema"] == "aql.core.detached-read-request.v1"
        and request["trading_authority"] == "NONE"
        and request["lane"] in CONSUMERS.get(request["consumer"], ()),
        "CORE_INPUT_REQUEST_SCOPE")
    begin = request["start_ms"]
    end = request["end_ms"]
    as_of = request["as_of_ms"]
    max_age = request["max_age_ms"]
    expiry = request["valid_until_ms"]
    holdout = request["holdout_start_ms"]
    _need(all(type(value) is int for value in (begin, end, as_of, max_age, expiry, holdout))
          and 0 <= begin < end <= as_of <= now < expiry and 0 < holdout and 0 < max_age,
          "CORE_INPUT_TIME_SCOPE")

    _need(holdout == required_holdout(), "CORE_INPUT_HOLDOUT_SCOPE")

    # A separate, previously verified native receipt binds Warehouse custody.
    parent = read(request["parent"], request["parent_sha256"])
    lane = request["lane"]
    if lane == "WAREHOUSE":
        _need(request["forward_partition"] is None and end <= holdout
              and parent.get("schema") == "aql.core.017.locked-source-export.v1"
              and parent.get("source_class") == "RETROSPECTIVE_NON_PIT"
              and parent.get("export_sha256") == request["source_sha256"]
              and parent.get("trading_authority") == "NONE"
              and type(parent.get("holdout_start_ms")) is int
              and (parent.get("start_ms"), parent.get("end_exclusive_ms"), parent.get("holdout_start_ms"))
                  == (begin, end, holdout), "CORE_INPUT_WAREHOUSE_CUSTODY")
        query = query_export(request["source"], expected_sha256=request["source_sha256"])
        _need(query["query_sha256"] == parent["query_sha256"]
              and query["manifest_integrity_sha256"] == parent["registry_sha256"]
              and query["decision_cutoff_ms"] <= as_of, "CORE_INPUT_WAREHOUSE_QUERY")
        payload = query
        grade = "RETROSPECTIVE_NON_PIT"
        available = max(row["observation_lower_bound_ms"] for row in query["bars"])
    else:
        partition = request["forward_partition"]
        _need(valid_forward_partition(partition, begin, holdout)
              and parent.get("schema") == "aql.forward.close-dispatch.v1"
              and parent.get("orders") == 0 and parent.get("trading_authority") == "NONE"
              and parent.get("secretary_status") == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"
              and type(parent.get("holdout_start_ms")) is int
              and parent["holdout_start_ms"] == holdout
              and parent.get("forward_partition_sha256") == _sha(partition)
              and parent.get("slot") == {"symbol": "BTCUSDT", "close_exclusive_ms": end}
              and end - begin == STEP_MS, "CORE_INPUT_FORWARD_CUSTODY")
        bar = parent["latest_projected_bar"]
        _need(_verified_projection(bar, source_class="FORWARD_UNQUALIFIED")
              and bar["open_ms"] == begin and bar["available_at_ms"] <= as_of,
              "CORE_INPUT_FORWARD_PROJECTION")
        available = bar["available_at_ms"]
        if lane == "REALTIME":
            _need(request["source"] == request["parent"]
                  and request["source_sha256"] == request["parent_sha256"], "CORE_INPUT_FORWARD_PIN")
            payload = bar
            grade = "FORWARD_UNQUALIFIED"
        else:
            payload = read(request["source"], request["source_sha256"])
            _need(payload.get("schema") == "aql.forward.detached-daily-match.v1"
                  and payload.get("forward_dispatch_sha256") == request["parent_sha256"]
                  and payload.get("forward_partition_sha256") == _sha(partition)
                  and payload.get("orders") == 0 and payload.get("trading_authority") == "NONE",
                  "CORE_INPUT_DAILY_BINDING")
            reconciliation = _verify_reconciliation(payload["match"])
            _need(reconciliation["realtime_row"] == bar
                  and reconciliation["daily_row"]["available_at_ms"] <= as_of,
                  "CORE_INPUT_DAILY_CLOCK")
            grade = "RETROSPECTIVE_NON_PIT"
            available = reconciliation["daily_row"]["available_at_ms"]

    fresh = now - available <= max_age
    body = dict(
        schema="aql.core.detached-input.v1", request_sha256=request_pin,
        consumer=request["consumer"], lane=lane, source_sha256=request["source_sha256"],
        parent_sha256=request["parent_sha256"], evidence_grade=grade, start_ms=begin,
        end_ms=end, as_of_ms=as_of, available_at_ms=available,
        status="READY" if fresh else "WAIT_STALE_SOURCE", payload=payload if fresh else None,
        orders=0, trading_authority="NONE",
    )
    return {**body, "receipt_sha256": _sha(body)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("request_sha256")
    args = parser.parse_args()
    print(json.dumps(read_core_input(args.request, args.request_sha256), sort_keys=True))


if __name__ == "__main__":
    main()
