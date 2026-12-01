"""017: one bounded command from approved detached Warehouse custody to research WAIT.

Source and rights are explicit owner inputs; no live root, WAL, network, source
writes, historical PIT/OOS claims, scheduler, broker or new evaluation engine.
"""
from __future__ import annotations
import argparse
from copy import copy
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

from tools.atlas_holdout import required_holdout
from research_wp_r0.strategy_definition import StrategyDefinition
from research_wp_r0.aql_warehouse_research_export_v1 import query_export, need
from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory
from tools.atlas_017_research import run, seal

STEP, MAX_BARS, MIN_BARS = 900000, 96, 32
STRATEGY_SHA = "bab9bac7e8cbb6dca5db21ba685a5027d2f197babbc2ec7c60468233a724aabf"
STRATEGY = {
    "schema_version":"1","scope":"RESEARCH_ONLY",
    "strategy_id":"first_cycle_sma3_8","strategy_version":"v1",
    "indicators":[
        {"indicator_id":"SMA_v1","version":"1","name":"trend",
         "parameters":{"period":3},"constraints":{"period":{"type":"int","min":2,"max":20}}},
        {"indicator_id":"SMA_v1","version":"1","name":"slow",
         "parameters":{"period":8},"constraints":{"period":{"type":"int","min":2,"max":20}}}],
    "entry":{"op":"gt","left":{"op":"indicator","name":"trend","field":"value","lag":0},
             "right":{"op":"indicator","name":"slow","field":"value","lag":0}},
    "exit":{"op":"lt","left":{"op":"indicator","name":"trend","field":"value","lag":0},
            "right":{"op":"indicator","name":"slow","field":"value","lag":0}},
    "risk":{"entry_ttl_bars":2,"holding_bars":16,"max_exposure":1,
            "max_leverage":1,"stop_fraction":0.01,"target_fraction":0.03,
            "unit":"ENTRY_NOTIONAL"},
    "timing":{"decision":"CONFIRMED_CLOSE","entry_execution":"NEXT_ELIGIBLE_OPEN",
              "ambiguity":"REJECT"}}
TAKER_COSTS = {"fee_entry_bps":"10","fee_exit_bps":"10",
               "spread_entry_bps":"1","spread_exit_bps":"1",
               "slippage_entry_bps":"2","slippage_exit_bps":"2",
               "funding_bps_per_bar":"0"}


def safe(path, *, required=True):
    path = Path(path).absolute()
    for item in (path, *path.parents):
        if item.exists() or item.is_symlink():
            mode = item.lstat()
            need(not stat.S_ISLNK(mode.st_mode) and
                 not (getattr(mode, "st_file_attributes", 0) & 0x400),
                 "017_LINK_OR_REPARSE_DENIED")
    if required:
        need(path.exists(), "017_EXACT_SOURCE_NOT_FOUND")
    return path


def check_pin(value):
    return type(value) is str and len(value) == 64 and set(value) <= set("0123456789abcdef")


def write_immutable(path, raw):
    path = safe(path, required=False)
    need(path.parent.is_dir(), "017_OUTPUT_PARENT_REQUIRED")
    if path.exists():
        need(path.is_file() and path.stat().st_nlink == 1 and
             path.read_bytes() == raw, "017_OUTPUT_CONFLICT")
        return
    fd, temporary = tempfile.mkstemp(prefix=".017-pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            path = safe(path)
            need(path.is_file() and path.stat().st_nlink == 1
                 and path.read_bytes() == raw, "017_OUTPUT_CONFLICT")
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def detached_read_lock(root):
    """Reserve the existing Warehouse writer byte without invoking writer recovery."""
    target = safe(root / "catalog/writer.lock")
    need(target.is_file() and target.stat().st_nlink == 1, "017_DETACHED_LOCK_INVALID")
    with target.open("r+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("017_DETACHED_WRITER_BUSY") from exc
        # Both kernels release the range/flock when the handle closes.
        yield


def frozen_assets():
    definition = {"definition":STRATEGY, "digest":STRATEGY_SHA}
    need(StrategyDefinition.from_dict(definition).digest == STRATEGY_SHA,
         "017_APPROVED_STRATEGY_SHA_DRIFT")
    costs = seal(dict(schema=factory.COST_SCHEMA,costs=TAKER_COSTS,
                      market="SPOT",direction="LONG",
                      scenario_class="OWNER_DECLARED_RESEARCH_SCENARIO",
                      owner_operator_authorized=True,
                      fill_semantics="NEXT_ELIGIBLE_OPEN_UNKNOWN_ON_INTRABAR_TOUCH",
                      holdout="SEALED_UNOPENED",trading_authority="NONE"))
    return definition, costs


def selected_window(registry, start, end):
    need(type(start) is int and type(end) is int and 0 <= start < end
         and start % STEP == end % STEP == 0, "017_ALLOWED_WINDOW_REQUIRED")
    for lo, hi in registry["covered_intervals"]:
        begin = max(start, ((lo + STEP - 1)//STEP)*STEP)
        finish = min(end, hi, begin + MAX_BARS*STEP)
        count = (finish-begin)//STEP
        if count >= MIN_BARS:
            return begin, begin + count*STEP
    raise ValueError("017_NO_COVERED_NON_HOLDOUT_SLICE")


def detached_export(args, output):
    from aql.warehouse.engine import HistoricalWarehouse
    from aql.warehouse.registry import snapshot

    need(type(args.holdout_start_ms) is int and args.holdout_start_ms == required_holdout()
         and args.allowed_start_ms < args.allowed_end_ms <= required_holdout(),
         "017_HOLDOUT_OR_NON_HOLDOUT_BOUND_REQUIRED")
    root = safe(args.detached_root)
    live = Path("E:/ATLAS/DataWarehouse").absolute()
    need(root.is_dir() and not root.is_relative_to(live) and not live.is_relative_to(root),
         "017_LIVE_ROOT_OR_INVALID_CUSTODY")
    need(not root.is_relative_to(output) and not output.is_relative_to(root),
         "017_OUTPUT_SOURCE_OVERLAP")
    with detached_read_lock(root):
        need((root/"catalog/warehouse-policy.json").is_file() and
             not any(root.glob("bars/*.sqlite-wal")) and
             not any(root.glob("bars/*.sqlite-shm")) and
             not any(root.glob("bars/*.sqlite-journal")),
             "017_NOT_QUIESCENT_DETACHED_SNAPSHOT")
        # Metadata-only ceiling BEFORE Registry's full source-provenance traversal.
        # Larger detached stores require an already sanctioned <=8MiB native export.
        file_count, total_bytes = 0, 0
        for section in ("catalog", "bars", "raw", "receipts", "quarantine"):
            folder = root/section
            if not folder.exists():
                continue
            for directory, dirs, files in os.walk(folder, followlinks=False):
                for name in dirs:
                    safe(Path(directory)/name)
                for name in files:
                    item = safe(Path(directory)/name)
                    need(item.is_file() and item.stat().st_nlink == 1,
                         "017_UNSAFE_DETACHED_FILE")
                    file_count += 1
                    total_bytes += item.stat().st_size
                    need(file_count <= 1024 and total_bytes <= 256*1024*1024,
                         "017_DETACHED_SOURCE_RESOURCE_CAP_USE_EXPORT")
        # Read ONLY the externally pinned Registry metadata before the native
        # verifier traverses data. Refuse a detached root containing Holdout bars.
        registry_file = safe(root/"catalog"/"registry"/
                             ("snapshot-" + args.registry_sha256 + ".json"))
        need(registry_file.is_file() and registry_file.stat().st_size <= 1024*1024,
             "017_REGISTRY_METADATA_BUDGET")
        registry_meta = json.loads(registry_file.read_bytes())
        from aql.warehouse.storage import canonical
        need(registry_meta.get("snapshot_sha256") == args.registry_sha256
             and sha256(canonical({k:v for k,v in registry_meta.items()
                                   if k != "snapshot_sha256"})).hexdigest() == args.registry_sha256,
             "017_REGISTRY_METADATA_PIN")
        need(registry_meta.get("last_open_ms") is not None and
             registry_meta["last_open_ms"] + 60000 <= args.holdout_start_ms,
             "017_DETACHED_ROOT_CONTAINS_SEALED_HOLDOUT_USE_EXPORT")
        warehouse = HistoricalWarehouse(root, test_root=True)
        registry = snapshot(warehouse)
        need(registry["snapshot_sha256"] == args.registry_sha256 and
             registry["source_class"] == "RETROSPECTIVE_NON_PIT" and
             registry["trading_authority"] == "NONE", "017_REGISTRY_EXTERNAL_PIN_DRIFT")
        start,end = selected_window(registry,args.allowed_start_ms,args.allowed_end_ms)
        need(end <= registry["as_of_ms"],"017_AVAILABILITY_CUTOFF")
        native = warehouse.query("15m",start,end,cutoff_ms=registry["as_of_ms"],
                                 max_bars=MAX_BARS,include_registry=True)
        raw = json.dumps(native,sort_keys=True,separators=(",",":"),
                         allow_nan=False).encode("utf-8")
        need(len(raw) <= 8*1024*1024,"017_EXPORT_SIZE")
    folder = output/"exports"
    folder.mkdir(exist_ok=True)
    path = folder/"native-query.json"
    write_immutable(path,raw)
    pin = sha256(raw).hexdigest()
    query = query_export(path,expected_sha256=pin, max_end_ms=required_holdout())
    need(query["manifest_integrity_sha256"] == args.registry_sha256,
         "017_EXPORT_REGISTRY_DRIFT")
    receipt = dict(schema="aql.017.detached-export-custody.v1", export_sha256=pin,
                   registry_sha256=args.registry_sha256, query_sha256=query["query_sha256"],
                   start_ms=start, end_exclusive_ms=end, cutoff_ms=registry["as_of_ms"],
                   registry_event_watermark=registry["event_watermark"],
                   source_file_count=file_count, source_bytes=total_bytes,
                   coordination="DETACHED_WAREHOUSE_NATIVE_EXCLUSIVE_LOCK",
                   custody_reference_sha256=sha256(args.custody_reference.encode()).hexdigest(),
                   rights_reference_sha256=sha256(args.rights_reference.encode()).hexdigest(),
                   holdout_start_ms=args.holdout_start_ms, valid_until_ms=args.valid_until_ms,
                   trading_authority="NONE")
    write_immutable(folder / "custody.json", canonical(receipt))
    return path,pin,query


def execute(args, *, _fixture_shadow_definition=None):
    now_ms = int(datetime.now(timezone.utc).timestamp()*1000)
    need(bool(args.rights_reference and args.rights_reference.strip())
         and bool(args.custody_reference and args.custody_reference.strip())
         and check_pin(args.registry_sha256)
         and now_ms < args.valid_until_ms <= now_ms + 72*3600*1000,
         "017_MISSING_RIGHTS_OR_EXTERNAL_CUSTODY_EVIDENCE")
    need(type(args.holdout_start_ms) is int
         and args.holdout_start_ms == required_holdout()
         and args.allowed_start_ms < args.allowed_end_ms <= args.holdout_start_ms,
         "017_HOLDOUT_OR_NON_HOLDOUT_BOUND_REQUIRED")
    need((args.export is None) != (args.detached_root is None),
         "017_ONE_DETACHED_SOURCE_ONLY")
    output = safe(args.output,required=False)
    need(output.parent.is_dir() and
         (not output.exists() or output.is_dir()) and
         shutil.disk_usage(output.parent).free >= 256*1024*1024,
         "017_OUTPUT_BUDGET_OR_ROOT")
    definition,costs = frozen_assets()
    if _fixture_shadow_definition is not None:
        from tools.realtime_market_feed.native_consumers import _safe_generated_path
        need(args.export is not None and args.detached_root is None, "017_SHADOW_DETACHED_ONLY")
        _safe_generated_path(args.export)
        _safe_generated_path(output)
        definition = _fixture_shadow_definition
    strategy_sha = StrategyDefinition.from_dict(definition).digest
    if args.export:
        path = safe(args.export)
        need(path.is_file() and path.stat().st_nlink == 1 and
             check_pin(args.export_sha256), "017_INDEPENDENT_EXPORT_PIN_REQUIRED")
        need(not output.is_relative_to(path.parent) and
             not path.parent.is_relative_to(output), "017_OUTPUT_SOURCE_OVERLAP")
        pin = args.export_sha256
        query = query_export(path,expected_sha256=pin, max_end_ms=required_holdout())
        need(query["manifest_integrity_sha256"] == args.registry_sha256 and
             MIN_BARS <= query["required_bar_count"] <= MAX_BARS and
             args.allowed_start_ms <= query["start_ms"] <
             query["end_exclusive_ms"] <= args.allowed_end_ms,
             "017_WINDOW_SOURCE_OR_REGISTRY")
        output.mkdir(exist_ok=True)
    else:
        need(args.export_sha256 is None,"017_EXPORT_PIN_WITH_WAREHOUSE")
        output.mkdir(exist_ok=True)
        path,pin,query = detached_export(args,output)
    plan = dict(export=str(path),export_sha=pin,definition=definition,
                costs=costs,output=str(output/"results"),
                rights_reference=args.rights_reference,
                valid_until_ms=args.valid_until_ms)
    raw = json.dumps(plan,sort_keys=True,separators=(",",":"),
                     allow_nan=False).encode("utf-8")
    need(len(raw) <= 131072, "017_PLAN_LIMIT")
    plan_hash = sha256(raw).hexdigest()
    write_immutable(output/"research-plan.json",raw)
    write_immutable(output/"research-plan.sha256",(plan_hash+"\n").encode("ascii"))
    base = dict(plan_sha256=plan_hash,source_sha256=pin,
                registry_sha256=args.registry_sha256,
                query_sha256=query["query_sha256"],
                bars=query["required_bar_count"],strategy_sha256=strategy_sha,
                original_market_PIT="NOT_ATTESTED",scientific_OOS="NOT_ATTESTED",
                custody_evidence="OWNER_SUPPLIED_NOT_INDEPENDENTLY_WITNESSED")
    if args.preflight_only:
        return dict(base,status="017_PREFLIGHT_VERIFIED_NO_RESEARCH_RUN")
    result = run(**plan)
    wait = result["secretary"]
    need(wait["status"] == "WAIT_RESEARCH_REVIEW" and
         wait["trading_authority"] == "NONE",
         "017_SECRETARY_WAIT_OR_NO_AUTHORITY")
    # An immutable, privacy-scoped evidence receipt survives process replay.
    # Transient invocation receipts can change; only canonical experiment and
    # durable Secretary-route parents define this stable evidence identity.
    evidence = dict(schema="aql.017.owner-private-research-evidence.v1",
                    plan_sha256=plan_hash, export_sha256=pin,
                    registry_sha256=args.registry_sha256,
                    query_sha256=query["query_sha256"],
                    source_use_reference_sha256=sha256(args.rights_reference.encode("utf-8")).hexdigest(),
                    strategy_sha256=strategy_sha,
                    experiment_id=wait["experiment_id"],
                    factory_package_sha256=wait["factory_package_sha256"],
                    secretary_route_sha256=wait["secretary_route_sha256"],
                    secretary_status=wait["status"],
                    signal_census=result["opportunities"],
                    modeled_summary=result["modeled"],
                    historical_pit="NOT_ATTESTED", scientific_oos="NOT_ATTESTED",
                    discoverer="NOT_RUN_SEPARATE_PROOF_REQUIRED",
                    trading_authority="NONE", orders=0)
    evidence_raw = json.dumps(evidence,sort_keys=True,separators=(",",":"),
                              allow_nan=False).encode("utf-8")
    evidence_sha = sha256(evidence_raw).hexdigest()
    write_immutable(output/"private-research-evidence.json",evidence_raw)
    need(sha256((output/"private-research-evidence.json").read_bytes()).hexdigest()
         == evidence_sha,"017_EVIDENCE_READBACK_DRIFT")
    public = dict(schema="aql.017.sanitized-research-status.v1",
                  status="017_BOUNDED_RETROSPECTIVE_RESEARCH_COMPLETED",
                  private_evidence_sha256=evidence_sha,
                  plan_sha256=plan_hash,export_sha256=pin,
                  registry_sha256=args.registry_sha256,
                  query_sha256=query["query_sha256"],
                  strategy_sha256=strategy_sha,
                  experiment_id=wait["experiment_id"],
                  factory_package_sha256=wait["factory_package_sha256"],
                  secretary_route_sha256=wait["secretary_route_sha256"],
                  secretary_status="WAIT_RESEARCH_REVIEW",
                  opportunity_counts=result["opportunities"],
                  scientific_oos="NOT_ATTESTED",historical_pit="NOT_ATTESTED",
                  discoverer="NOT_RUN_SEPARATE_PROOF_REQUIRED",orders=0,
                  evidence_class="OWNER_HOST_RUN_PENDING_INDEPENDENT_AUDIT")
    write_immutable(output/"sanitized-research-status.json",
                    json.dumps(public,sort_keys=True,separators=(",",":"),
                               allow_nan=False).encode("utf-8"))
    return public


def prepare_intake(args):
    """Build the private launcher input only after the native source preflight."""
    preflight = copy(args)
    preflight.preflight_only = True
    checked = execute(preflight)
    need(checked["status"] == "017_PREFLIGHT_VERIFIED_NO_RESEARCH_RUN",
         "017_INTAKE_PREFLIGHT_REQUIRED")
    env = dict(
        ATLAS017_REGISTRY_SHA256=args.registry_sha256,
        ATLAS017_CUSTODY_REFERENCE=args.custody_reference,
        ATLAS017_RIGHTS_REFERENCE=args.rights_reference,
        ATLAS017_ALLOWED_START_MS=str(args.allowed_start_ms),
        ATLAS017_ALLOWED_END_MS=str(args.allowed_end_ms),
        ATLAS017_HOLDOUT_START_MS=str(args.holdout_start_ms),
        ATLAS017_VALID_UNTIL_MS=str(args.valid_until_ms),
        ATLAS017_OUTPUT_ROOT=str(safe(args.output)),
    )
    if args.export is not None:
        env.update(ATLAS017_DETACHED_EXPORT=str(safe(args.export)),
                   ATLAS017_EXPORT_SHA256=args.export_sha256)
    else:
        env["ATLAS017_DETACHED_ROOT"] = str(safe(args.detached_root))
    document = {"schema": "aql.017.private-owner-intake.v1", "environment": env}
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    need(len(raw) <= 16384, "017_INTAKE_SIZE")
    name = "private-owner-intake.json"
    target = safe(args.output) / name
    write_immutable(target, raw)
    pin = sha256(raw).hexdigest()
    need(sha256(target.read_bytes()).hexdigest() == pin, "017_INTAKE_READBACK_DRIFT")
    return dict(checked, status="CORE_017_SOURCE_INTAKE_READY",
                private_intake_name=name, private_intake_sha256=pin,
                original_run="NOT_STARTED")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--detached-root",type=Path)
    parser.add_argument("--export",type=Path)
    parser.add_argument("--export-sha256")
    parser.add_argument("--registry-sha256",required=True)
    parser.add_argument("--custody-reference",required=True)
    parser.add_argument("--rights-reference",required=True)
    parser.add_argument("--allowed-start-ms",type=int,required=True)
    parser.add_argument("--allowed-end-ms",type=int,required=True)
    parser.add_argument("--valid-until-ms",type=int,required=True)
    parser.add_argument("--holdout-start-ms",type=int,required=True)
    parser.add_argument("--output",type=Path,required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight-only", action="store_true")
    mode.add_argument("--prepare-intake", action="store_true")
    args = parser.parse_args()
    try:
        result = prepare_intake(args) if args.prepare_intake else execute(args)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps(dict(status="BLOCKED_EXACT",reason=str(exc),
                              original_run="NOT_COMPLETED")),file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result,sort_keys=True,allow_nan=False))


if __name__=="__main__":
    main()
