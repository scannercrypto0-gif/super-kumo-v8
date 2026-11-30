"""Real native Factory/Lab + additive Secretary WAIT receiver, with distinct generated and owner-host scopes.

The pinned historical H receiver cannot accept FORWARD_UNQUALIFIED. This module
therefore does NOT forge a historical query, Core #245/#253 receipt, or ACK.
It reuses the pinned Factory immutable package store and actual Lab function,
with a complete causal Scanner census and unknown future outcomes. The native
Secretary interface is explicitly additive and WAIT-only. Owner-host reads
require an independently supplied pin to a bounded source authorization.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import file_digest
import importlib.util
import inspect
import json
from pathlib import Path
import sqlite3
import stat
import tempfile

from tools.realtime_market_feed import forward_research as fr

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "aql.factory.forward-native-research-package.v1"


def _safe_generated_path(path, *, generated=True):
    p = Path(path).absolute()
    if generated:
        fr._need(fr._is_under(p, tempfile.gettempdir()), "NATIVE_GENERATED_OUTPUT_OUTSIDE_TEMP")
    for part in (p, *p.parents):
        if part.exists() or part.is_symlink():
            fr._need(not part.is_symlink() and (not part.is_file() or part.lstat().st_nlink == 1) and not (getattr(part.lstat(), "st_file_attributes", 0) & 0x400),
                     "NATIVE_OUTPUT_LINK_DENIED")
    return p


def _safe_generated_database(path, *, generated=True):
    """Validate every SQLite-owned path before any library opens the database."""
    database = _safe_generated_path(path, generated=generated)
    for candidate in (database, *(Path(str(database) + suffix)
                                 for suffix in ("-wal", "-shm", "-journal"))):
        _safe_generated_path(candidate, generated=generated)
        if candidate.exists():
            fr._need(stat.S_ISREG(candidate.lstat().st_mode), "NATIVE_DATABASE_FILE_TYPE_DENIED")
    return database


def _apis(baseline_root, dependency_root):
    kernel = fr._load_kernel(baseline_root, dependency_root)
    from research_wp_r0.aql_factory_e_research_results_store_v1 import migrate_store_v2
    from research_wp_r0.aql_factory_h_research_package_v1 import _store_package, TABLE
    from research_wp_r0.aql_factory_h_scientific_lab_v1 import evaluate_immutable_ledger
    from research_wp_r0.aql_core_backbone_local_v1 import _connect
    manifest = {item["path"]: item["sha256"] for item in kernel["plan"]["dependency_files"]}
    for function, name in ((migrate_store_v2, "factory/research_wp_r0/aql_factory_e_research_results_store_v1.py"),
                           (_store_package, "factory/research_wp_r0/aql_factory_h_research_package_v1.py"),
                           (evaluate_immutable_ledger, "factory/research_wp_r0/aql_factory_h_scientific_lab_v1.py"),
                           (_connect, "core/research_wp_r0/aql_core_backbone_local_v1.py")):
        actual = Path(inspect.getfile(function)).resolve()
        expected = (Path(dependency_root) / name).resolve()
        fr._need(actual == expected and fr._sha_bytes(actual.read_bytes()) == manifest[name],
                 "NATIVE_CONSUMER_IMPORT_PIN_MISMATCH")
    secretary_path = ROOT / "src/aql/research_forward_secretary.py"
    spec = importlib.util.spec_from_file_location("_aql_additive_forward_secretary", secretary_path)
    secretary = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(secretary)
    return migrate_store_v2, _store_package, TABLE, evaluate_immutable_ledger, secretary


def _validate_census(receipt):
    window, decision, source = receipt["window"], receipt["decision"], receipt["source"]
    n, start, end = window["bar_count"], window["start_ms"], window["end_exclusive_ms"]
    fr._need(type(n) is int and 8 <= n <= 672 and type(start) is int and start % fr.STEP_MS == 0 and
             end == start + n * fr.STEP_MS, "NATIVE_CENSUS_RANGE")
    rows = decision["state_by_slot"]
    fr._need(type(rows) is list and len(rows) == n and all(
        type(row) is dict and set(row) == {"close_ms", "state"} and
        row["close_ms"] == start + (i + 1) * fr.STEP_MS - 1 and
        row["state"] in {"UNKNOWN", "ENTRY_SIGNAL", "EXIT_SIGNAL", "NO_SIGNAL"}
        for i, row in enumerate(rows)), "NATIVE_CENSUS_ORDER_OR_DENOMINATOR")
    fr._need(decision["latest_open_ms"] == end - fr.STEP_MS and
             decision["latest_close_exclusive_ms"] == end and
             decision["evaluated_slot_count"] == n and
             decision["warmup_unknown_count"] == sum(row["state"] == "UNKNOWN" for row in rows),
             "NATIVE_CENSUS_LATEST_OR_UNKNOWN")
    pins = source["source_receipt_sha256"]
    fr._need(type(pins) is list and len(pins) == n * 15 and len(set(pins)) == len(pins) and
             all(type(pin) is str and len(pin) == 64 and set(pin) <= fr._HEX for pin in pins), "NATIVE_SOURCE_LINEAGE")
    fr._need(decision["decision_cutoff_ms"] >= end and
             source["availability_max_ms"] <= decision["decision_cutoff_ms"], "NATIVE_CUTOFF")
    return rows


def consume_generated_forward_receipt(receipt, *, generated_feed_database, output_root, baseline_root, dependency_root,
        expected_receipt_sha256, expected_source_snapshot_sha256, expected_adapter_code_sha256,
        expected_strategy_definition_sha256, expected_config_sha256):
    """Consume externally pinned generated analysis; no historical/query relabeling."""
    fr.verify_factory_forward_receipt(receipt,
        expected_adapter_code_sha256=expected_adapter_code_sha256,
        expected_strategy_definition_sha256=expected_strategy_definition_sha256,
        expected_config_sha256=expected_config_sha256)
    fr._need(receipt["receipt_sha256"] == expected_receipt_sha256 and
             receipt["source"]["source_snapshot_sha256"] == expected_source_snapshot_sha256,
             "NATIVE_SOURCE_OR_RECEIPT_PIN")
    rows = _validate_census(receipt)
    # The native fixture/source guard is mandatory even for direct receipt intake;
    # a function name or disposable destination cannot qualify original bytes.
    source_path = _safe_generated_database(generated_feed_database)
    from tools.realtime_market_feed.atlas_integration import _feed_db
    with closing(_feed_db(source_path, allow_synthetic_fixture=True,
            expected_producer_code_sha256=receipt["source"]["ws_producer_code_sha256"])) as db:
        native_pins = [row[0] for row in db.execute(
            "SELECT receipt_sha256 FROM final_bar_lineage WHERE symbol=? AND interval='1m' AND open_ms>=? AND open_ms<? ORDER BY open_ms LIMIT 10081",
            (receipt["source"]["symbol"], receipt["window"]["start_ms"], receipt["window"]["end_exclusive_ms"]))]
        fr._need(native_pins == receipt["source"]["source_receipt_sha256"], "NATIVE_GENERATED_SOURCE_RECEIPT_MEMBERSHIP")
    return _persist_forward_result(receipt, rows, source_path, output_root,
                                   baseline_root, dependency_root, generated=True)


def _persist_forward_result(receipt, rows, source_path, output_root,
                            baseline_root, dependency_root, *, generated):
    grade = ("GENERATED_NATIVE_INTERFACE_TEST" if generated
             else "OWNER_HOST_FORWARD_RESEARCH_PENDING_AUDIT")
    root = _safe_generated_path(output_root, generated=generated)
    fr._need(not fr._is_under(source_path, root) and not fr._is_under(root, source_path),
             "NATIVE_SOURCE_OUTPUT_COLLISION")
    _safe_generated_database(root / "factory.sqlite", generated=generated)
    _safe_generated_database(root / "secretary" / "warehouse.sqlite", generated=generated)
    root.mkdir(parents=True, exist_ok=True)
    migrate, store, table, evaluate_lab, secretary = _apis(baseline_root, dependency_root)
    counts = Counter(row["state"] for row in rows)
    decision, source, window = receipt["decision"], receipt["source"], receipt["window"]
    # Latest recovered data remain UNKNOWN; never turn recovered historical data
    # into a forward-qualified decision or silently omit it from the denominator.
    states = [row["state"] for row in rows]
    if decision["recovered_latest_bar"]:
        states[-1] = "UNKNOWN"
    counts = Counter(states)
    experiment_id = "FORWARD-RESEARCH-" + receipt["receipt_sha256"]
    policy = {"future_outcomes": "UNAVAILABLE_NO_MODEL_OR_FILL", "trading_authority": "NONE"}
    outcomes = [{"status": "UNKNOWN_END_OF_DATA", "entry_open_ms": window["start_ms"] + i * fr.STEP_MS}
                for i, state in enumerate(states) if state == "ENTRY_SIGNAL"]
    ledger_body = {
        "schema": "aql.factory.h.generic-trade-event-ledger.v1",
        "input_sha256": receipt["receipt_sha256"],
        "source_bytes_sha256": source["source_snapshot_sha256"],
        "source_identity_kind": "VERIFIED_FORWARD_LINEAGE_SNAPSHOT_NOT_PUBLISHER_RAW_BYTES",
        "source_month": "BOUNDED_FORWARD_RANGE", "source_class": "FORWARD_UNQUALIFIED",
        "strategy_digest": receipt["strategy"]["strategy_definition_sha256"],
        "config_sha256": receipt["pins"]["config_sha256"],
        "code_sha256": fr._sha_bytes(Path(__file__).read_bytes()),
        "policy_sha256": fr._sha(policy), "scanner_receipt_sha256": receipt["receipt_sha256"],
        "economic_policy_class": "NO_FUTURE_OUTCOMES_NO_ECONOMIC_CLAIM",
        "cohort": {"cohort_class": "GENERIC_SCANNER_H", "coverage": "COMPLETE",
            "expected_bars": len(rows), "observed_bars": len(rows), "missing_bars": 0,
            "decision_slots": len(rows), "focus_bar_count": len(rows),
            "signal_unknown": counts["UNKNOWN"], "entry_signals": counts["ENTRY_SIGNAL"],
            "exit_signals": counts["EXIT_SIGNAL"], "no_signal_bars": counts["NO_SIGNAL"],
            "modeled_trades": 0, "unknown_trades": len(outcomes)},
        "decision_counts": dict(sorted(counts.items())),
        "events": [{"bar_open_ms": window["start_ms"] + i * fr.STEP_MS,
                    "signal_state": state, "scanner_event_sha256": fr._sha(rows[i]),
                    "source_observed": True, "execution_state": "NOT_OBSERVED",
                    "decision_cutoff_ms": decision["decision_cutoff_ms"]}
                   for i, state in enumerate(states)],
        "outcomes": outcomes, "historical_pit": "NOT_ATTESTED",
        "holdout": "SEALED_UNOPENED", "execution_status": "NOT_OBSERVED", "trading_authority": "NONE"}
    ledger = {**ledger_body, "sha256": fr._sha(ledger_body)}
    lab = evaluate_lab(ledger)
    package_body = {"schema": SCHEMA, "experiment_id": experiment_id,
        "analysis_receipt_sha256": receipt["receipt_sha256"],
        "source_snapshot_sha256": source["source_snapshot_sha256"],
        "source_class": "FORWARD_UNQUALIFIED", "evidence_grade": grade,
        "decision_cutoff_ms": decision["decision_cutoff_ms"],
        "scanner_census": rows, "trade_event_ledger": ledger, "scientific_lab": lab,
        "secretary_receiver_code_sha256": fr._sha_bytes((ROOT / "src/aql/research_forward_secretary.py").read_bytes()),
        "orders": 0, "trading_authority": "NONE", "pit_oos": "NOT_ATTESTED"}
    database = root / "factory.sqlite"
    _safe_generated_database(database, generated=generated)
    migrate(database)
    package_sha, status = store(database, package_body)
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as con:
        row = con.execute(f"SELECT canonical_sha256,document FROM {table} WHERE experiment_id=?", (experiment_id,)).fetchone()
    package = json.loads(row[1])
    fr._need(row[0] == package_sha == package["sha256"] == fr._sha(package_body), "NATIVE_FACTORY_READBACK")
    wait_body = {"schema": secretary.SCHEMA, "experiment_id": experiment_id,
        "analysis_receipt_sha256": receipt["receipt_sha256"],
        "source_snapshot_sha256": source["source_snapshot_sha256"],
        "factory_package_sha256": package_sha, "lab_sha256": lab["sha256"],
        "strategy_definition_sha256": receipt["strategy"]["strategy_definition_sha256"],
        "config_sha256": receipt["pins"]["config_sha256"],
        "decision_cutoff_ms": decision["decision_cutoff_ms"], "expected_slots": len(rows),
        "unknown_slots": counts["UNKNOWN"], "source_class": "FORWARD_UNQUALIFIED",
        "evidence_grade": grade,
        "state": "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW",
        "core_245_sha256": None, "core_253_sha256": None, "source_ack_sha256": None,
        "strategy_approval_sha256": None, "factory_consumer_ack_sha256": None,
        "orders": 0, "trading_authority": "NONE", "pit_oos": "NOT_ATTESTED"}
    _safe_generated_database(root / "secretary" / "warehouse.sqlite", generated=generated)
    wait = secretary.route_forward_wait(root / "secretary", {**wait_body, "sha256": fr._sha(wait_body)},
                                         authorized_root=None if generated else root)
    return {"schema": "aql.forward.native-consumer-result.v1", "factory_store_status": status,
            "factory_package_sha256": package_sha, "lab_sha256": lab["sha256"],
            "secretary": wait, "census": ledger["cohort"],
            "orders": 0, "trading_authority": "NONE", "pit_oos": "NOT_ATTESTED"}


def run_generated_native_chain(feed_database, research_database, *, output_root, **analysis_arguments):
    """Actual source read -> native projection/evaluation -> Factory/Lab -> WAIT."""
    fr._need(analysis_arguments.get("allow_synthetic_fixture") is True,
             "NATIVE_ORIGINAL_RUN_AUTHORIZATION_NOT_IMPLEMENTED")
    _safe_generated_database(feed_database)
    _safe_generated_database(research_database)
    root = _safe_generated_path(output_root)
    _safe_generated_database(root / "factory.sqlite")
    _safe_generated_database(root / "secretary" / "warehouse.sqlite")
    source = Path(feed_database).resolve()
    fr._need(not fr._is_under(source, root) and not fr._is_under(root, source.parent / source.name),
             "NATIVE_SOURCE_OUTPUT_COLLISION")
    value = fr.analyze_forward_window(feed_database, research_database, **analysis_arguments)
    receipt = value["receipt"]
    result = consume_generated_forward_receipt(receipt, generated_feed_database=feed_database, output_root=root,
        baseline_root=analysis_arguments["baseline_root"], dependency_root=analysis_arguments["dependency_root"],
        expected_receipt_sha256=receipt["receipt_sha256"],
        expected_source_snapshot_sha256=receipt["source"]["source_snapshot_sha256"],
        expected_adapter_code_sha256=analysis_arguments["config"]["adapter_code_sha256"],
        expected_strategy_definition_sha256=analysis_arguments["config"]["strategy_definition_sha256"],
        expected_config_sha256=analysis_arguments["expected_config_sha256"])
    return {**value, "native_consumers": result}


def run_generated_slot_once(feed_database, research_database, *, output_root, **analysis_arguments):
    """Run a generated scheduled close once, with a pinned retry intent."""
    from tools.atlas_017_owner_one_shot import write_immutable
    from tools.atlas_018_research_tick import exclusive

    fr._need(analysis_arguments.get("allow_synthetic_fixture") is True,
             "NATIVE_ORIGINAL_RUN_AUTHORIZATION_NOT_IMPLEMENTED")
    source = _safe_generated_database(feed_database)
    scratch = _safe_generated_database(research_database)
    fr._need(source != scratch, "NATIVE_SOURCE_OUTPUT_COLLISION")
    root = _safe_generated_path(output_root)
    fr._need(all(not fr._is_under(path, root) and not fr._is_under(root, path)
                 for path in (source, scratch)), "NATIVE_SOURCE_OUTPUT_COLLISION")
    symbol = analysis_arguments["symbol"]
    start = analysis_arguments["start_ms"]
    count = analysis_arguments["bar_count"]
    fr._need(type(symbol) is str and symbol.isalnum() and symbol == symbol.upper()
             and type(start) is int and start >= 0 and start % fr.STEP_MS == 0
             and type(count) is int and 8 <= count <= fr.MAX_15M_BARS_PER_READ,
             "NATIVE_SLOT_IDENTITY")
    slot = {"symbol": symbol, "close_exclusive_ms": start + count * fr.STEP_MS}
    slot_root = _safe_generated_path(root / fr._sha(slot))
    # Pin the input clock and config before any execution. A restart may
    # finish this exact intent but cannot choose a later cutoff for the slot.
    intent = {
        "slot": slot, "source": str(source), "scratch": str(scratch),
        "start_ms": start, "bar_count": count,
        "decision_cutoff_ms": analysis_arguments["decision_cutoff_ms"],
        "clock_evidence": analysis_arguments["clock_evidence"],
        "config_sha256": analysis_arguments["expected_config_sha256"],
        "ws_producer_code_sha256": analysis_arguments["expected_ws_producer_code_sha256"],
        "rest_producer_code_sha256": analysis_arguments["expected_rest_producer_code_sha256"],
    }
    slot_root.mkdir(parents=True, exist_ok=True)
    with exclusive(slot_root):
        intent_file = _safe_generated_path(slot_root / "intent.json")
        result_file = _safe_generated_path(slot_root / "result.json")
        write_immutable(intent_file, fr._canonical(intent))
        if result_file.exists():
            record = json.loads(result_file.read_bytes())
            fr._need(record["intent_sha256"] == fr._sha(intent)
                     and record["result_sha256"] == fr._sha(record["result"]),
                     "NATIVE_SLOT_REPLAY_DRIFT")
            return record["result"]
        result = run_generated_native_chain(
            source, scratch, output_root=slot_root / "native", **analysis_arguments)
        fr._need(result["native_consumers"]["orders"] == 0
                 and result["native_consumers"]["trading_authority"] == "NONE",
                 "NATIVE_SLOT_AUTHORITY")
        write_immutable(result_file, fr._canonical({
            "intent_sha256": fr._sha(intent), "result_sha256": fr._sha(result),
            "result": result,
        }))
        return result


def run_authorized_native_chain(feed_database, research_database, *, output_root,
                                authorization, expected_authorization_sha256, **analysis_arguments):
    """Evaluate one eligible owner-host forward window and persist a WAIT result."""
    from time import time_ns

    scope_fields = {"schema", "source_class", "rights_reference", "custody_reference",
                    "feed_database", "feed_sha256", "output_root", "symbol", "start_ms", "end_ms",
                    "valid_until_ms", "producer_sha256", "config_sha256", "trading_authority"}
    fr._need(type(authorization) is dict and set(authorization) == scope_fields
             and fr._sha(authorization) == expected_authorization_sha256
             and authorization["schema"] == "aql.forward.native-run-authority.v1"
             and authorization["source_class"] == "BINANCE_SPOT_PUBLIC_WEBSOCKET"
             and authorization["trading_authority"] == "NONE"
             and all(type(authorization[k]) is str and 0 < len(authorization[k].strip()) <= 1024
                     for k in ("rights_reference", "custody_reference")),
             "NATIVE_FORWARD_AUTHORIZATION_REQUIRED")
    source = _safe_generated_database(feed_database, generated=False)
    scratch = _safe_generated_database(research_database)
    root = _safe_generated_path(output_root, generated=False)
    fr._need(all(not fr._is_under(path, root) and not fr._is_under(root, path)
                 for path in (source, scratch)) and source != scratch,
             "NATIVE_SOURCE_OUTPUT_COLLISION")
    start, n = analysis_arguments["start_ms"], analysis_arguments["bar_count"]
    cutoff = analysis_arguments["decision_cutoff_ms"]
    now = time_ns() // 1_000_000
    fr._need(all(type(value) is int for value in (
        start, n, cutoff, authorization["start_ms"], authorization["end_ms"],
        authorization["valid_until_ms"]))
        and 8 <= n <= fr.MAX_15M_BARS_PER_READ
        and authorization["start_ms"] <= start < start + n * fr.STEP_MS
        <= cutoff <= min(now, authorization["end_ms"])
        and now < authorization["valid_until_ms"]
        and str(source) == authorization["feed_database"]
        and str(root) == authorization["output_root"]
        and analysis_arguments["symbol"] == authorization["symbol"]
        and analysis_arguments["expected_ws_producer_code_sha256"] == authorization["producer_sha256"]
        and analysis_arguments["expected_config_sha256"] == authorization["config_sha256"]
        and analysis_arguments.get("allow_synthetic_fixture", False) is False,
        "NATIVE_FORWARD_SCOPE_MISMATCH")
    sidecars = [Path(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    fr._need(source.is_file() and 0 < source.stat().st_size <= 128 * 1024 * 1024
             and not any(path.exists() for path in sidecars),
             "NATIVE_DETACHED_SNAPSHOT_REQUIRED")
    with source.open("rb") as handle:
        header = handle.read(100)
        fr._need(header[:16] == b"SQLite format 3\\0" and header[18:20] == b"\\x01\\x01",
                 "NATIVE_DETACHED_SNAPSHOT_REQUIRED")
        handle.seek(0)
        fr._need(file_digest(handle, "sha256").hexdigest() == authorization["feed_sha256"],
                 "NATIVE_DETACHED_SNAPSHOT_PIN")
    value = fr.analyze_forward_window(source, scratch, **analysis_arguments)
    with source.open("rb") as handle:
        fr._need(not any(path.exists() for path in sidecars)
                 and source.stat().st_size <= 128 * 1024 * 1024
                 and file_digest(handle, "sha256").hexdigest() == authorization["feed_sha256"],
                 "NATIVE_DETACHED_SNAPSHOT_DRIFT")
    receipt = value["receipt"]
    fr.verify_factory_forward_receipt(receipt,
        expected_adapter_code_sha256=analysis_arguments["config"]["adapter_code_sha256"],
        expected_strategy_definition_sha256=analysis_arguments["config"]["strategy_definition_sha256"],
        expected_config_sha256=authorization["config_sha256"])
    rows = _validate_census(receipt)
    from tools.atlas_017_owner_one_shot import write_immutable
    from tools.atlas_018_research_tick import exclusive

    slot = {"symbol": receipt["source"]["symbol"],
            "close_exclusive_ms": receipt["window"]["end_exclusive_ms"]}
    slot_root = _safe_generated_path(root / fr._sha(slot), generated=False)
    slot_root.mkdir(parents=True, exist_ok=True)
    intent = {"slot": slot, "receipt_sha256": receipt["receipt_sha256"],
              "authorization_sha256": expected_authorization_sha256}
    with exclusive(slot_root):
        write_immutable(slot_root / "intent.json", fr._canonical(intent))
        result_file = _safe_generated_path(slot_root / "result.json", generated=False)
        if result_file.exists():
            record = json.loads(result_file.read_bytes())
            fr._need(record["intent_sha256"] == fr._sha(intent)
                     and record["result_sha256"] == fr._sha(record["result"]),
                     "NATIVE_SLOT_REPLAY_DRIFT")
            return record["result"]
        native = _persist_forward_result(receipt, rows, source, slot_root / "native",
            analysis_arguments["baseline_root"], analysis_arguments["dependency_root"], generated=False)
        result = {**value, "native_consumers": native,
                  "authorization_sha256": expected_authorization_sha256}
        write_immutable(result_file, fr._canonical({
            "intent_sha256": fr._sha(intent), "result_sha256": fr._sha(result),
            "result": result,
        }))
        return result
