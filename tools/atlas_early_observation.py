"""Bounded, explicit-input EARLY_OBSERVATION snapshot builder.

Consumes at most one history report, one optional sealed Registry snapshot,
one Daily health export, one Work-1 live report, and one previous snapshot.
It never searches directories, opens SQLite/raw archives, launches processes,
or changes source lanes. This profile is distinct from strict full-watchdog mode.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import stat
import time

if __package__:
    from tools import atlas_ops_watchdog as watchdog
else:
    import atlas_ops_watchdog as watchdog

PROFILE = "EARLY_OBSERVATION"
SCHEMA = "atlas.operator.early-observation.v1"
LANES = ("history", "daily", "live")
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 6  # One optional bounded Daily producer source report.
MAX_PRODUCER_REPORT_BYTES = 8192
MAX_TOTAL_BYTES = MAX_FILE_BYTES * 5 + MAX_PRODUCER_REPORT_BYTES
MAX_REFRESH_WALL_MS = 2_000
MAX_REFRESH_CPU_MS = 1_000
MIN_REFRESH_INTERVAL_MS = 300_000
MAX_PREVIOUS_AGE_MS = 1_800_000
MAX_SNAPSHOT_AGE_MS = 300_000
MAX_EXPECTED_WAIT_MS = 86_400_000
MAX_REPORTED_RANGES = 32
MAX_HISTORY_TERMINAL_BYTES = 512 * 1024
MAX_TERMINAL_REPORTED_RANGES = 64


def require(ok, code):
    if not ok:
        raise ValueError(code)


def safe_reason(value):
    if type(value) is str and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", value):
        return value
    return "REFUSAL_REDACTED"


def safe_enum(value, allowed):
    return value if type(value) is str and value in allowed else "UNRECOGNIZED"


DAILY_TASK_STATES = {"Ready", "Running", "Disabled", "Queued", "Unknown", "Completed"}
DAILY_RUNTIME_STATES = {"PIN_VERIFIED", "CONFIG_PIN_MISMATCH", "UNVERIFIED", "UNKNOWN",
                        "ERROR", "NOT_RUNNING", "READY"}
DAILY_CYCLE_STATES = {"WAIT_FOR_SOURCE", "RECENT_RESEARCH_RECEIPT", "COMPLETE", "FAILED",
                      "UNKNOWN", "NO_CURRENT_ENTRY"}
DAILY_FRESHNESS_STATES = {"LATEST_DUE_DAY_RECEIVED", "STALE", "UNKNOWN",
                          "WAITING_FOR_DUE_DAY", "NOT_MEASURED", "NO_CURRENT_ENTRY"}
HISTORY_REPORT_STATES = {"CONTINUING", "COMPLETE", "COMPLETE_WITH_GAPS",
                         "FULL_HISTORY_BLOCKED_EXACT_SOURCE", "WAIT_FOR_SOURCE",
                         "SOURCE_WAIT", "UNKNOWN", "FAILED", "RUNNING", "READY",
                         "PUBLISHED_SOURCE_SCAN_FINISHED_WITH_QUARANTINED_PARTITIONS"}
LIVE_REPORT_STATES = {"HELD", "HOLD", "FAILED", "WS_OPERATOR_BLOCKED",
                      "AWAITING_EXISTING_SCHEDULE", "OBSERVING_CONTINUOUS_ACCEPTANCE",
                      "OBSERVING", "HEALTHY", "STALE", "UNKNOWN"}


def _identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def read_bounded(path, max_bytes=MAX_FILE_BYTES):
    """Read one caller-pinned regular file with identity and byte bounds."""
    given = Path(path)
    require(".." not in given.parts, "PATH_TRAVERSAL_DENIED")
    target = given.absolute()
    for item in (target, *target.parents):
        if item.exists() or item.is_symlink():
            st = item.lstat()
            require(not stat.S_ISLNK(st.st_mode)
                    and not (getattr(st, "st_file_attributes", 0) & 1024),
                    "INPUT_LINK_DENIED")
    before = target.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "INPUT_FILE_REQUIRED")
    require(0 < before.st_size <= max_bytes, "INPUT_BUDGET_EXCEEDED")
    with target.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1
                and _identity(opened) == _identity(before), "INPUT_REPLACED")
        raw = stream.read(max_bytes + 1)
    after = target.lstat()
    require(len(raw) == before.st_size and len(raw) <= max_bytes
            and _identity(after) == _identity(before), "INPUT_REPLACED")
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=watchdog.unique_pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("JSON_NONFINITE")))
    require(type(value) is dict, "INPUT_OBJECT_REQUIRED")
    return value, watchdog.digest(raw), len(raw)


def _load(path, max_bytes=MAX_FILE_BYTES):
    if path is None:
        return {"doc": None, "pin": None, "bytes": 0, "reason": "INPUT_NOT_SUPPLIED",
                "attempted": False}
    try:
        doc, pin, size = read_bounded(path, max_bytes)
    except ValueError as exc:
        if str(exc) in {"INPUT_BUDGET_EXCEEDED", "INPUT_REPLACED"}:
            raise
        return {"doc": None, "pin": None, "bytes": max_bytes,
                "reason": "INPUT_UNTRUSTED", "attempted": True}
    except OSError:
        return {"doc": None, "pin": None, "bytes": max_bytes,
                "reason": "INPUT_UNAVAILABLE", "attempted": True}
    return {"doc": doc, "pin": pin, "bytes": size, "reason": None, "attempted": True}


def _safe_ranges(value, code, *, limit=MAX_REPORTED_RANGES):
    if value is None:
        return []
    require(type(value) is list and len(value) <= limit, code)
    result = []
    for pair in value:
        require(type(pair) is list and len(pair) == 2
                and all(type(x) is int and x >= 0 for x in pair)
                and pair[0] < pair[1], code)
        result.append([pair[0], pair[1]])
    return result


def _age_state(observed, now):
    if type(observed) is not int or observed < 0:
        return "UNKNOWN", "SOURCE_TIME_MISSING", None
    if observed > now:
        return "UNKNOWN", "SOURCE_TIME_IN_FUTURE", None
    age = now - observed
    if age > MAX_SNAPSHOT_AGE_MS:
        return "STALE", "SOURCE_REPORT_EXPIRED", age
    return None, None, age


def _input_meta(item, schema, observed):
    return {"present": item["doc"] is not None, "schema": schema,
            "file_sha256": item["pin"], "observed_at_ms": observed,
            "freshness_limit_ms": MAX_SNAPSHOT_AGE_MS, "reason": item["reason"]}


def _unknown(name, reason, item=None, schema=None, observed=None):
    item = item or {"doc": None, "pin": None, "reason": "INPUT_NOT_SUPPLIED"}
    return {"lane": name, "status": "UNKNOWN", "reason": reason,
            "observed_at_ms": observed, "source_schema": schema,
            "source_file_sha256": item["pin"], "freshness": "UNKNOWN",
            "age_ms": None, "progress_cursor": {}, "reported": {},
            "evidence_grade": "EARLY_OBSERVATION_UNVERIFIED"}


def _prior(snapshot, lane):
    lanes = snapshot.get("lanes", {}) if type(snapshot) is dict else {}
    value = lanes.get(lane) if type(lanes) is dict else None
    return value if type(value) is dict else None


def _history(item, registry_item, previous, now, clock_ok, expected=None, *, range_limit=MAX_REPORTED_RANGES):
    doc = item["doc"]
    if doc is None:
        return _unknown("history", item["reason"], item)
    try:
        if doc.get("lane") == "HISTORY":
            if __package__:
                from tools.atlas_producer_report_adapter import base
            else:
                from atlas_producer_report_adapter import base
            base(doc, expected, now, schema="aql.warehouse.full-history-checkpoint.v1",
                 lane="HISTORY", allow_stale=True)
            require(doc.get("full_history_verified") is False, "HISTORY_PRODUCER_SCOPE")
            require(doc.get("observed_at_ms") == doc.get("observation_ms"),
                    "HISTORY_PRODUCER_CLOCK_BINDING")
        if expected and expected.get("producer_identity"):
            require(doc.get("producer_identity") == expected["producer_identity"], "HISTORY_PRODUCER_IDENTITY_PIN")
            watchdog.sealed_hash(doc, "report_sha256", "HISTORY_PRODUCER_SEAL")
        view = watchdog.history_view(doc)
        history_identity = (watchdog.digest(watchdog.canonical({k:doc.get(k) for k in
            ("producer_identity", "code_sha256", "config_sha256", "continuation_ref")}))
            if doc.get("lane") == "HISTORY" else view.get("continuation_ref_sha256"))
        schema = doc.get("schema")
        require(schema in {"aql.warehouse.full-history-checkpoint.v1",
                           "aql.warehouse.full-history-continuation.v1"},
                "HISTORY_SCHEMA_INVALID")
        observed = next((doc.get(k) for k in
                         ("finished_ms", "observed_at_ms", "as_of_ms", "updated_at_ms")
                         if type(doc.get(k)) is int), None)
        state, reason, age = _age_state(observed, now)
        cursor = dict(view.get("counters", {}))
        history_ranges = _safe_ranges(doc.get("unresolved_gap_ranges"), "HISTORY_RANGES_INVALID", limit=range_limit)
        registry = registry_item["doc"]
        reg_view = None
        if registry is not None:
            reg_view = watchdog.registry_view(registry)
            registry_gaps = _safe_ranges(registry.get("internal_gaps"), "REGISTRY_RANGES_INVALID", limit=range_limit)
            registry_unavailable = _safe_ranges(registry.get("archive_unavailable_boundaries"),
                                                "REGISTRY_RANGES_INVALID", limit=range_limit)
            reg_age = registry.get("as_of_ms")
            rstate, _, _ = _age_state(reg_age, now)
            if rstate is not None:
                state, reason = rstate, "REGISTRY_REPORT_STALE_OR_UNTRUSTED"
            if doc.get("lane") == "HISTORY" and state is None:
                if (doc.get("registry_sha256") != reg_view["snapshot_sha256"]
                        or type(doc.get("registry_watermark")) is not int
                        or doc["registry_watermark"] != reg_view["counters"]["event_watermark"]):
                    state, reason = "UNKNOWN", "HISTORY_REGISTRY_LINK_UNPROVEN"
            cursor.update(registry_event_watermark=reg_view["counters"]["event_watermark"],
                          physical_rows=reg_view["counters"]["physical_rows"],
                          source_count=reg_view["counters"]["source_count"],
                          last_open_ms=reg_view["counters"]["last_open_ms"],
                          registry_gaps=reg_view["gaps"],
                          registry_unavailable=reg_view["unavailable"],
                          registry_conflicts=reg_view["conflicts"])
        else:
            state, reason = "UNKNOWN", "REGISTRY_REPORT_NOT_SUPPLIED"
        if state is None:
            if reg_view and (reg_view["gaps"] or reg_view["unavailable"] or reg_view["conflicts"]
                             or reg_view["counters"]["source_count"] == 0):
                state, reason = "STALE", "REGISTRY_INCOMPLETE_OR_CONFLICTED"
            elif view.get("status") == "FULL_HISTORY_BLOCKED_EXACT_SOURCE":
                state, reason = "FAILED", "HISTORY_SOURCE_OR_IMPORT_FAILURE"
            elif view.get("unresolved_gaps", 0) or view.get("obstacles", 0):
                state, reason = "STALE", "HISTORY_GAPS_OR_OBSTACLES"
            elif view.get("status") in {"WAIT_FOR_SOURCE", "SOURCE_WAIT"}:
                next_check = doc.get("next_check_ms")
                state, reason = (("EXPECTED_WAIT", "HISTORY_SOURCE_WAIT")
                                 if type(next_check) is int and now <= next_check <= now + MAX_EXPECTED_WAIT_MS
                                 else ("UNKNOWN", "HISTORY_WAIT_CADENCE_UNVERIFIED"))
            else:
                old = _prior(previous, "history")
                old_cursor = old.get("progress_cursor", {}) if old else {}
                source_identity = history_identity
                same_source = old and old.get("source_identity") == source_identity
                advanced = same_source and any(type(cursor.get(k)) is int and
                    cursor[k] > old_cursor.get(k, -1) for k in cursor if type(old_cursor.get(k)) is int)
                if advanced and clock_ok:
                    state, reason = "HEALTHY_PROGRESS", "COMMITTED_HISTORY_COUNTER_ADVANCED"
                else:
                    state, reason = "UNKNOWN", "SECOND_OBSERVATION_OR_SOURCE_LINK_REQUIRED"
        accepted_sources = []
        if registry is not None:
            accepted_sources = [{"source_zip_sha256": row["source_zip_sha256"],
                                 "source_receipt_sha256": row["source_receipt_sha256"],
                                 "rows": row["rows"]}
                                for row in registry.get("sources", [])[-4:]]
        report = {"status": safe_enum(view.get("status"), HISTORY_REPORT_STATES), "counters": cursor,
                  "unresolved_gaps": view.get("unresolved_gaps", 0),
                  "unresolved_gap_ranges": history_ranges,
                  "source_obstacles": view.get("obstacles", 0),
                  "registry_gap_ranges": registry_gaps if reg_view else [],
                  "registry_unavailable_ranges": registry_unavailable if reg_view else [],
                  "accepted_sources": accepted_sources,
                  "registry_snapshot_sha256": reg_view["snapshot_sha256"] if reg_view else None}
        return {"lane": "history", "status": state, "reason": reason,
                "observed_at_ms": observed, "source_schema": schema,
                "source_file_sha256": item["pin"], "freshness": "FRESH" if age is not None and age <= MAX_SNAPSHOT_AGE_MS else state,
                "age_ms": age, "progress_cursor": cursor,
                "source_identity": history_identity,
                "reported": report, "scope": "REPORT_ONLY_NO_PHYSICAL_REVALIDATION",
                "evidence_grade": "OWNER_SUPPLIED_SEALED_REPORT_NOT_RECONCILED"}
    except Exception:
        return _unknown("history", "HISTORY_EVIDENCE_UNTRUSTED", item,
                        doc.get("schema"), doc.get("finished_ms"))


def _verify_daily_linkage(doc, last, registry_doc, registry_view, source_day,
                           worker_receipt, source_zip, checksum):
    proof = last.get("warehouse_linkage")
    require(type(proof) is dict, "DAILY_LINKAGE_MISSING")
    watchdog.sealed_hash(proof, "linkage_sha256", "DAILY_LINKAGE_SEAL")
    require(proof.get("schema") == "aql.daily.warehouse-linkage.v1"
            and proof.get("status") == "VERIFIED"
            and proof.get("trust_scope") == "OWNER_SUPPLIED_PRODUCER_LINKAGE_REPORT_ONLY"
            and proof.get("observed_at_ms") == doc.get("observed_at_ms")
            and type(proof.get("producer_code_sha256")) is str
            and watchdog.HEX64.fullmatch(proof["producer_code_sha256"])
            and type(proof.get("config_sha256")) is str
            and watchdog.HEX64.fullmatch(proof["config_sha256"]),
            "DAILY_LINKAGE_CONTRACT")
    expected_day = proof.get("source_day_ms")
    expected_key = proof.get("source_key")
    expected_archive = (f"BTCUSDT-1m-{datetime.fromtimestamp(source_day / 1000, timezone.utc):%Y-%m-%d}.zip"
                        if type(source_day) is int else None)
    require(expected_day == source_day and expected_key == expected_archive
            and proof.get("worker_receipt_sha256") == worker_receipt
            and proof.get("source_zip_sha256") == source_zip
            and proof.get("checksum_sha256") == checksum,
            "DAILY_LINKAGE_DAILY_BINDING")
    source_receipt = proof.get("source_receipt")
    require(type(source_receipt) is dict, "DAILY_SOURCE_RECEIPT_MISSING")
    watchdog.sealed_hash(source_receipt, "receipt_sha256", "DAILY_SOURCE_RECEIPT_SEAL")
    require(source_receipt.get("publisher_integrity") == "ZIP_CHECKSUM_MATCH"
            and source_receipt.get("key") == expected_key
            and source_receipt.get("source_zip_sha256") == source_zip
            and source_receipt.get("checksum_sha256") == checksum,
            "DAILY_SOURCE_RECEIPT_BINDING")
    import_receipt = proof.get("import_receipt")
    require(type(import_receipt) is dict, "DAILY_IMPORT_RECEIPT_MISSING")
    watchdog.sealed_hash(import_receipt, "import_receipt_sha256", "DAILY_IMPORT_RECEIPT_SEAL")
    require(import_receipt.get("status") == "ARCHIVE_IMPORTED"
            and import_receipt.get("key") == expected_key
            and import_receipt.get("source_sha256") == source_zip
            and import_receipt.get("source_receipt_sha256") == source_receipt["receipt_sha256"],
            "DAILY_IMPORT_RECEIPT_BINDING")
    require(proof.get("registry_snapshot_sha256") == registry_view["snapshot_sha256"]
            and type(proof.get("registry_event_watermark")) is int
            and proof["registry_event_watermark"] == registry_view["counters"]["event_watermark"],
            "DAILY_REGISTRY_SNAPSHOT_BINDING")
    match = next((row for row in registry_doc["sources"]
                  if row.get("source_zip_sha256") == source_zip
                  and row.get("source_receipt_sha256") == source_receipt["receipt_sha256"]
                  and row.get("key") == expected_key), None)
    require(match is not None, "DAILY_REGISTRY_APPEND_NOT_VERIFIED")
    return {
        "source_day_ms": source_day,
        "source_key": expected_key,
        "worker_receipt_sha256": worker_receipt,
        "source_zip_sha256": source_zip,
        "checksum_sha256": checksum,
        "source_receipt_sha256": source_receipt["receipt_sha256"],
        "import_receipt_sha256": import_receipt["import_receipt_sha256"],
        "registry_snapshot_sha256": registry_view["snapshot_sha256"],
        "registry_event_watermark": registry_view["counters"]["event_watermark"],
        "trust_scope": "OWNER_SUPPLIED_PRODUCER_LINKAGE_REPORT_ONLY",
    }


def _daily_worker(item, registry_item, now):
    doc = item["doc"]
    if doc is None:
        return _unknown("daily", item["reason"], item)
    observed = doc.get("observed_at_ms")
    try:
        require(doc.get("schema") == "aql.recurring-runtime.health.v1"
                and doc.get("source_cadence") == "DAILY_UTC"
                and doc.get("trading_authority") == "NONE"
                and doc.get("current_entry") == "NO_CURRENT_ENTRY", "DAILY_SCHEMA_INVALID")
        state, reason, age = _age_state(observed, now)
        last = doc.get("last_success") if type(doc.get("last_success")) is dict else {}
        failure = doc.get("last_failure")
        failure_reason = "DAILY_FAILURE_REASON_REPORTED" if failure is not None else None
        receipt = last.get("daily_worker_receipt_sha256")
        if receipt is not None:
            require(watchdog.HEX64.fullmatch(receipt) is not None, "DAILY_RECEIPT_PIN_INVALID")
        registry_link = None
        if doc.get("task_state") == "Disabled" or doc.get("scheduler_state") == "Disabled":
            state, reason = "FAILED", "DAILY_SCHEDULER_DISABLED"
        elif doc.get("runtime_state") in {"CONFIG_PIN_MISMATCH", "ERROR"}:
            state, reason = "FAILED", "DAILY_RUNTIME_PIN_OR_EXECUTION_FAILURE"
        elif failure is not None:
            state, reason = "FAILED", "DAILY_WORKER_FAILURE_REPORTED"
        elif doc.get("source_freshness") == "STALE":
            state, reason = "STALE", "DAILY_SOURCE_REPORTED_STALE"
        if state is None and doc.get("cycle_evidence") == "WAIT_FOR_SOURCE":
            next_check = doc.get("next_check_ms")
            state, reason = (("EXPECTED_WAIT", "DAILY_SOURCE_WAIT")
                             if type(next_check) is int and now <= next_check <= now + MAX_EXPECTED_WAIT_MS
                             else ("UNKNOWN", "DAILY_WAIT_CADENCE_UNVERIFIED"))
        if state is None:
            worker_receipt = last.get("daily_worker_receipt_sha256")
            source_zip = last.get("source_zip_sha256")
            checksum = last.get("checksum_sha256")
            source_day = last.get("source_day_ms")
            receipts = last.get("receipts")
            evidence_ok = (
                last.get("status") == "COMPLETE" and type(last.get("exit_code")) is int and last.get("exit_code") == 0
                and last.get("daily_source_evidence_status") == "VERIFIED"
                and type(worker_receipt) is str and watchdog.HEX64.fullmatch(worker_receipt)
                and type(source_zip) is str and watchdog.HEX64.fullmatch(source_zip)
                and type(checksum) is str and watchdog.HEX64.fullmatch(checksum)
                and type(source_day) is int and source_day > 0 and source_day % 86_400_000 == 0
                and type(observed) is int and source_day + 86_400_000 <= observed
                and type(receipts) is list and len(receipts) == 1 and receipts[0] == worker_receipt)
            if not evidence_ok:
                state, reason = "UNKNOWN", "DAILY_SOURCE_EVIDENCE_UNVERIFIED"
            else:
                source_age_for_gate = observed - source_day if type(observed) is int and type(source_day) is int and 0 <= source_day <= observed else None
                freshness_limit = doc.get("freshness_limit_ms")
                if (source_age_for_gate is None or type(freshness_limit) is not int
                        or not 0 < freshness_limit <= 7 * 86_400_000):
                    state, reason = "UNKNOWN", "DAILY_SOURCE_FRESHNESS_LIMIT_UNVERIFIED"
                elif source_age_for_gate > freshness_limit:
                    state, reason = "STALE", "DAILY_SOURCE_DATA_STALE"
                elif registry_item["doc"] is None:
                    state, reason = "UNKNOWN", "DAILY_REGISTRY_REPORT_NOT_SUPPLIED"
                else:
                    registry_doc = registry_item["doc"]
                    registry_view = watchdog.registry_view(registry_doc)
                    registry_state, _, _ = _age_state(registry_doc.get("as_of_ms"), now)
                    if registry_state is not None:
                        state, reason = registry_state, "DAILY_REGISTRY_REPORT_STALE_OR_UNTRUSTED"
                    else:
                        try:
                            registry_link = _verify_daily_linkage(
                                doc, last, registry_doc, registry_view, source_day,
                                worker_receipt, source_zip, checksum)
                            state, reason = "HEALTHY_PROGRESS", "DAILY_SOURCE_RECEIPT_LINKED_TO_REGISTRY"
                        except ValueError as exc:
                            state, reason = "UNKNOWN", safe_reason(str(exc))
        source_day = last.get("source_day_ms")
        source_age = observed - source_day if type(observed) is int and type(source_day) is int and 0 <= source_day <= observed else None
        return {"lane": "daily", "status": state, "reason": reason,
                "observed_at_ms": observed, "source_schema": doc["schema"],
                "source_file_sha256": item["pin"], "freshness": "FRESH" if age is not None and age <= MAX_SNAPSHOT_AGE_MS else state,
                "age_ms": age, "progress_cursor": {
                    "source_day_ms": registry_link["source_day_ms"] if registry_link else None,
                    "registry_event_watermark": registry_link["registry_event_watermark"] if registry_link else None,
                    "worker_receipt_sha256": registry_link["worker_receipt_sha256"] if registry_link else None},
                "source_identity": registry_link,
                "reported": {"task_state": safe_enum(doc.get("task_state"), DAILY_TASK_STATES),
                    "scheduler_state": safe_enum(doc.get("scheduler_state"), DAILY_TASK_STATES),
                    "runtime_state": safe_enum(doc.get("runtime_state"), DAILY_RUNTIME_STATES),
                    "cycle_evidence": safe_enum(doc.get("cycle_evidence"), DAILY_CYCLE_STATES),
                    "source_freshness": safe_enum(doc.get("source_freshness"), DAILY_FRESHNESS_STATES),
                    "last_success_source_day_ms": (source_day
                        if type(source_day) is int and source_day >= 0 else None),
                    "source_age_ms": source_age,
                    "source_data_freshness": (
                        "UNKNOWN" if source_age is None or type(doc.get("freshness_limit_ms")) is not int
                        else "STALE" if source_age > doc["freshness_limit_ms"] else "FRESH"),
                    "source_freshness_limit_ms": (
                        doc.get("freshness_limit_ms") if type(doc.get("freshness_limit_ms")) is int else None),
                    "worker_receipt_sha256": receipt,
                    "registry_link": registry_link,
                    "last_failure_reported": failure is not None,
                    "last_failure_reason": failure_reason},
                "scope": "DAILY_WORKER_SOURCE_RECEIPT_REGISTRY_LINK_VERIFIED" if registry_link else "DAILY_IMPORT_REGISTRY_LINK_UNVERIFIED",
                "evidence_grade": "OWNER_SUPPLIED_DAILY_REPORT_REGISTRY_LINK_VERIFIED" if registry_link else "OWNER_SUPPLIED_DAILY_WORKER_REPORT_IMPORT_UNVERIFIED"}
    except Exception:
        return _unknown("daily", "DAILY_EVIDENCE_UNTRUSTED", item, doc.get("schema"), observed)

def _daily(item, registry_item, now, *, source_item=None, expected=None, previous=None):
    result = _daily_worker(item, registry_item, now)
    if source_item is None or not source_item.get("attempted"):
        return result
    try:
        if __package__:
            from tools.atlas_producer_report_adapter import daily_source
        else:
            from atlas_producer_report_adapter import daily_source
        require(source_item["bytes"] <= MAX_PRODUCER_REPORT_BYTES, "DAILY_PRODUCER_REPORT_BOUND")
        proof = daily_source(source_item["doc"], registry_item["doc"], expected, now)
        proof["report_file_sha256"] = source_item["pin"]
        old = _prior(previous, "daily")
        old_proof = old.get("reported", {}).get("producer_source", {}) if old else {}
        old_sequence = old_proof.get("sequence")
        if type(old_sequence) is int:
            require(proof["sequence"] >= old_sequence, "DAILY_PRODUCER_SEQUENCE_REGRESSION")
            if proof["sequence"] == old_sequence:
                require(proof["report_file_sha256"] == old_proof.get("report_file_sha256"),
                        "DAILY_PRODUCER_REPLAY_CONFLICT")
        result.setdefault("reported", {})["producer_source"] = proof
        result["reported"]["source_link_verified"] = True
        # A source report is not worker health. Only the existing separate worker
        # report can demonstrate its own successful receipt for this exact tuple.
        doc = item.get("doc") or {}
        last = doc.get("last_success") or {}
        worker_pin = last.get("daily_worker_receipt_sha256")
        linked = (proof.get("evidence_kind") != "COMMITTED_EVIDENCE_REVALIDATION"
                  and result["status"] not in {"FAILED", "HELD", "STALE"}
                  and doc.get("schema") == "aql.recurring-runtime.health.v1"
                  and doc.get("runtime_state") == "PIN_VERIFIED"
                  and doc.get("task_state") in {"Ready", "Running", "Completed"}
                  and doc.get("last_failure") is None
                  and _age_state(doc.get("observed_at_ms"), now)[0] is None
                  and last.get("status") == "COMPLETE"
                  and type(last.get("exit_code")) is int and last["exit_code"] == 0
                  and last.get("daily_source_evidence_status") == "VERIFIED"
                  and type(worker_pin) is str and watchdog.HEX64.fullmatch(worker_pin)
                  and last.get("receipts") == [worker_pin]
                  and last.get("source_day_ms") == proof["source_day_ms"]
                  and last.get("source_zip_sha256") == proof["source_zip_sha256"]
                  and last.get("checksum_sha256") == proof["checksum_sha256"]
                  and type(doc.get("freshness_limit_ms")) is int
                  and 0 < doc["freshness_limit_ms"] <= 7 * 86_400_000
                  and now - proof["source_day_ms"] <= doc["freshness_limit_ms"])
        if linked:
            result.update(status="HEALTHY_PROGRESS", reason="DAILY_PINNED_PRODUCER_AND_WORKER_LINKED",
                          scope="PINNED_PRODUCER_AND_SEPARATE_WORKER_REPORT_ONLY",
                          source_identity=proof)
        elif result["status"] not in {"FAILED", "HELD", "STALE"}:
            result.update(status="UNKNOWN", reason="DAILY_PRODUCER_LINK_WORKER_UNPROVEN")
    except Exception as exc:
        result.setdefault("reported", {})["source_link_verified"] = False
        if result["status"] not in {"FAILED", "HELD", "STALE"}:
            result.update(status="UNKNOWN", reason=safe_reason(str(exc)))
    return result


def _live_producer(item, previous, now, clock_ok, expected):
    doc = item["doc"]
    try:
        if __package__:
            from tools.atlas_producer_report_adapter import realtime
        else:
            from atlas_producer_report_adapter import realtime
        require(item["bytes"] <= MAX_PRODUCER_REPORT_BYTES, "REALTIME_PRODUCER_REPORT_BOUND")
        view = realtime(doc, expected, now)
        old = _prior(previous, "live")
        identity = {k: view[k] for k in ("run_id", "producer_id", "code_sha256", "config_sha256", "source_id")}
        same = old and old.get("source_identity") == identity
        prior = old.get("progress_cursor", {}) if same else {}
        if same:
            require(view["sequence"] >= prior.get("sequence", -1)
                    and view["committed_final_bars_this_run"] >= prior.get("verified_receipts", 0),
                    "REALTIME_PRODUCER_PROGRESS_REGRESSION")
            if view["sequence"] == prior.get("sequence"):
                require(item["pin"] == old.get("source_file_sha256"), "REALTIME_PRODUCER_REPLAY_CONFLICT")
        committed = view["last_committed_ms"]
        fresh = type(committed) is int and now - committed <= 960_000
        advanced = (same and type(committed) is int
                    and type(prior.get("last_committed_ms")) is int
                    and committed > prior["last_committed_ms"]
                    and view["committed_final_bars_this_run"] > prior.get("verified_receipts", 0))
        if view["status"] == "HELD" or view["hold_reason_present"]:
            state, reason = "HELD", "LIVE_EXPLICIT_HOLD"
        elif view["status"] == "STOPPED" or view["run_stopped"]:
            state, reason = "UNKNOWN", "REALTIME_PRODUCER_STOPPED"
        elif now - view["observation_ms"] > MAX_SNAPSHOT_AGE_MS:
            state, reason = "STALE", "SOURCE_REPORT_EXPIRED"
        elif committed is not None and not fresh:
            state, reason = "STALE", "LIVE_LAST_RECEIPT_STALE"
        elif advanced and clock_ok:
            state, reason = "HEALTHY_PROGRESS", "LIVE_COMMITTED_RECEIPT_ADVANCED"
        else:
            state, reason = "UNKNOWN", "SECOND_OBSERVATION_OR_SESSION_LINK_REQUIRED"
        return dict(lane="live", status=state, reason=reason, observed_at_ms=view["observation_ms"],
                    source_schema=doc["schema"], source_file_sha256=item["pin"],
                    freshness="FRESH" if now-view["observation_ms"] <= MAX_SNAPSHOT_AGE_MS else "STALE",
                    age_ms=now-view["observation_ms"], source_identity=identity,
                    progress_cursor=dict(sequence=view["sequence"], verified_receipts=view["committed_final_bars_this_run"],
                        last_committed_ms=committed, last_receipt_sha256=view["last_receipt_sha256"]),
                    reported=dict(source_class="FORWARD_UNQUALIFIED", status="HELD" if state=="HELD" else "OBSERVING",
                        verified_receipts=view["committed_final_bars_this_run"], last_committed_ms=committed,
                        last_receipt_fresh=fresh, missing_ranges=0, missing_open_ranges=[],
                        gap_status="UNKNOWN_NOT_RESCANNED", gaps_detected_this_run=view["gaps_detected_this_run"],
                        operational_24h_accepted=False, pit_oos="NOT_ATTESTED",
                        hold_reason="LIVE_HOLD_REASON_REPORTED" if view["hold_reason_present"] else None),
                    scope="COMMITTED_MEMORY_PRODUCER_REPORT_ONLY", evidence_grade="PINNED_PRODUCER_REPORT_NOT_HOST_ATTESTED")
    except Exception as exc:
        return _unknown("live", safe_reason(str(exc)), item, doc.get("schema"), doc.get("observation_ms"))


def _live(item, previous, now, clock_ok, expected=None):
    doc = item["doc"]
    if doc is None:
        return _unknown("live", item["reason"], item)
    if doc.get("schema") == "aql.realtime.producer-bounded-report.v1":
        return _live_producer(item, previous, now, clock_ok, expected)
    try:
        view = watchdog.live_view(doc)
        observed = doc.get("as_of_ms")
        state, reason, age = _age_state(observed, now)
        config = doc.get("config_sha256")
        policy = doc.get("policy_sha256")
        identity = ({"config_sha256": config, "policy_sha256": policy}
                    if watchdog.HEX64.fullmatch(config or "") and watchdog.HEX64.fullmatch(policy or "")
                    else None)
        missing_ranges = _safe_ranges(doc.get("missing_open_ranges"), "LIVE_RANGES_INVALID")
        cursor = {"last_committed_ms": view.get("last_committed_ms"),
                  "verified_receipts": view.get("verified_receipts"),
                  "last_receipt_sha256": view.get("last_receipt_sha256")}
        if state is None and (doc.get("hold_reason") or doc.get("status") in {"HELD", "HOLD"}):
            state, reason = "HELD", "LIVE_EXPLICIT_HOLD"
        if state is None and doc.get("status") in {"FAILED", "WS_OPERATOR_BLOCKED"}:
            state, reason = "FAILED", "LIVE_REPORT_FAILURE"
        if state is None and view.get("last_receipt_fresh") is False:
            state, reason = "STALE", "LIVE_LAST_RECEIPT_STALE"
        if state is None and doc.get("status") == "AWAITING_EXISTING_SCHEDULE":
            next_check = doc.get("next_check_ms")
            state, reason = (("EXPECTED_WAIT", "LIVE_EXISTING_SCHEDULE_WAIT")
                             if type(next_check) is int and now <= next_check <= now + MAX_EXPECTED_WAIT_MS
                             else ("UNKNOWN", "LIVE_WAIT_CADENCE_UNVERIFIED"))
        if state is None:
            old = _prior(previous, "live")
            old_cursor = old.get("progress_cursor", {}) if old else {}
            same_source = old and identity is not None and old.get("source_identity") == identity
            advanced = (same_source and type(cursor["last_committed_ms"]) is int
                        and type(old_cursor.get("last_committed_ms")) is int
                        and cursor["last_committed_ms"] > old_cursor["last_committed_ms"]
                        and cursor["verified_receipts"] >= old_cursor.get("verified_receipts", 0)
                        and cursor["last_receipt_sha256"] != old_cursor.get("last_receipt_sha256"))
            if advanced and clock_ok:
                state, reason = "HEALTHY_PROGRESS", "LIVE_COMMITTED_RECEIPT_ADVANCED"
            else:
                state, reason = "UNKNOWN", "SECOND_OBSERVATION_OR_SESSION_LINK_REQUIRED"
        return {"lane": "live", "status": state, "reason": reason,
                "observed_at_ms": observed, "source_schema": doc["schema"],
                "source_file_sha256": item["pin"], "freshness": "FRESH" if age is not None and age <= MAX_SNAPSHOT_AGE_MS else state,
                "age_ms": age, "progress_cursor": cursor,
                "source_identity": identity,
                "reported": {"source_class": "LIVE_CAPTURE", "status": safe_enum(doc.get("status"), LIVE_REPORT_STATES),
                    "verified_receipts": view.get("verified_receipts"),
                    "last_committed_ms": view.get("last_committed_ms"),
                    "last_receipt_fresh": view.get("last_receipt_fresh"),
                    "missing_ranges": view.get("missing_ranges"),
                    "missing_open_ranges": missing_ranges,
                    "real_fault_events": doc.get("real_fault_events") if type(doc.get("real_fault_events")) is int else None,
                    "confirmed_rollovers": doc.get("confirmed_rollovers") if type(doc.get("confirmed_rollovers")) is int else None,
                    "acceptance_ready": doc.get("acceptance_ready") if type(doc.get("acceptance_ready")) is bool else None,
                    "source_identity": identity,
                    "hold_reason": "LIVE_HOLD_REASON_REPORTED" if doc.get("hold_reason") else None},
                "scope": "WORK1_HANDOFF_REPORT_ONLY",
                "evidence_grade": "OWNER_SUPPLIED_LIVE_REPORT_NOT_HOST_ATTESTED"}
    except Exception:
        return _unknown("live", "LIVE_EVIDENCE_UNTRUSTED", item, doc.get("schema"), doc.get("as_of_ms"))


def _overall(lanes):
    states = {lane["status"] for lane in lanes.values()}
    if "FAILED" in states:
        return "FAILED"
    if "HELD" in states:
        return "HELD"
    if "STALE" in states:
        return "STALE"
    if "UNKNOWN" in states:
        return "UNKNOWN"
    if "HEALTHY_PROGRESS" in states:
        return "HEALTHY_PROGRESS"
    return "EXPECTED_WAIT"


def build(paths, *, now_ms, monotonic_ns, boot_id, clock_uncertainty_ms,
          previous=None, started_ns=None, cpu_started_ns=None, producer_pins=None,
          history_terminal_sha256=None):
    started_ns = started_ns if started_ns is not None else time.perf_counter_ns()
    cpu_started_ns = cpu_started_ns if cpu_started_ns is not None else time.process_time_ns()
    terminal = history_terminal_sha256 is not None
    require(not terminal or (type(history_terminal_sha256) is str
            and watchdog.HEX64.fullmatch(history_terminal_sha256)), 'HISTORY_TERMINAL_PIN_REQUIRED')
    loaded = {name: _load(paths.get(name), MAX_HISTORY_TERMINAL_BYTES if name == 'history' and terminal
                        else MAX_PRODUCER_REPORT_BYTES if name == "daily_source" else MAX_FILE_BYTES)
              for name in ("history", "registry", "daily", "daily_source", "live")}
    if terminal:
        item = loaded['history']
        require(item['pin'] == history_terminal_sha256 and item['doc'] is not None,
                'HISTORY_TERMINAL_PIN_MISMATCH')
        require(item['doc'].get('schema') == 'aql.warehouse.full-history-continuation.v1'
                and item['doc'].get('source_class') == 'RETROSPECTIVE_NON_PIT'
                and item['doc'].get('full_history_verified') is False
                and item['doc'].get('trading_authority') == 'NONE', 'HISTORY_TERMINAL_SCOPE')
    prev_item = _load(paths.get("previous")) if paths.get("previous") is not None else None
    total = sum(item["bytes"] for item in loaded.values())
    if prev_item:
        total += prev_item["bytes"]
    count = sum(item.get("attempted", item["doc"] is not None) for item in loaded.values()) + bool(prev_item and prev_item.get("attempted", True))
    require(count <= MAX_FILES and total <= MAX_TOTAL_BYTES, "INPUT_BUDGET_EXCEEDED")
    candidate = previous if previous is not None else (prev_item["doc"] if prev_item else None)
    if candidate is not None:
        try:
            watchdog.sealed_hash(candidate, "sha256", "PREVIOUS_SEAL_INVALID")
            require(candidate.get("schema") == SCHEMA and candidate.get("profile") == PROFILE,
                    "PREVIOUS_SCHEMA_INVALID")
            require(candidate.get("host_boot_id") == boot_id
                    and type(candidate.get("observed_monotonic_ns")) is int
                    and monotonic_ns >= candidate["observed_monotonic_ns"],
                    "PREVIOUS_CLOCK_INVALID")
            age = now_ms - candidate.get("observed_at_ms", now_ms + 1)
            require(age >= MIN_REFRESH_INTERVAL_MS, "REFRESH_INTERVAL_NOT_ELAPSED")
            previous = candidate if age <= MAX_PREVIOUS_AGE_MS else None
        except ValueError as exc:
            if str(exc) == "REFRESH_INTERVAL_NOT_ELAPSED":
                raise
            previous = None
        except Exception:
            previous = None
    clock_ok = type(clock_uncertainty_ms) is int and 0 <= clock_uncertainty_ms <= 5_000
    lanes = {
        "history": _history(loaded["history"], loaded["registry"], previous, now_ms, clock_ok,
                             expected=(producer_pins or {}).get("history"),
                             range_limit=MAX_TERMINAL_REPORTED_RANGES if terminal else MAX_REPORTED_RANGES),
        "daily": _daily(loaded["daily"], loaded["registry"], now_ms,
                         source_item=loaded["daily_source"], previous=previous,
                         expected=(producer_pins or {}).get("daily")),
        "live": _live(loaded["live"], previous, now_ms, clock_ok,
                       expected=(producer_pins or {}).get("live")),
    }
    # An untrusted wall clock cannot establish fresh progress or schedule waits.
    if not clock_ok:
        for lane in lanes.values():
            if lane["status"] in {"HEALTHY_PROGRESS", "EXPECTED_WAIT"}:
                lane.update(status="UNKNOWN", reason="CLOCK_QUALITY_UNVERIFIED")
    elapsed_ms = (time.perf_counter_ns() - started_ns) // 1_000_000
    cpu_ms = (time.process_time_ns() - cpu_started_ns) // 1_000_000
    require(elapsed_ms <= MAX_REFRESH_WALL_MS and cpu_ms <= MAX_REFRESH_CPU_MS,
            "REFRESH_RESOURCE_BUDGET_EXCEEDED")
    body = {"schema": SCHEMA, "profile": PROFILE, "version": 1,
        "observed_at_ms": now_ms, "observed_monotonic_ns": monotonic_ns,
        "host_boot_id": boot_id, "clock_uncertainty_ms": clock_uncertainty_ms,
        "state": _overall(lanes), "lanes": lanes,
        "inputs": {name: {"present": item["doc"] is not None,
                          "file_sha256": item["pin"], "bytes": item["bytes"],
                          "reason": item["reason"]}
                   for name, item in loaded.items()},
        "limits": {"max_explicit_files": MAX_FILES, "max_file_bytes": MAX_FILE_BYTES,
                   "history_terminal_max_bytes": MAX_HISTORY_TERMINAL_BYTES if terminal else None,
                   "history_range_limit": MAX_TERMINAL_REPORTED_RANGES if terminal else MAX_REPORTED_RANGES,
                   "max_total_bytes": MAX_TOTAL_BYTES, "max_refresh_wall_ms": MAX_REFRESH_WALL_MS,
                   "max_refresh_cpu_ms": MAX_REFRESH_CPU_MS,
                   "minimum_refresh_interval_ms": MIN_REFRESH_INTERVAL_MS},
        "measurements": {"input_files": count, "input_bytes": total,
                         "refresh_wall_ms": elapsed_ms, "refresh_cpu_ms": cpu_ms},
        "source_paths_exposed": False, "raw_market_payload_included": False,
        "network_calls": 0, "source_mutations": 0, "trading_authority": "NONE"}
    return {**body, "sha256": watchdog.digest(watchdog.canonical(body))}


def checked_root(path, code):
    given = Path(path)
    require(".." not in given.parts, code)
    target = given.absolute()
    for item in (target, *target.parents):
        if item.exists() or item.is_symlink():
            st = item.lstat()
            require(not stat.S_ISLNK(st.st_mode)
                    and not (getattr(st, "st_file_attributes", 0) & 1024), code)
    require(target.is_dir(), code)
    return target.resolve(strict=True)


def require_direct_child(path, root, code):
    given = Path(path)
    require(".." not in given.parts, code)
    target = given.absolute()
    require(target.parent.resolve(strict=True) == root, code)
    return target


def publish(path, snapshot):
    given = Path(path)
    require(".." not in given.parts, "OUTPUT_PATH_TRAVERSAL")
    target = given.absolute()
    for item in (target, *target.parents):
        if item.exists() or item.is_symlink():
            st = item.lstat()
            require(not stat.S_ISLNK(st.st_mode)
                    and not (getattr(st, "st_file_attributes", 0) & 1024),
                    "OUTPUT_PATH_LINK_DENIED")
    require(target.parent.is_dir() and not target.exists(), "OUTPUT_CREATE_ONLY_PATH_REQUIRED")
    raw = watchdog.canonical(snapshot)
    require(len(raw) <= MAX_FILE_BYTES, "OUTPUT_BUDGET_EXCEEDED")
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            target.unlink()
        except OSError:
            pass
        raise
    return watchdog.digest(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for lane in LANES:
        parser.add_argument("--" + lane, type=Path, help="One explicit sanitized report file; never a directory.")
    parser.add_argument("--registry", type=Path, help="One existing sealed Registry snapshot; no revalidation scan.")
    parser.add_argument("--daily-source", type=Path, help="Optional separate native bounded Daily source report; at most 8KiB.")
    parser.add_argument("--history-code-sha256")
    parser.add_argument("--history-config-sha256")
    parser.add_argument("--live-code-sha256")
    parser.add_argument("--live-config-sha256")
    parser.add_argument("--daily-source-code-sha256")
    parser.add_argument("--daily-source-config-sha256")
    parser.add_argument("--previous", type=Path, help="One prior early snapshot for bounded two-observation comparison.")
    parser.add_argument("--approved-input-root", required=True, type=Path,
                        help="Existing isolated directory containing only approved sanitized reports.")
    parser.add_argument("--approved-output-root", required=True, type=Path,
                        help="Existing separate directory approved for create-only pilot snapshots.")
    parser.add_argument("--output", required=True, type=Path, help="New file directly inside approved output root.")
    parser.add_argument("--clock-uncertainty-ms", type=int)
    args = parser.parse_args()
    input_root = checked_root(args.approved_input_root, "APPROVED_INPUT_ROOT_REQUIRED")
    output_root = checked_root(args.approved_output_root, "APPROVED_OUTPUT_ROOT_REQUIRED")
    require(input_root != output_root and input_root not in output_root.parents
            and output_root not in input_root.parents, "APPROVED_ROOTS_MUST_BE_SEPARATE")
    paths = {name: getattr(args, name) for name in (*LANES, "registry", "daily_source")}
    paths = {name: require_direct_child(path, input_root, "INPUT_OUTSIDE_APPROVED_ROOT")
             if path is not None else None for name, path in paths.items()}
    paths["previous"] = (require_direct_child(args.previous, output_root, "PREVIOUS_OUTSIDE_APPROVED_OUTPUT_ROOT")
                         if args.previous is not None else None)
    output_path = require_direct_child(args.output, output_root, "OUTPUT_OUTSIDE_APPROVED_ROOT")
    now_ms = time.time_ns() // 1_000_000
    mono = time.monotonic_ns()
    result = build(paths, now_ms=now_ms, monotonic_ns=mono,
                   boot_id=watchdog.host_boot_id(),
                   clock_uncertainty_ms=args.clock_uncertainty_ms,
                   producer_pins={"history": {"code_sha256": args.history_code_sha256,
                                              "config_sha256": args.history_config_sha256},
                                  "daily": {"code_sha256": args.daily_source_code_sha256,
                                            "config_sha256": args.daily_source_config_sha256},
                                  "live": {"code_sha256": args.live_code_sha256,
                                           "config_sha256": args.live_config_sha256}})
    pin = publish(output_path, result)
    print(json.dumps({"result": "EARLY_OBSERVATION_SNAPSHOT_CREATED",
                      "profile": PROFILE, "snapshot_sha256": result["sha256"],
                      "file_sha256": pin, "status": result["state"],
                      "measurements": result["measurements"]}, sort_keys=True))


if __name__ == "__main__":
    main()
