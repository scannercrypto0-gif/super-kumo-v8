"""Reconcile one completed forward slot with separately authorized detached daily bytes."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import stat

from aql.research_timeframes import project_finalized_1m
from aql.warehouse.engine import DAY, parse_archive
from aql.warehouse.source import MAX_ZIP
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed.atlas_integration import reconcile_daily_bar
from tools.realtime_market_feed.close_dispatch import _pinned, valid_forward_partition
from tools.realtime_market_feed.close_io import write_immutable
from tools.realtime_market_feed.native_consumers import _safe_generated_path


def _read_detached(path, expected, limit):
    path = _safe_generated_path(path, generated=False)
    info = path.stat()
    fr._need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "FORWARD_DAILY_INPUT_SCOPE")
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    fr._need(0 < len(raw) <= limit and sha256(raw).hexdigest() == expected,
             "FORWARD_DAILY_INPUT_PIN")
    return raw


def reconcile_forward_daily(dispatch_path, dispatch_pin, authority_path, authority_pin,
                            archive, checksum, *, output_root):
    output_root = _safe_generated_path(output_root, generated=False).resolve()
    fr._need(output_root.is_dir() and all(
        not fr._is_under(output_root, Path(source).resolve().parent)
        and not fr._is_under(Path(source).resolve(), output_root)
        for source in (dispatch_path, authority_path, archive, checksum)
    ), "FORWARD_DAILY_OUTPUT_SCOPE")
    authority = _pinned(authority_path, authority_pin)
    fr._need(type(authority) is dict and set(authority) == {
        "schema", "dispatch_sha256", "partition", "holdout_start_ms", "archive_sha256",
        "checksum_sha256", "observed_ms", "rights_reference", "custody_reference",
        "trading_authority",
    } and authority["schema"] == "aql.forward.detached-daily-authority.v1"
        and authority["dispatch_sha256"] == dispatch_pin
        and authority["trading_authority"] == "NONE"
        and all(type(authority[k]) is str and 0 < len(authority[k].strip()) <= 1024
                for k in ("rights_reference", "custody_reference")), "FORWARD_DAILY_AUTHORITY")
    dispatch = _pinned(dispatch_path, dispatch_pin)
    fr._need(type(dispatch) is dict and dispatch.get("schema") == "aql.forward.close-dispatch.v1"
             and dispatch.get("context_basis") == "15_COMMIT_WITNESSED_FORWARD_WAREHOUSE_BARS"
             and dispatch.get("warehouse_context_query_sha256") is None
             and dispatch.get("warehouse_context_registry_sha256") is None
             and dispatch.get("secretary_status") == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"
             and type(dispatch.get("orders")) is int and dispatch["orders"] == 0
             and dispatch.get("trading_authority") == "NONE", "FORWARD_DAILY_DISPATCH_SCOPE")
    row = dispatch["latest_projected_bar"]
    opened = row.get("open_ms")
    partition = authority["partition"]
    holdout = authority["holdout_start_ms"]
    fr._need(type(opened) is int and opened % fr.STEP_MS == 0
             and row.get("symbol") == "BTCUSDT" and row.get("interval") == "15m"
             and row.get("close_exclusive_ms") == opened + fr.STEP_MS
             and dispatch["slot"] == {"symbol": "BTCUSDT", "close_exclusive_ms": opened + fr.STEP_MS}
             and type(dispatch.get("holdout_start_ms")) is int
             and holdout == dispatch["holdout_start_ms"]
             and valid_forward_partition(partition, opened, holdout)
             and dispatch.get("forward_partition_sha256") == fr._sha(partition),
             "FORWARD_DAILY_PARTITION_SCOPE")
    day = opened // DAY * DAY
    observed = authority["observed_ms"]
    available = row.get("available_at_ms")
    fr._need(day >= partition["earliest_open_ms"] and type(observed) is int and observed >= day + DAY
             and type(available) is int and observed >= available, "FORWARD_DAILY_PERIOD_SCOPE")
    date = datetime.fromtimestamp(day / 1000, timezone.utc).strftime("%Y-%m-%d")
    key = f"data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-{date}.zip"
    fr._need(Path(archive).exists() and Path(checksum).exists(), "FORWARD_DAILY_PUBLICATION_PENDING")
    raw = _read_detached(archive, authority["archive_sha256"], MAX_ZIP)
    sidecar = _read_detached(checksum, authority["checksum_sha256"], 4096)
    minutes, metadata = parse_archive(raw, sidecar, key, observed)
    fr._need(len(minutes) == DAY // 60000, "FORWARD_DAILY_INCOMPLETE_ARCHIVE")
    slot_minutes = [dict(minute, final=True, source_sha256=minute["constituent_sha256"][0])
                    for minute in minutes if opened <= minute["open_ms"] < opened + fr.STEP_MS]
    archived = project_finalized_1m(slot_minutes, "15m", source_class="RETROSPECTIVE_NON_PIT")
    report = dict(schema="aql.forward.detached-daily-match.v1", slot=dispatch["slot"],
                  forward_partition_sha256=fr._sha(partition), forward_dispatch_sha256=dispatch_pin,
                  daily_authority_sha256=authority_pin, daily_archive_key=key,
                  daily_archive_sha256=authority["archive_sha256"],
                  daily_checksum_sha256=authority["checksum_sha256"],
                  daily_member_sha256=metadata["member_sha256"],
                  match=reconcile_daily_bar(row, archived), orders=0, trading_authority="NONE")
    output = output_root / "forward-daily-reconciliation.json"
    write_immutable(output, fr._canonical(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dispatch", type=Path)
    parser.add_argument("dispatch_sha256")
    parser.add_argument("authority", type=Path)
    parser.add_argument("authority_sha256")
    parser.add_argument("archive", type=Path)
    parser.add_argument("checksum", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    result = reconcile_forward_daily(args.dispatch, args.dispatch_sha256, args.authority,
                                     args.authority_sha256, args.archive, args.checksum, output_root=args.output_root)
    print(json.dumps({"status": result["match"]["status"], "orders": 0,
                      "reconciliation_sha256": fr._sha(result)}, sort_keys=True))


if __name__ == "__main__":
    main()
