"""Prepare a review-only Daily package from retained --generate-next output.

Supply the candidate JSON, the generator's JSON stdout saved to a file, and
the exact SHA-256 of that stdout file. The result is a review summary. Owner
approval and the independently retained execution pin remain separate.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path

from aql.warehouse.engine import DAY
from tools.atlas_holdout import required_holdout

from tools.realtime_market_feed.close_dispatch import valid_forward_partition
from tools.realtime_market_feed.close_io import read, write_immutable
from tools.realtime_market_feed.continuous_daily import POLICY_FIELDS
from tools.realtime_market_feed.forward_research import _canonical, _is_under, _need
from tools.realtime_market_feed.native_consumers import _safe_generated_path


def is_sha256(value):
    return type(value) is str and len(value) == 64 and set(value) <= set("0123456789abcdef")


def prepare_package(candidate_path, receipt_path, receipt_sha256, output):
    _need(is_sha256(receipt_sha256), "DAY_PACKAGE_RECEIPT_PIN")
    receipt = read(receipt_path, receipt_sha256)
    _need(type(receipt) is dict and set(receipt) == {
        "status", "candidate_sha256", "source_day_ms", "orders", "trading_authority",
    } and receipt["status"] == "DAILY_POLICY_CANDIDATE_REQUIRES_OWNER_PIN"
        and is_sha256(receipt["candidate_sha256"])
        and type(receipt["orders"]) is int and receipt["orders"] == 0
        and receipt["trading_authority"] == "NONE", "DAY_PACKAGE_GENERATOR_RECEIPT")
    candidate = read(candidate_path, receipt["candidate_sha256"])
    day = receipt["source_day_ms"]
    _need(type(candidate) is dict and set(candidate) == POLICY_FIELDS
          and candidate["schema"] == "aql.continuous-retained-daily.v1"
          and candidate["trading_authority"] == "NONE"
          and type(day) is int and 0 < day < 253402214400000 and day % DAY == 0
          and type(candidate["source_day_ms"]) is int and candidate["source_day_ms"] == day
          and type(candidate["valid_until_ms"]) is int and day + DAY < candidate["valid_until_ms"]
          and all(is_sha256(candidate[key]) for key in ("zip_sha256", "checksum_sha256")),
          "DAY_PACKAGE_CANDIDATE_SCOPE")

    holdout, partition = candidate["holdout_start_ms"], candidate["forward_partition"]
    _need(type(holdout) is int and holdout == required_holdout()
          and ((partition is None and day + DAY <= holdout)
               or (candidate["warehouse_root"] is None and valid_forward_partition(partition, day, holdout))),
          "DAY_PACKAGE_HOLDOUT_SCOPE")
    archive = candidate["archive"]
    protected = candidate["protected_roots"]
    roots = [candidate["report_root"], candidate["warehouse_root"]]
    _need(type(archive) is str and bool(archive.strip())
          and type(protected) is list and bool(protected)
          and type(roots[0]) is str and bool(roots[0].strip())
          and all(type(root) is str and bool(root.strip())
                  for root in (*protected, *(root for root in roots if root is not None))),
          "DAY_PACKAGE_ROOT_SCOPE")
    date = datetime.fromtimestamp(day // 1000, tz=timezone.utc).date().isoformat()
    _need(Path(archive).name == f"BTCUSDT-1m-{date}.zip", "DAY_PACKAGE_ARCHIVE_DAY")
    output = _safe_generated_path(output, generated=False).resolve()
    forbidden = [Path(candidate_path).resolve().parent, Path(receipt_path).resolve().parent,
                 Path(archive).resolve().parent, *map(Path, protected)]
    forbidden.extend(Path(root) for root in roots if root is not None)
    _need(output.parent.is_dir() and all(not _is_under(output, root) for root in forbidden),
          "DAY_PACKAGE_OUTPUT_SCOPE")

    package = {
        "schema": "aql.daily-approval-package.v1",
        "status": "REVIEW_ONLY_OWNER_DECISION_REQUIRED",
        "source_day_ms": day,
        "source_date_utc": date,
        "holdout_start_ms": holdout,
        "forward_partition": partition,
        "candidate_sha256": receipt["candidate_sha256"],
        "generator_receipt_sha256": receipt_sha256,
        "archive_name": Path(archive).name,
        "zip_sha256": candidate["zip_sha256"],
        "checksum_sha256": candidate["checksum_sha256"],
        "valid_until_ms": candidate["valid_until_ms"],
        "execution_authority": "NONE",
        "orders": 0,
        "trading_authority": "NONE",
    }
    write_immutable(output, _canonical(package))
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("generator_receipt", type=Path)
    parser.add_argument("generator_receipt_sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare_package(args.candidate, args.generator_receipt, args.generator_receipt_sha256, args.output)
    print("REVIEW_ONLY_OWNER_DECISION_REQUIRED")


if __name__ == "__main__":
    main()
