"""Run a pinned retained Daily tick independently of the WebSocket worker.

Historical admissions use the existing approved Warehouse. Forward Daily
evidence stays in a separate destination and never expands that Warehouse.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from time import time_ns

from aql.warehouse.daily import MAX_ZIP, import_one_retained
from aql.warehouse.engine import DAY, HistoricalWarehouse, parse_archive
from tools.atlas_holdout import required_holdout

from tools.realtime_market_feed.close_dispatch import valid_forward_partition
from tools.realtime_market_feed.close_io import exclusive, read, write_immutable
from tools.realtime_market_feed.forward_research import _canonical, _is_under, _need
from tools.realtime_market_feed.native_consumers import _safe_generated_path


POLICY_FIELDS = {
    "schema", "source_day_ms", "holdout_start_ms", "forward_partition",
    "valid_until_ms", "archive", "zip_sha256", "checksum_sha256",
    "warehouse_root", "report_root", "protected_roots", "rights_reference",
    "custody_reference", "trading_authority",
}

def read_pinned_archive(path, expected, limit):
    source = _safe_generated_path(path, generated=False)
    _need(source.is_file() and source.stat().st_nlink == 1, "CONTINUOUS_DAILY_INPUT_SCOPE")
    with source.open("rb") as stream:
        raw = stream.read(limit + 1)
    _need(0 < len(raw) <= limit and sha256(raw).hexdigest() == expected, "CONTINUOUS_DAILY_INPUT_PIN")
    return raw


def tick(policy_path, policy_pin, *, now_ms=None):
    """Advance one retained pre-Holdout Daily import independently of WebSocket closes."""
    policy = read(policy_path, policy_pin)
    now_ms = time_ns() // 1_000_000 if now_ms is None else now_ms
    _need(type(policy) is dict and set(policy) == POLICY_FIELDS
          and policy["schema"] == "aql.continuous-retained-daily.v1"
          and policy["trading_authority"] == "NONE"
          and type(policy["valid_until_ms"]) is int and now_ms < policy["valid_until_ms"]
          and all(type(policy[key]) is str and 0 < len(policy[key].strip()) <= 1024
                  for key in ("rights_reference", "custody_reference")),
          "CONTINUOUS_DAILY_POLICY")
    day = policy["source_day_ms"]
    _need(type(day) is int and day > 0 and day % DAY == 0, "DAILY_SOURCE_DAY_INVALID")
    holdout = policy["holdout_start_ms"]
    partition = policy["forward_partition"]
    _need(type(holdout) is int and holdout == required_holdout()
          and ((partition is None and day + DAY <= holdout)
               or (policy["warehouse_root"] is None and valid_forward_partition(partition, day, holdout))),
          "CONTINUOUS_DAILY_HOLDOUT_SCOPE")
    _need(type(policy["protected_roots"]) is list and bool(policy["protected_roots"]),
          "CONTINUOUS_DAILY_PROTECTED_ROOTS")
    archive = _safe_generated_path(policy["archive"], generated=False).resolve()
    warehouse = None if partition is not None else _safe_generated_path(
        policy["warehouse_root"], generated=False).resolve()
    report = _safe_generated_path(policy["report_root"], generated=False).resolve()
    protected = [Path(value).resolve() for value in policy["protected_roots"]]
    inputs = (archive.parent, Path(policy_path).resolve().parent, *protected)
    managed = (report,) if warehouse is None else (warehouse, report)
    _need(report.is_dir()
          and (warehouse is None or ((warehouse / "catalog" / "warehouse-policy.json").is_file()
                                      and not _is_under(warehouse, report) and not _is_under(report, warehouse)))
          and all(not _is_under(target, source) and not _is_under(source, target)
                  for target in managed for source in inputs),
          "CONTINUOUS_DAILY_ROOT_SCOPE")
    result = {
        "schema": "aql.continuous-retained-daily-tick.v1", "policy_sha256": policy_pin,
        "source_day_ms": day, "orders": 0, "trading_authority": "NONE",
    }
    checksum = archive.with_name(archive.name + ".CHECKSUM")
    if now_ms < day + DAY or not archive.is_file() or not checksum.is_file():
        return dict(result, status="WAIT_DAILY_PUBLICATION", warehouse_status="UNCHANGED")
    with exclusive(report):
        if partition is not None:
            date = datetime.fromtimestamp(day // 1000, tz=timezone.utc).date().isoformat()
            name = f"BTCUSDT-1m-{date}.zip"
            _need(archive.name == name, "DAILY_ARCHIVE_DAY_MISMATCH")
            raw = read_pinned_archive(archive, policy["zip_sha256"], MAX_ZIP)
            sidecar = read_pinned_archive(checksum, policy["checksum_sha256"], 512)
            rows, member = parse_archive(raw, sidecar, "data/spot/daily/klines/BTCUSDT/1m/" + name, now_ms)
            _need(len(rows) == DAY // 60000, "CONTINUOUS_DAILY_INCOMPLETE_ARCHIVE")
            evidence = dict(
                result, status="FORWARD_DAILY_RETAINED_VERIFIED", warehouse_status="UNCHANGED",
                dataset_id=partition["dataset_id"], source_class="RETROSPECTIVE_NON_PIT",
                archive_sha256=policy["zip_sha256"], checksum_sha256=policy["checksum_sha256"],
                member_sha256=member["member_sha256"],
            )
            write_immutable(report / f"forward-daily-{policy_pin}.json", _canonical(evidence))
            return evidence
        native = import_one_retained(
            HistoricalWarehouse(warehouse), archive, source_day_ms=day,
            expected_zip_sha256=policy["zip_sha256"], expected_checksum_sha256=policy["checksum_sha256"],
            observed_ms=now_ms,
        )
        registry = native["registry"]
        source = next(row for row in registry["sources"] if row["source_zip_sha256"] == policy["zip_sha256"])
        evidence = dict(
            result, status="DAILY_RETAINED_VERIFIED", warehouse_status="REGISTRY_VERIFIED",
            registry_sha256=registry["snapshot_sha256"], source_receipt_sha256=source["source_receipt_sha256"],
        )
        # A later generation can include this same source alongside other days.
        destination = report / f"daily-{policy_pin}-{registry['snapshot_sha256']}.json"
        write_immutable(destination, _canonical(evidence))
        return evidence


def generate_next_policy(previous_path, previous_pin, archive, output, *, expires_ms, now_ms=None):
    """Create candidate policy bytes from a locally retained, verified next day."""
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    previous = read(previous_path, previous_pin)
    _need(type(previous) is dict and set(previous) == POLICY_FIELDS
          and previous["schema"] == "aql.continuous-retained-daily.v1"
          and previous["trading_authority"] == "NONE"
          and type(previous["source_day_ms"]) is int and previous["source_day_ms"] > 0
          and previous["source_day_ms"] % DAY == 0,
          "CONTINUOUS_DAILY_PREVIOUS_POLICY")
    day = previous["source_day_ms"] + DAY
    _need(type(expires_ms) is int and day + DAY <= now < expires_ms,
          "CONTINUOUS_DAILY_NEXT_DAY_CLOCK")
    holdout, partition = previous["holdout_start_ms"], previous["forward_partition"]
    _need(type(holdout) is int and holdout == required_holdout()
          and ((partition is None and day + DAY <= holdout)
               or (previous["warehouse_root"] is None and valid_forward_partition(partition, day, holdout))),
          "CONTINUOUS_DAILY_HOLDOUT_SCOPE")
    archive = _safe_generated_path(archive, generated=False).resolve()
    checksum = _safe_generated_path(archive.with_suffix(".zip.CHECKSUM"), generated=False)
    date = datetime.fromtimestamp(day // 1000, tz=timezone.utc).date().isoformat()
    _need(archive.name == f"BTCUSDT-1m-{date}.zip", "DAILY_ARCHIVE_DAY_MISMATCH")
    output = _safe_generated_path(output, generated=False).resolve()
    protected = [Path(previous_path).resolve().parent, archive.parent,
                 Path(previous["report_root"]), *(Path(root) for root in previous["protected_roots"])]
    if previous["warehouse_root"] is not None:
        protected.append(Path(previous["warehouse_root"]))
    _need(output.parent.is_dir() and all(not _is_under(output, root) for root in protected),
          "CONTINUOUS_DAILY_CANDIDATE_OUTPUT_SCOPE")

    def capture(path, limit):
        _need(path.is_file() and path.stat().st_nlink == 1, "CONTINUOUS_DAILY_INPUT_SCOPE")
        with path.open("rb") as stream:
            value = stream.read(limit + 1)
        _need(0 < len(value) <= limit, "CONTINUOUS_DAILY_INPUT_BOUND")
        return value

    raw, sidecar = capture(archive, MAX_ZIP), capture(checksum, 512)
    rows, _ = parse_archive(raw, sidecar, "data/spot/daily/klines/BTCUSDT/1m/" + archive.name, now)
    _need(len(rows) == DAY // 60000, "CONTINUOUS_DAILY_INCOMPLETE_ARCHIVE")
    candidate = dict(previous, source_day_ms=day, valid_until_ms=expires_ms, archive=str(archive),
                     zip_sha256=sha256(raw).hexdigest(), checksum_sha256=sha256(sidecar).hexdigest())
    document = _canonical(candidate)
    write_immutable(output, document)
    return dict(status="DAILY_POLICY_CANDIDATE_REQUIRES_OWNER_PIN", candidate_sha256=sha256(document).hexdigest(),
                source_day_ms=day, orders=0, trading_authority="NONE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("policy_sha256")
    parser.add_argument("--generate-next", type=Path, metavar="RETAINED_ZIP")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--expires-ms", type=int)
    args = parser.parse_args()
    if args.generate_next is not None:
        if args.output is None or args.expires_ms is None:
            parser.error("--generate-next requires --output and --expires-ms")
        result = generate_next_policy(args.policy, args.policy_sha256, args.generate_next,
                                      args.output, expires_ms=args.expires_ms)
    else:
        if args.output is not None or args.expires_ms is not None:
            parser.error("--output and --expires-ms require --generate-next")
        result = tick(args.policy, args.policy_sha256)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
