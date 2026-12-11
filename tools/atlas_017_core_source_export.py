"""Core 017: explicitly authorized, lock-coordinated native Warehouse export.

Engineering bridge only. The operator MUST independently authorize any original
data read. No live query, capture, scheduler or new import runs by default.
The lock covers the pinned Registry tip and one authorized daily shard;
we never copy live SQLite files or bypass the existing immutable 017 reader.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from tools.atlas_holdout import required_holdout
from aql.warehouse.engine import HistoricalWarehouse
from tools.atlas_017_canonical_export import export as export_day
from aql.warehouse.storage import canonical, need
from research_wp_r0.aql_warehouse_research_export_v1 import query_export
from tools.atlas_017_owner_one_shot import (
    STEP, MIN_BARS, MAX_BARS, check_pin,
    prepare_intake, safe, write_immutable,
)

LIVE = Path("E:/ATLAS/DataWarehouse")


def export_and_prepare(args, *, fixture_source=False):
    """Generate a pinned native export and private intake, never execute research.

    fixture_source is ONLY for local generated regression tests. It is not a
    command-line option and is false in the owner-host entry point.
    """
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    need(args.authorized_original_read is True
         and bool(args.source_authorization_reference.strip())
         and bool(args.rights_reference.strip())
         and bool(args.custody_reference.strip())
         and check_pin(args.registry_sha256)
         and now < args.valid_until_ms <= now + 72 * 3600 * 1000,
         "CORE017_EXPLICIT_READ_AUTHORITY_AND_CUSTODY_REQUIRED")
    need(all(type(v) is int for v in (
         args.allowed_start_ms, args.allowed_end_ms, args.holdout_start_ms))
         and args.allowed_start_ms >= 0
         and args.allowed_start_ms % STEP == args.allowed_end_ms % STEP == 0
         and MIN_BARS <= (args.allowed_end_ms - args.allowed_start_ms) // STEP <= MAX_BARS
         and args.allowed_end_ms <= args.holdout_start_ms == required_holdout(),
         "CORE017_WINDOW_OR_HOLDOUT_AUTHORITY")
    root = safe(args.source_root)
    live = safe(LIVE, required=False)
    if not fixture_source:
        need(os.name == "nt" and root == live,
             "CORE017_APPROVED_WINDOWS_WAREHOUSE_ONLY")
    need(root.is_dir(), "CORE017_SOURCE_NOT_FOUND")
    escrow = safe(args.escrow_root, required=False)
    results = safe(args.output_root, required=False)
    need(escrow != results and not escrow.is_relative_to(results)
         and not results.is_relative_to(escrow)
         and not escrow.is_relative_to(root) and not results.is_relative_to(root)
         and not root.is_relative_to(escrow) and not root.is_relative_to(results)
         and escrow.parent.is_dir() and results.parent.is_dir()
         and not escrow.exists() and not results.exists(),
         "CORE017_CREATE_ONLY_ISOLATED_OUTPUT_ROOTS_REQUIRED")
    registry_file = safe(root / "catalog" / "registry" /
                         ("snapshot-" + args.registry_sha256 + ".json"), required=False)
    need(registry_file.is_file() and registry_file.stat().st_size <= 1024 * 1024,
         "CORE017_EXTERNAL_REGISTRY_PIN_NOT_FOUND")
    metadata = json.loads(registry_file.read_bytes())
    need(metadata.get("snapshot_sha256") == args.registry_sha256
         and sha256(canonical({k: v for k, v in metadata.items()
                               if k != "snapshot_sha256"})).hexdigest() == args.registry_sha256,
         "CORE017_REGISTRY_METADATA_DIGEST")
    # Preserve the original source-scope restriction on the pinned snapshot.
    need(type(metadata.get("last_open_ms")) is int
         and metadata["last_open_ms"] + 60000 <= args.holdout_start_ms,
         "CORE017_SOURCE_CONTAINS_SEALED_HOLDOUT_STOP")
    need(metadata.get("source_class") == "RETROSPECTIVE_NON_PIT"
         and metadata.get("trading_authority") == "NONE"
         and metadata.get("research_eligibility") == "RETROSPECTIVE_COVERED_WINDOWS_ONLY",
         "CORE017_REGISTRY_RESEARCH_SCOPE")
    need(any(type(pair) is list and len(pair) == 2 and
             pair[0] <= args.allowed_start_ms < args.allowed_end_ms <= pair[1]
             for pair in metadata.get("covered_intervals", [])),
         "CORE017_NO_COVERED_WINDOW")
    # The bounded exporter checks the pinned generation under the writer lock
    # before reading any shard or archive bytes. It never scans the Warehouse.
    with TemporaryDirectory(prefix=".core017-", dir=escrow.parent) as staging:
        staged = Path(staging) / "native-query.json"
        source = export_day(
            HistoricalWarehouse(root, test_root=fixture_source), staged,
            registry_sha256=args.registry_sha256, begin=args.allowed_start_ms,
            end=args.allowed_end_ms, holdout_start=args.holdout_start_ms,
            rights_ref=args.rights_reference, custody_ref=args.custody_reference,
            live_access_ref=args.source_authorization_reference,
            valid_until_ms=args.valid_until_ms,
        )
        escrow.mkdir()
        target = escrow / "native-query.json"
        write_immutable(target, staged.read_bytes())
    pin = source["export_sha256"]
    query = query_export(target, expected_sha256=pin, max_end_ms=required_holdout())
    need(query["manifest_integrity_sha256"] == args.registry_sha256,
         "CORE017_EXPORT_REGISTRY_PIN")
    receipt = {
        "schema": "aql.core.017.locked-source-export.v1",
        "source_class": "RETROSPECTIVE_NON_PIT",
        "registry_sha256": args.registry_sha256,
        "export_sha256": pin,
        "query_sha256": query["query_sha256"],
        "start_ms": args.allowed_start_ms,
        "end_exclusive_ms": args.allowed_end_ms,
        "holdout_start_ms": args.holdout_start_ms,
        "source_auth_sha256": sha256(
            args.source_authorization_reference.encode()).hexdigest(),
        "custody_sha256": sha256(args.custody_reference.encode()).hexdigest(),
        "rights_sha256": sha256(args.rights_reference.encode()).hexdigest(),
        "method": "NATIVE_WAREHOUSE_WRITER_LOCK_NO_SOURCE_WRITE",
        "original_pit": "NOT_ATTESTED",
        "trading_authority": "NONE",
    }
    write_immutable(escrow / "custody.json", canonical(receipt))
    # Reuse the merged 017 intake/preflight path, not a new research engine.
    from argparse import Namespace
    intake = Namespace(
        export=target, export_sha256=pin, detached_root=None,
        registry_sha256=args.registry_sha256,
        custody_reference=args.custody_reference,
        rights_reference=args.rights_reference,
        allowed_start_ms=args.allowed_start_ms,
        allowed_end_ms=args.allowed_end_ms,
        holdout_start_ms=args.holdout_start_ms,
        valid_until_ms=args.valid_until_ms,
        output=results, preflight_only=True)
    results.mkdir()
    prepared = prepare_intake(intake)
    return {
        "status": "CORE_017_SOURCE_INTAKE_READY",
        "export_sha256": pin,
        "registry_sha256": args.registry_sha256,
        "private_intake_sha256": prepared["private_intake_sha256"],
        "source_provenance": "OWNER_HOST_NATIVE_VERIFICATION_PENDING_INDEPENDENT_AUDIT",
        "original_research_run": "NOT_STARTED",
        "trading_authority": "NONE",
        "orders": 0,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-root", required=True, type=Path)
    p.add_argument("--registry-sha256", required=True)
    p.add_argument("--source-authorization-reference", required=True)
    p.add_argument("--custody-reference", required=True)
    p.add_argument("--rights-reference", required=True)
    p.add_argument("--allowed-start-ms", type=int, required=True)
    p.add_argument("--allowed-end-ms", type=int, required=True)
    p.add_argument("--holdout-start-ms", type=int, required=True)
    p.add_argument("--valid-until-ms", type=int, required=True)
    p.add_argument("--escrow-root", type=Path, required=True)
    p.add_argument("--output-root", type=Path, required=True)
    p.add_argument("--authorize-original-read", action="store_true")
    a = p.parse_args()
    try:
        result = export_and_prepare(a)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "BLOCKED_EXACT", "reason": str(exc),
                          "original_research_run": "NOT_STARTED"}),
              file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
