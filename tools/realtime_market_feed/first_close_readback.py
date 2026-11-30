"""Read back the isolated Factory and Secretary receipts for one first close."""
import argparse
from contextlib import closing
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

from tools.realtime_market_feed.close_dispatch import _pinned
from tools.realtime_market_feed.forward_research import _need, _sha, STEP_MS
from tools.realtime_market_feed.native_consumers import _safe_generated_database
from tools.realtime_market_feed.native_consumers import _safe_generated_path


def verify_first_close(summary, policy_path, policy_pin):
    policy = _pinned(policy_path, policy_pin)
    _need(summary.get("status") == "FORWARD_CLOSE_RESEARCH_COMPLETED"
          and type(summary.get("orders")) is int and summary["orders"] == 0
          and summary.get("trading_authority") == "NONE", "FIRST_CLOSE_NOT_COMPLETED")
    analysis = policy["analysis"]
    slot = {"symbol": analysis["symbol"],
            "close_exclusive_ms": analysis["start_ms"] + analysis["bar_count"] * STEP_MS}
    output = _safe_generated_path(policy["job"]["output_root"], generated=False)
    slot_root = output / _sha(slot)
    dispatch_file = slot_root / "dispatch.json"
    _need(Path(summary["dispatch_file"]).absolute() == dispatch_file,
          "FIRST_CLOSE_UNEXPECTED_SLOT")
    dispatch = _pinned(dispatch_file, summary["dispatch_sha256"])
    _need(dispatch["slot"] == slot and dispatch.get("forward_partition_sha256")
          == _sha(policy["forward_partition"]) and dispatch.get("orders") == 0
          and dispatch.get("trading_authority") == "NONE", "FIRST_CLOSE_DISPATCH_SCOPE")

    native = slot_root / "native"
    experiment = "FORWARD-RESEARCH-" + dispatch["analysis_receipt_sha256"]
    receiver_file = Path(__file__).resolve().parents[2] / "src/aql/research_forward_secretary.py"
    spec = importlib.util.spec_from_file_location("_atlas_first_close_secretary", receiver_file)
    receiver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(receiver)
    secretary = receiver.read_forward_wait(native / "secretary", experiment, authorized_root=native)
    _need(secretary["state"] == summary["secretary_status"] == dispatch["secretary_status"]
          == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"
          and secretary["sha256"] == summary["secretary_sha256"] == dispatch["secretary_sha256"]
          and secretary["factory_package_sha256"] == dispatch["factory_package_sha256"],
          "FIRST_CLOSE_SECRETARY_BINDING")
    database = _safe_generated_database(native / "factory.sqlite", generated=False)
    _need(database.is_file(), "FIRST_CLOSE_FACTORY_NOT_FOUND")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as con:
        row = con.execute(
            "SELECT canonical_sha256,document FROM factory_h_research_results_v1 WHERE experiment_id=?",
            (experiment,)).fetchone()
    _need(row is not None, "FIRST_CLOSE_FACTORY_NOT_FOUND")
    package = json.loads(row[1])
    body = {k: v for k, v in package.items() if k != "sha256"}
    _need(row[0] == package.get("sha256") == _sha(body) == secretary["factory_package_sha256"]
          and package.get("secretary_receiver_code_sha256") == hashlib.sha256(receiver_file.read_bytes()).hexdigest()
          and package.get("experiment_id") == experiment
          and package.get("analysis_receipt_sha256") == secretary["analysis_receipt_sha256"]
          and package.get("source_snapshot_sha256") == secretary["source_snapshot_sha256"]
          and package["scientific_lab"]["sha256"] == secretary["lab_sha256"]
          and type(package.get("orders")) is int and package["orders"] == 0
          and package.get("trading_authority") == "NONE", "FIRST_CLOSE_FACTORY_BINDING")
    return {"status": "FORWARD_FIRST_CLOSE_VERIFIED", "slot": slot,
            "experiment_id": experiment, "dispatch_sha256": summary["dispatch_sha256"],
            "secretary_status": secretary["state"], "secretary_sha256": secretary["sha256"],
            "factory_package_sha256": secretary["factory_package_sha256"],
            "orders": 0, "trading_authority": "NONE"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("policy_sha256")
    args = parser.parse_args()
    try:
        result = verify_first_close(json.load(sys.stdin), args.policy, args.policy_sha256)
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, str(exc) + "\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
