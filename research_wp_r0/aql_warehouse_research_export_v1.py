"""Read-only Generic H query projection from a pinned, detached native export."""
from hashlib import sha256
import json
from pathlib import Path
import stat

from research_wp_r0.aql_archive_custody_bridge_v1 import digest

PREFIX = "warehouse-export:"
LIMIT = 8 * 1024 * 1024
STEP = 900_000


def need(ok, code):
    if not ok:
        raise ValueError(code)


def query_export(path, *, expected_sha256, max_end_ms, include_native_rows=False):
    """Verify a bounded detached export before projecting its historical bars.

    The requested window is inside the same JSON as the bars. Its only
    authentication is the SHA-256 of the entire file, so a trusted window
    cannot be checked before reading and hashing those bytes. Check it before
    using registry or row data. The caller's limit is required before any I/O.
    """
    need(type(max_end_ms) is int and max_end_ms > 0, "EXPORT_WINDOW_LIMIT_REQUIRED")
    from tools.atlas_holdout import required_holdout

    need(max_end_ms <= required_holdout(), "EXPORT_WINDOW_LIMIT_SCOPE")
    path = Path(path).absolute()
    for component in (path, *path.parents):
        info = component.lstat()
        need(not stat.S_ISLNK(info.st_mode)
             and not getattr(info, "st_file_attributes", 0) & 0x400, "EXPORT_LINK")
    info = path.stat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "EXPORT_FILE_SCOPE")
    with path.open("rb") as handle:
        raw = handle.read(LIMIT + 1)
    need(0 < len(raw) <= LIMIT and sha256(raw).hexdigest() == expected_sha256, "EXPORT_BYTE_PIN")
    source = json.loads(raw)
    need(set(source) == {"bars", "registry", "requested_window", "cutoff_ms"}, "EXPORT_SHAPE")
    begin, end = source["requested_window"]
    cutoff = source["cutoff_ms"]
    need(all(type(x) is int for x in (begin, end, cutoff))
         and 0 <= begin < end <= cutoff and begin % STEP == end % STEP == 0
         and (end - begin) // STEP <= 4096, "EXPORT_WINDOW")
    need(end <= max_end_ms, "EXPORT_WINDOW_LIMIT")
    registry = source["registry"]
    registry_pin = registry.get("snapshot_sha256")
    need(registry.get("schema") == "aql.warehouse.registry-snapshot.v1"
         and registry.get("source_class") == "RETROSPECTIVE_NON_PIT"
         and registry.get("trading_authority") == "NONE"
         and registry_pin == digest({k: v for k, v in registry.items() if k != "snapshot_sha256"})
         and any(lo <= begin and end <= hi for lo, hi in registry["covered_intervals"]),
         "EXPORT_REGISTRY_COVERAGE")
    bars = []
    need(len(source["bars"]) == (end - begin) // STEP, "EXPORT_DENOMINATOR")
    for opened, row in zip(range(begin, end, STEP), source["bars"]):
        need(row.get("schema") == "aql.research.finalized-timeframe.v1"
             and row.get("source_class") == "RETROSPECTIVE_NON_PIT"
             and row.get("symbol") == "BTCUSDT" and row.get("interval") == "15m"
             and row.get("open_ms") == opened and row.get("close_exclusive_ms") == opened + STEP
             and type(row.get("available_at_ms")) is int
             and opened + STEP <= row["available_at_ms"] <= cutoff
             and row.get("constituent_count") == 15 and len(row["constituent_sha256"]) == 15
             and all(isinstance(pin, str) and len(pin) == 64
                     and set(pin) <= set("0123456789abcdef") for pin in row["constituent_sha256"])
             and row.get("trading_authority") == "NONE" and row.get("pit_oos") == "NOT_ATTESTED"
             and row.get("sha256") == digest({k: v for k, v in row.items() if k != "sha256"}),
             "EXPORT_PROJECTION_BINDING")
        bar = dict(bar_open_ms=opened, bar_close_ms=opened + STEP - 1,
                   observation_lower_bound_ms=row["available_at_ms"], historical_known_at_ms=None,
                   bar_checksum=row["sha256"])
        bar.update({name: float(row[key]) for name, key in zip(
            ("open", "high", "low", "close", "volume"), ("o", "h", "l", "c", "v"))})
        bars.append(bar)
    body = dict(schema="aql.core.local-history-query.v1", dataset_id=PREFIX + registry_pin,
                version=1, source_bytes_sha256=expected_sha256, manifest_integrity_sha256=registry_pin,
                start_ms=begin, end_exclusive_ms=end, decision_cutoff_ms=cutoff, coverage="COMPLETE",
                missing_bar_opens=[], required_bar_count=len(bars), available_bar_count=len(bars),
                bars=bars, source_availability="RETROSPECTIVE_NON_PIT", historical_pit="NOT_ATTESTED",
                universe="NOT_ATTESTED")
    query = {**body, "query_sha256": digest(body)}
    if include_native_rows:
        return query, source["bars"]
    return query
