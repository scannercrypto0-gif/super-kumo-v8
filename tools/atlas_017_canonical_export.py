"""One explicitly authorized, writer-coordinated retrospective day export."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
from time import monotonic, time_ns

from tools.atlas_holdout import required_holdout
from aql.research_bar_store import ResearchBarStore
from aql.research_timeframes import project_finalized_1m
from aql.warehouse.engine import HistoricalWarehouse, DAY, MINUTE, parse_archive
from aql.warehouse.storage import SHARD_CAP, canonical, seal
from research_wp_r0.aql_warehouse_research_export_v1 import LIMIT, need, query_export
from tools.atlas_017_owner_one_shot import (
    MIN_BARS, MAX_BARS, STEP, check_pin, detached_read_lock, execute, prepare_intake,
    safe, write_immutable,
)

RAW_LIMIT = 4 * 1024 * 1024
METADATA_LIMIT = 2 * 1024 * 1024


def bounded(path, maximum):
    path = safe(path)
    need(path.is_file() and path.stat().st_nlink == 1, "017_CANONICAL_FILE_SCOPE")
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    need(0 < len(raw) <= maximum, "017_CANONICAL_FILE_BUDGET")
    return raw


def quiet(warehouse, shard):
    for path in (shard, shard.with_name("staging.sqlite")):
        for suffix in ("-wal", "-shm", "-journal"):
            candidate = safe(Path(str(path) + suffix), required=False)
            need(not candidate.exists(), "017_CANONICAL_SIDECAR")
    need(not warehouse.path("bars/staging.sqlite").exists(), "017_CANONICAL_PENDING_SHARD")


def registry_tip(warehouse, pin, day, begin, end):
    registry = json.loads(bounded(warehouse.path(f"catalog/registry/snapshot-{pin}.json"), METADATA_LIMIT))
    need(registry.get("snapshot_sha256") == pin
         and seal(canonical({k: v for k, v in registry.items() if k != "snapshot_sha256"})) == pin
         and registry.get("schema") == "aql.warehouse.registry-snapshot.v1"
         and registry.get("source_class") == "RETROSPECTIVE_NON_PIT"
         and registry.get("trading_authority") == "NONE"
         and any(lo <= begin and end <= hi for lo, hi in registry["covered_intervals"]),
         "017_CANONICAL_REGISTRY_PIN_OR_COVERAGE")
    mark = registry["event_watermark"]
    need(type(mark) is int and 0 < mark <= 10**9, "017_CANONICAL_REGISTRY_WATERMARK")
    folder = "catalog/registry/"
    event = json.loads(bounded(warehouse.path(f"{folder}event-{mark:012d}.json"), 65536))
    event_hash = event["event_sha256"]
    checkpoint = bounded(warehouse.path(f"{folder}checkpoint-{mark:012d}.json"), 4096)
    need(event_hash == registry["event_head_sha256"] and event.get("sequence") == mark
         and seal(canonical({k: v for k, v in event.items() if k != "event_sha256"})) == event_hash
         and checkpoint == canonical(dict(sequence=mark, event_sha256=event_hash))
         and not warehouse.path(f"{folder}event-{mark+1:012d}.json").exists(),
         "017_CANONICAL_GENERATION_DRIFT")
    key = f"data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-{day}.zip"
    matches = [r for r in registry["sources"] if r.get("key") == key and r.get("derivation") is None
               and r["first_open_ms"] <= begin and end <= r["last_open_ms"] + MINUTE]
    need(len(matches) == 1, "017_CANONICAL_UNIQUE_DAILY_SOURCE_REQUIRED")
    return registry, matches[0]


def read_day(warehouse, shard, begin, end, registry, entry, deadline):
    pin = entry["source_zip_sha256"]
    need(check_pin(pin), "017_CANONICAL_SOURCE_PIN")
    record = json.loads(bounded(warehouse.path(f"catalog/{pin}.json"), 8192))
    receipt = record["receipt_sha256"]
    check = record["checksum_sha256"]
    need(check_pin(check) and receipt == entry["source_receipt_sha256"]
         and seal(canonical({k: v for k, v in record.items() if k != "receipt_sha256"})) == receipt
         and record.get("publisher_integrity") == "ZIP_CHECKSUM_MATCH"
         and record.get("key") == entry["key"] and record.get("source_zip_sha256") == pin,
         "017_CANONICAL_CATALOG_BINDING")
    raw = bounded(warehouse.path(f"raw/{pin}.zip"), RAW_LIMIT)
    checksum = bounded(warehouse.path(f"raw/{check}.CHECKSUM"), 512)
    need(seal(raw) == pin and seal(checksum) == check, "017_CANONICAL_ARCHIVE_PIN")
    rows, metadata = parse_archive(raw, checksum, entry["key"], record["observed_ms"])
    need(len(rows) <= 1440 and len(rows) == entry["rows"] == record["rows"]
         and metadata["member_sha256"] == record["member_sha256"],
         "017_CANONICAL_ARCHIVE_CENSUS")
    by_time = {r["open_ms"]: r for r in rows}
    store = object.__new__(ResearchBarStore)
    store.path = shard
    bars = []
    cutoff = registry["as_of_ms"]
    with closing(sqlite3.connect(shard.as_uri() + "?mode=ro", uri=True, timeout=0)) as store.db:
        store.db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        for opened in range(begin, end, STEP):
            batch = []
            for t in range(opened, opened + STEP, MINUTE):
                need(monotonic() < deadline, "017_CANONICAL_TIME_BUDGET")
                actual = store.read("BTCUSDT", "1m", t)
                native = by_time.get(t)
                need(actual is not None and native is not None, "017_CANONICAL_SOURCE_GAP")
                need(actual["source_class"] == "RETROSPECTIVE_NON_PIT"
                     and actual["constituent_sha256"] == native["constituent_sha256"]
                     and all(actual[k] == native[k] for k in "ohlcv")
                     and t + MINUTE <= actual["available_at_ms"] <= cutoff,
                     "017_CANONICAL_SHARD_SOURCE_BINDING")
                batch.append(dict(symbol="BTCUSDT", interval="1m", open_ms=t, final=True,
                                  **{k: actual[k] for k in "ohlcv"},
                                  source_sha256=actual["constituent_sha256"][0],
                                  available_at_ms=actual["available_at_ms"]))
            bars.append(project_finalized_1m(batch, "15m"))
    return bars


def export(warehouse, output, *, registry_sha256, begin, end, holdout_start,
           rights_ref, custody_ref, live_access_ref, valid_until_ms):
    now = time_ns() // 1_000_000
    need(all(type(x) is str and 0 < len(x.strip()) <= 1024
             for x in (rights_ref, custody_ref, live_access_ref))
         and check_pin(registry_sha256) and now < valid_until_ms <= now + 72 * 3600000,
         "017_CANONICAL_SCOPED_AUTHORITY_REQUIRED")
    day_start = begin // DAY * DAY
    need(type(holdout_start) is int and holdout_start == required_holdout()
         and 0 <= begin < end <= day_start + DAY <= holdout_start
         and begin % STEP == end % STEP == 0 and MIN_BARS <= (end - begin) // STEP <= MAX_BARS,
         "017_CANONICAL_SINGLE_PRE_HOLDOUT_DAY_REQUIRED")
    day = datetime.fromtimestamp(day_start / 1000, timezone.utc).strftime("%Y-%m-%d")
    target = safe(output, required=False)
    need(not target.is_relative_to(warehouse.root) and not warehouse.root.is_relative_to(target.parent)
         and target.parent.is_dir() and shutil.disk_usage(target.parent).free >= 256 * 1024 * 1024,
         "017_CANONICAL_OUTPUT_SCOPE")
    deadline = monotonic() + 15
    with detached_read_lock(warehouse.root):
        shard = warehouse.path(f"bars/{day}.sqlite")
        quiet(warehouse, shard)
        registry, entry = registry_tip(warehouse, registry_sha256, day, begin, end)
        info = safe(shard).stat()
        need(shard.is_file() and info.st_nlink == 1 and 0 < info.st_size <= SHARD_CAP,
             "017_CANONICAL_SHARD_SCOPE")
        with shard.open("rb") as handle:
            header = handle.read(100)
        need(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\x01\x01",
             "017_CANONICAL_NOT_ROLLBACK_JOURNAL_MODE")
        bars = read_day(warehouse, shard, begin, end, registry, entry, deadline)
        quiet(warehouse, shard)
        after = shard.stat()
        need((info.st_size, info.st_mtime_ns, info.st_ino) ==
             (after.st_size, after.st_mtime_ns, after.st_ino)
             and registry_tip(warehouse, registry_sha256, day, begin, end) == (registry, entry)
             and monotonic() < deadline, "017_CANONICAL_READ_DRIFT_OR_TIMEOUT")
    raw = canonical(dict(bars=bars, registry=registry,
                         requested_window=[begin, end], cutoff_ms=registry["as_of_ms"]))
    need(len(raw) <= LIMIT, "017_CANONICAL_EXPORT_SIZE")
    write_immutable(target, raw)
    pin = seal(raw)
    query = query_export(target, expected_sha256=pin, max_end_ms=required_holdout())
    return dict(status="017_CANONICAL_EXPORT_VERIFIED_NO_RESEARCH_RUN",
                export_sha256=pin, registry_sha256=registry_sha256,
                query_sha256=query["query_sha256"], bars=len(bars),
                source_receipt_sha256=entry["source_receipt_sha256"])


def export_and_research(warehouse, output, research_output, **scope):
    """Export under the writer lock, then run Factory only against detached bytes."""
    export_path = safe(output, required=False)
    result_root = safe(research_output, required=False)
    need(all(not result_root.is_relative_to(root) and not root.is_relative_to(result_root)
             for root in (export_path.parent, warehouse.root))
         and result_root.parent.is_dir()
         and shutil.disk_usage(result_root.parent).free >= 256 * 1024 * 1024,
         "017_CANONICAL_RESEARCH_OUTPUT_SCOPE")
    source = export(warehouse, export_path, **scope)
    args = argparse.Namespace(
        detached_root=None, export=export_path, export_sha256=source["export_sha256"],
        registry_sha256=scope["registry_sha256"], custody_reference=scope["custody_ref"],
        rights_reference=scope["rights_ref"], allowed_start_ms=scope["begin"],
        allowed_end_ms=scope["end"], holdout_start_ms=scope["holdout_start"],
        valid_until_ms=scope["valid_until_ms"], output=result_root, preflight_only=False,
    )
    intake = prepare_intake(args)
    research = execute(args)
    return dict(status=research["status"], source=source, intake=intake, research=research)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--research-output", type=Path,
                        help="Dedicated sibling directory for the authorized one-shot")
    for key in ("registry-sha256", "rights-ref", "custody-ref", "live-access-ref"):
        parser.add_argument("--" + key, required=True)
    for key in ("begin", "end", "holdout-start", "valid-until-ms"):
        parser.add_argument("--" + key, type=int, required=True)
    args = parser.parse_args()
    warehouse = HistoricalWarehouse(Path("E:/ATLAS/DataWarehouse"))
    scope = vars(args)
    research_output = scope.pop("research_output")
    result = (export(warehouse, **scope) if research_output is None
              else export_and_research(warehouse, research_output=research_output, **scope))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
