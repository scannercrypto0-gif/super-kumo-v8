"""Off-host forward Analyzer integration tests against the exact pinned kernel."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
WAREHOUSE = ROOT / ".integration" / "warehouse"
sys.path.insert(0, str(WAREHOUSE / "src"))
from tools.realtime_market_feed.service import Store as FeedStore, PRODUCER_CODE_SHA256

BASELINE = ROOT / ".integration" / "research-baseline"
DEPENDENCIES = ROOT / ".integration" / "research-kernel"
REST_CODE_SHA256 = "a" * 64
STRATEGY_SHA256 = "bab9bac7e8cbb6dca5db21ba685a5027d2f197babbc2ec7c60468233a724aabf"

_CALL = r"""
import hashlib, json, os, sys
from pathlib import Path
root=Path(os.environ["AQL_WORKTREE"])
sys.path.insert(0,str(root))
warehouse=root / ".integration" / "warehouse"
sys.path.insert(0,str(warehouse / "src"))
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed import atlas_integration as adapter
args=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
mode=args.pop("mode",None)
future_cutoff=args.get("decision_cutoff_ms")
if mode in ("recovered","future"):
    original=adapter.project_feed_window
    def injected(*a,**kw):
        value=original(*a,**kw)
        if mode=="recovered":
            value["lineage"][-1]["source_class"]="BINANCE_SPOT_PUBLIC_REST_MARKET_DATA"
        else:
            value["lineage"][-1]["available_at_ms"]=future_cutoff+1
        return value
    adapter.project_feed_window=injected
try:
    result=fr.analyze_forward_window(
        args.pop("feed_database"), args.pop("research_database"),
        symbol=args.pop("symbol"), start_ms=args.pop("start_ms"),
        bar_count=args.pop("bar_count"),
        decision_cutoff_ms=args.pop("decision_cutoff_ms"),
        clock_evidence=args.pop("clock_evidence"),
        config=args.pop("config"),
        expected_config_sha256=args.pop("expected_config_sha256"),
        expected_ws_producer_code_sha256=args.pop("expected_ws_producer_code_sha256"),
        expected_rest_producer_code_sha256=args.pop("expected_rest_producer_code_sha256"),
        baseline_root=args.pop("baseline_root"),
        dependency_root=args.pop("dependency_root"),
        warehouse_root=args.pop("warehouse_root"),
        allow_synthetic_fixture=True, warehouse_context=args.pop('warehouse_context',None))
    print(json.dumps({"ok":True,"result":result},sort_keys=True))
except Exception as exc:
    print(json.dumps({"ok":False,"error":str(exc)},sort_keys=True))
    raise SystemExit(3)
"""


def _feed(path: Path, *, count=180):
    # A rising, generated 1m series gives the pinned SMA3/8 evaluator a
    # deterministic, non-trading ENTRY_SIGNAL after its UNKNOWN warmup.
    start = (time.time_ns() // 1_000_000 // 900_000 - 30) * 900_000
    store = FeedStore(path)
    for i in range(count):
        opened = start + i * 60_000
        price = 100 + i
        payload = {
            "e": "kline", "s": "BTCUSDT", "E": opened + 59_999,
            "k": {"s": "BTCUSDT", "i": "1m", "x": True, "t": opened,
                  "T": opened + 59_999, "o": str(price), "h": str(price + 1),
                  "l": str(price - 1), "c": str(price), "v": "3", "n": 1},
        }
        store.ingest(json.dumps(payload, separators=(",", ":")),
                     received_ms=opened + 60_000)
    store.db.execute("CREATE TABLE engineering_fixture(schema TEXT, fixture_id TEXT)")
    store.db.execute("INSERT INTO engineering_fixture VALUES(?,?)",
                     ("aql.realtime-feed.generated-fixture.v1", "generated-in-test-helper"))
    store.db.commit()
    store.db.close()
    return start, start + count * 60_000


def _config(start, count):
    adapter = ROOT / "tools" / "realtime_market_feed" / "forward_research.py"
    config = {
        "schema": "atlas.realtime-market-feed.forward-analysis-config.v1",
        "symbol": "BTCUSDT", "window_start_ms": start, "bar_count": count,
        "strategy_definition_sha256": STRATEGY_SHA256,
        "adapter_code_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
        "max_age_ms": 120_000, "max_signal_lag_ms": 60_000,
    }
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode("ascii")
    return config, hashlib.sha256(canonical).hexdigest()


def _call(tmp_path, source, start, end, *, count=12, mode=None,
          cutoff=None, expected_ws=PRODUCER_CODE_SHA256, bad_config_pin=False,
          clock=None, baseline=BASELINE, dependencies=DEPENDENCIES, warehouse_context=None):
    config, pin = _config(start, count)
    if bad_config_pin:
        pin = "0" * 64
    cutoff = end + 1_000 if cutoff is None else cutoff
    args = {
        "feed_database": str(source),
        "research_database": str(tmp_path / ("research-" + str(time.time_ns()) + ".sqlite")),
        "symbol": "BTCUSDT", "start_ms": start, "bar_count": count,
        "decision_cutoff_ms": cutoff,
        "clock_evidence": clock or {
            "schema": "atlas.realtime-market-feed.validated-clock.v1",
            "method": "WALL_MONOTONIC_BRACKET_V1",
            "observed_at_ms": cutoff, "uncertainty_ms": 0,
        },
        "config": config, "expected_config_sha256": pin,
        "expected_ws_producer_code_sha256": expected_ws,
        "expected_rest_producer_code_sha256": REST_CODE_SHA256,
        "baseline_root": str(baseline), "dependency_root": str(dependencies),
        "warehouse_root": str(WAREHOUSE), "mode": mode, "warehouse_context": warehouse_context,
    }
    request = tmp_path / ("call-" + str(time.time_ns()) + ".json")
    request.write_text(json.dumps(args), encoding="utf-8")
    env = os.environ.copy()
    env["AQL_WORKTREE"] = str(ROOT)
    result = subprocess.run(
        [sys.executable, "-B", "-c", _CALL, str(request)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert lines, result.stdout + result.stderr
    return json.loads(lines[-1])


def test_native_analyzer_kernel_repeat_and_causal_prefix_parity(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    full = _call(tmp_path, source, start, end, count=12)
    repeat = _call(tmp_path, source, start, end, count=12)
    prefix_end = start + 8 * 900_000
    prefix = _call(tmp_path, source, start, prefix_end, count=8, cutoff=prefix_end+1_000)
    assert full["ok"] and repeat["ok"] and prefix["ok"], (full, repeat, prefix)
    a = full["result"]["receipt"]
    b = repeat["result"]["receipt"]
    p = prefix["result"]["receipt"]
    assert a == b
    assert a["decision"]["evaluated_slot_count"] == 12
    assert a["decision"]["state_by_slot"][:8] == p["decision"]["state_by_slot"]
    assert a["decision"]["warmup_unknown_count"] >= 1
    assert a["decision"]["state"] in {"ENTRY_SIGNAL", "EXIT_SIGNAL", "NO_SIGNAL", "UNKNOWN"}
    assert a["strategy"]["strategy_definition_sha256"] == STRATEGY_SHA256
    assert a["pins"]["baseline_commit"] == "eb49308d61ffdfc24ed5032df2cb541f37c48bfe"
    assert a["pins"]["warehouse_commit"] == "ae60b3e367241fec14753ac78e08147603b7af84"
    assert a["evidence"]["source_feed_mutation"] == "NONE"
    assert a["orders"] == 0 and a["trading_authority"] == "NONE"
    factory = full["result"]["factory_forward_intake"]
    assert factory["status"] == "FORWARD_RECEIPT_VALIDATED_RESEARCH_ONLY"
    assert factory["historical_factory_consumer"] == "NOT_CALLED"
    assert factory["lab"] == "NOT_EVALUATED" and factory["paper"] == "NOT_ACTIVATED"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_recovered_latest_constituent_is_unknown_not_retroactive(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    result = _call(tmp_path, source, start, end, mode="recovered")
    assert result["ok"], result
    decision = result["result"]["receipt"]["decision"]
    assert decision["state"] == "UNKNOWN_RECOVERED_INPUT"
    assert decision["recovered_latest_bar"] is True
    assert result["result"]["factory_forward_intake"]["historical_factory_consumer"] == "NOT_CALLED"


def test_future_availability_stale_input_and_code_drift_fail_closed(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    future = _call(tmp_path, source, start, end, mode="future")
    drift = _call(tmp_path, source, start, end, expected_ws="0" * 64)
    stale_cutoff = end + 300_000
    stale = _call(tmp_path, source, start, end, cutoff=stale_cutoff,
                   clock={"schema":"atlas.realtime-market-feed.validated-clock.v1",
                          "method":"WALL_MONOTONIC_BRACKET_V1",
                          "observed_at_ms":stale_cutoff,"uncertainty_ms":0})
    assert not future["ok"] and future["error"] == "ANALYZER_INPUT_UNAVAILABLE_AT_CUTOFF"
    assert not drift["ok"] and "PRODUCER_IDENTITY_MISMATCH" in drift["error"]
    assert not stale["ok"] and stale["error"] == "FEED_STALE"


def test_config_clock_import_origin_and_resource_bounds_fail_closed(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    bad_config = _call(tmp_path, source, start, end, bad_config_pin=True)
    bad_clock = _call(tmp_path, source, start, end,
        clock={"schema":"unknown","method":"WALL_MONOTONIC_BRACKET_V1",
               "observed_at_ms":end+1_000,"uncertainty_ms":0})
    wrong_origin = _call(tmp_path, source, start, end, baseline=WAREHOUSE)
    over_bound = _call(tmp_path, source, start, end, count=673)
    assert not bad_config["ok"] and bad_config["error"] == "ANALYZER_CONFIG_PIN_MISMATCH"
    assert not bad_clock["ok"] and bad_clock["error"] == "ANALYZER_CLOCK_EVIDENCE_INVALID"
    assert not wrong_origin["ok"] and wrong_origin["error"] == "ANALYZER_BASELINE_COMMIT_MISMATCH"
    assert not over_bound["ok"] and over_bound["error"] == "ANALYZER_WINDOW_INVALID"


def test_missing_slot_open_gap_and_tampered_receipt_fail_closed(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    with sqlite3.connect(source) as db:
        db.execute("DELETE FROM final_bar_lineage WHERE symbol='BTCUSDT' AND open_ms=?",
                   (start + 5 * 60_000,))
    missing = _call(tmp_path, source, start, end)
    assert not missing["ok"]
    assert missing["error"] in {"FEED_SOURCE_LINEAGE_UNVERIFIED", "FEED_LINEAGE_MISSING",
                                "FEED_WINDOW_INCOMPLETE", "FEED_LINEAGE_ROW_MISSING"}

    source2 = tmp_path / "feed-gap.sqlite"
    start2, end2 = _feed(source2)
    with sqlite3.connect(source2) as db:
        db.execute("INSERT INTO open_gap(symbol,interval,start_ms,end_ms,reason,detected_ms,status) "
                   "VALUES(?,?,?,?,?,?,?)",
                   ("BTCUSDT","1m",start2,start2+60_000,"INJECTED_GAP",start2+60_000,"OPEN"))
    gap = _call(tmp_path, source2, start2, end2)
    assert not gap["ok"] and gap["error"] == "OPEN_HISTORY_GAP"

    source3 = tmp_path / "feed-tampered.sqlite"
    start3, end3 = _feed(source3)
    with sqlite3.connect(source3) as db:
        db.execute("UPDATE final_bar_lineage SET receipt_json='{}' "
                   "WHERE symbol='BTCUSDT' AND open_ms=?", (start3,))
    tampered = _call(tmp_path, source3, start3, end3)
    assert not tampered["ok"] and "LINEAGE" in tampered["error"]


def test_scheduled_slot_replays_once_and_refuses_a_new_cutoff(tmp_path, monkeypatch):
    from tools.realtime_market_feed import native_consumers

    calls = []

    def fake_consumer(feed, scratch, *, output_root, **kwargs):
        calls.append(output_root)
        return {"native_consumers": {"orders": 0, "trading_authority": "NONE"}}

    monkeypatch.setattr(native_consumers, "run_generated_native_chain", fake_consumer)
    args = dict(allow_synthetic_fixture=True, symbol="BTCUSDT", start_ms=0,
                bar_count=8, decision_cutoff_ms=7200001,
                clock_evidence={"observed_at_ms": 7200001},
                expected_config_sha256="a" * 64,
                expected_ws_producer_code_sha256="b" * 64,
                expected_rest_producer_code_sha256=None)
    feed, scratch, output = [tmp_path / name for name in ("feed", "scratch", "out")]
    first = native_consumers.run_generated_slot_once(feed, scratch, output_root=output, **args)
    assert first == native_consumers.run_generated_slot_once(
        feed, scratch, output_root=output, **args)
    assert len(calls) == 1
    args["decision_cutoff_ms"] += 1
    with pytest.raises(ValueError, match="017_OUTPUT_CONFLICT"):
        native_consumers.run_generated_slot_once(feed, scratch, output_root=output, **args)
    assert len(calls) == 1


def test_original_forward_scope_rejects_untrusted_or_expired_grants(tmp_path, monkeypatch):
    from tools.realtime_market_feed import native_consumers

    def unexpected_analysis(*args, **kwargs):
        pytest.fail("unapproved scope reached the source analyzer")

    monkeypatch.setattr(native_consumers.fr, "analyze_forward_window", unexpected_analysis)
    feed, scratch, output = [tmp_path / name for name in ("feed", "scratch", "out")]
    run = native_consumers.run_authorized_native_chain
    with pytest.raises(ValueError, match="NATIVE_FORWARD_AUTHORIZATION_REQUIRED"):
        run(feed, scratch, output_root=output, authorization={}, expected_authorization_sha256="0" * 64)

    scope = dict(schema="aql.forward.native-run-authority.v1",
                 source_class="BINANCE_SPOT_PUBLIC_WEBSOCKET", rights_reference="fixture rights",
                 custody_reference="fixture custody", feed_database=str(feed), feed_sha256="c" * 64,
                 output_root=str(output), symbol="BTCUSDT", start_ms=0, end_ms=8000000,
                 valid_until_ms=1, producer_sha256="a" * 64, config_sha256="b" * 64,
                 trading_authority="NONE")
    with pytest.raises(ValueError, match="NATIVE_FORWARD_SCOPE_MISMATCH"):
        run(feed, scratch, output_root=output, authorization=scope,
            expected_authorization_sha256=native_consumers.fr._sha(scope),
            start_ms=0, bar_count=8, decision_cutoff_ms=7200001)
    assert not output.exists()


def test_close_dispatch_binds_context_and_keeps_daily_output_separate(tmp_path, monkeypatch):
    from hashlib import sha256
    from tools.realtime_market_feed import close_dispatch as dispatch

    def write_input(name, value):
        path = tmp_path / name
        raw = dispatch.fr._canonical(value)
        path.write_bytes(raw)
        return path, sha256(raw).hexdigest()

    out = tmp_path / "results"
    authority, authority_pin = write_input("authority.json", {"output_root": str(out)})
    close = 8100000
    bar = dict(symbol="BTCUSDT", open_ms=7200000, close_exclusive_ms=close, sha256="a" * 64)
    args = dict(symbol="BTCUSDT", start_ms=900000, bar_count=8, decision_cutoff_ms=close + 1,
                clock_evidence={}, config={}, expected_config_sha256="b" * 64,
                expected_ws_producer_code_sha256="c" * 64, expected_rest_producer_code_sha256=None,
                baseline_root="baseline", dependency_root="kernel", warehouse_root="warehouse")
    job = dict(schema="aql.forward.close-job.v1", feed_database="feed", research_database="scratch",
               output_root=str(out), authorization_file=str(authority), authorization_sha256=authority_pin,
               analysis=args, context_file="archive", context_sha256="d" * 64,
               context_registry_sha256="e" * 64, context_end_ms=900000, holdout_start_ms=1795392000000)
    wrong, wrong_pin = write_input("wrong-holdout.json", {**job, "holdout_start_ms": 1795392000001})
    with pytest.raises(ValueError, match="FORWARD_JOB_HOLDOUT_SCOPE"):
        dispatch.dispatch_close(wrong, wrong_pin)
    assert not out.exists()
    path, pin = write_input("job.json", job)
    plan, plan_pin = write_input("plan.json", dict(schema="aql.forward.close-tick.v1",
                                                  job=str(path), job_sha256=pin))
    context = dict(manifest_integrity_sha256="e" * 64, end_exclusive_ms=900000,
                   decision_cutoff_ms=900000, query_sha256="f" * 64)
    monkeypatch.setattr(dispatch, "query_export", lambda *a, **kw: context)

    def native(*unused, **kwargs):
        root = out / dispatch.fr._sha({"symbol": "BTCUSDT", "close_exclusive_ms": close})
        root.mkdir(parents=True, exist_ok=True)
        return {"receipt": {"receipt_sha256": "1" * 64, "window": {"projected_bar_sha256": [bar["sha256"]]}},
                "latest_projected_bar": bar,
                "native_consumers": {"orders": 0, "trading_authority": "NONE",
                                     "factory_package_sha256": "2" * 64,
                                     "secretary": {"sha256": "3" * 64, "state": "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"}}}

    monkeypatch.setattr(dispatch, "run_authorized_native_chain", native)
    tick = dispatch.dispatch_batch(plan, plan_pin)
    assert tick["status"] == "FORWARD_CLOSE_RESEARCH_COMPLETED"
    result = next(out.glob("*/dispatch.json"))
    original = result.read_bytes()
    assert json.loads(original)["warehouse_context_query_sha256"] == "f" * 64

    def daily_export(*a, **kw):
        return {"end_exclusive_ms": close, "query_sha256": "4" * 64}, [bar]

    monkeypatch.setattr(dispatch, "query_export", daily_export)
    monkeypatch.setattr(dispatch, "reconcile_daily_bar", lambda *a: {"status": "MATCH"})
    daily = result.with_name("daily-reconciliation.json")
    with pytest.raises(ValueError, match="FORWARD_DAILY_HOLDOUT"):
        dispatch.reconcile_close(result, tick["dispatch_sha256"], tmp_path / "daily.json",
                                 "5" * 64, daily, holdout_start_ms=close - 1)
    assert not daily.exists()
    dispatch.reconcile_close(result, tick["dispatch_sha256"], tmp_path / "daily.json",
                             "5" * 64, daily, holdout_start_ms=job["holdout_start_ms"])
    assert daily.exists() and result.read_bytes() == original


def test_forward_warmup_binds_only_contiguous_context_known_by_cutoff(tmp_path):
    source = tmp_path / "feed.sqlite"
    start, end = _feed(source)
    rows = [{"bar_open_ms": opened, "bar_close_ms": opened + 899999,
             "observation_lower_bound_ms": opened + 900000,
             "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1,
             "bar_checksum": "a" * 64}
            for opened in range(start - 7 * 900000, start, 900000)]
    body = dict(source_availability="RETROSPECTIVE_NON_PIT", coverage="COMPLETE",
                end_exclusive_ms=start, decision_cutoff_ms=start,
                manifest_integrity_sha256="b" * 64, bars=rows)

    def seal(value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        return {**value, "query_sha256": hashlib.sha256(raw).hexdigest()}

    context = seal(body)
    result = _call(tmp_path, source, start, end, warehouse_context=context)
    assert result["ok"], result
    receipt = result["result"]["receipt"]
    assert receipt["decision"]["evaluated_slot_count"] == 12
    assert receipt["evidence"]["warehouse_warmup"]["query_sha256"] == context["query_sha256"]
    assert receipt["evidence"]["warehouse_warmup"]["bar_sha256"] == ["a" * 64] * 7
    rows[-1]["observation_lower_bound_ms"] = end + 1001
    invalid = _call(tmp_path, source, start, end, warehouse_context=seal(body))
    assert not invalid["ok"] and invalid["error"] == "ANALYZER_WAREHOUSE_WARMUP_CAUSALITY"


@pytest.mark.parametrize("rolling", [False, True])
def test_detached_snapshot_requires_all_minutes_by_cutoff_and_replays(tmp_path, monkeypatch, rolling):
    run_generated_close(tmp_path, monkeypatch, rolling=rolling)


def run_generated_close(tmp_path, monkeypatch, *, rolling=True, continuous=False, automatic=False, jump=False):
    """Drive the real WebSocket callback and native close with generated clocks."""
    from tools.realtime_market_feed import service
    from tools.realtime_market_feed.close_snapshot import publish_close_snapshot

    root = tmp_path / "upstream"
    source = root / "market-feed.sqlite"
    start = 1795392000000 if rolling else 1704153600000
    minute = 60000
    count = 15 if rolling else 8
    minute_count = count * 15
    end = start + minute_count * minute
    store = FeedStore(source)
    try:
        store.begin_run(["btcusdt"], 86400)
        collector = service.LiveService(["BTCUSDT"], store, websocket_only=True)
        for i in range(minute_count + (15 if rolling else 0)):
            opened = start + i * minute
            arrival = opened + minute
            witness = arrival + (2000 if i == minute_count - 1 else 5)
            monkeypatch.setattr(service, "utc_ms", lambda value=witness: value)
            payload = {"e": "kline", "s": "BTCUSDT", "k": {
                "i": "1m", "t": opened, "T": arrival - 1, "x": True,
                "o": "1", "h": "2", "l": "1", "c": "1", "v": "3", "n": 1}}
            collector._on_message(json.dumps({"stream": "btcusdt@kline_1m", "data": payload}))
        assert store.db.execute("SELECT COUNT(*) FROM final_bar").fetchone() == (
            minute_count + (15 if rolling else 0),)
    finally:
        store.db.close()
    hashes_before = hashlib.sha256(source.read_bytes()).hexdigest()
    detached = tmp_path / "detached"
    detached.mkdir()
    target = detached / "snapshot.sqlite"
    kwargs = dict(symbol="BTCUSDT", start_ms=start, close_ms=end,
                  producer_code_sha256=PRODUCER_CODE_SHA256)
    with pytest.raises(ValueError, match="CLOSE_SNAPSHOT_WAIT_MISSING_OR_LATE_MINUTE"):
        publish_close_snapshot(source, target, cutoff_ms=end + 1000, **kwargs)
    assert not target.exists()
    before = publish_close_snapshot(source, target, cutoff_ms=end + 3000, **kwargs)
    after = publish_close_snapshot(source, target, cutoff_ms=end + 3000, **kwargs)
    assert before == after and before["minute_count"] == minute_count and before["orders"] == 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == hashes_before
    from aql.warehouse.engine import HistoricalWarehouse
    from tests.test_warehouse import fixture, KEY
    warehouse = HistoricalWarehouse(tmp_path / "warehouse-context", reserve=0, test_root=True)
    if rolling:
        from datetime import datetime, timezone
        previous_day = datetime.fromtimestamp((start - 86400000) / 1000, timezone.utc).date()
        KEY = f"data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-{previous_day}.zip"
        raw, checksum = fixture(start=start - 86400000, key=KEY, count=1440, unit=1000)
    else:
        raw, checksum = fixture(count=1440)
    with warehouse.writer():
        warehouse.import_archive(raw, checksum, KEY, observed_ms=start)
    native = warehouse.query("15m", start - 7 * 900000, start,
                             cutoff_ms=start, include_registry=True)
    def sealed(path, value):
        data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    context = tmp_path / "context.json"
    context_pin = sealed(context, native)
    policy = tmp_path / "pilot.json"
    config, config_pin = _config(start, count)
    outputs = tmp_path / "outputs"
    scratch_dir = tmp_path / "pilot-scratch"
    scratch_dir.mkdir()
    settings = {
        "schema": "aql.forward.close-pilot-policy.v1", "source_database": str(source),
        "staging_root": str(tmp_path / "pilot-stage"), "rights_reference": "GENERATED_FIXTURE",
        "custody_reference": "GENERATED_FIXTURE",
        "valid_until_ms": time.time_ns() // 1000000 + 60000, "trading_authority": "NONE",
        "analysis": {"symbol": "BTCUSDT", "start_ms": start, "bar_count": count,
                     "config": config, "expected_config_sha256": config_pin,
                     "expected_ws_producer_code_sha256": PRODUCER_CODE_SHA256,
                     "expected_rest_producer_code_sha256": None, "baseline_root": str(BASELINE),
                     "dependency_root": str(DEPENDENCIES), "warehouse_root": str(WAREHOUSE)},
        "job": {"research_database": str(scratch_dir / "scratch.sqlite"), "output_root": str(outputs),
                "context_file": str(context), "context_sha256": context_pin,
                "context_registry_sha256": native["registry"]["snapshot_sha256"],
                "context_end_ms": start, "holdout_start_ms": 1795392000000},
    }
    if rolling:
        settings["forward_partition"] = {"dataset_id": "ATLAS-FORWARD-FIXTURE",
                                         "earliest_open_ms": start}
        for name in ("context_file", "context_sha256", "context_registry_sha256", "context_end_ms"):
            settings["job"][name] = None
        settings["job"]["holdout_start_ms"] = start
    if rolling:
        settings["valid_until_ms"] = end + 4 * 900000
    policy_pin = sealed(policy, settings)
    controls = tmp_path / "owner-controls"
    controls.mkdir()
    grant = controls / "continuous-owner-grant.json"
    stop = controls / "owner-stop"
    if rolling:
        evidence_root = tmp_path / "continuity-evidence"
        evidence_root.mkdir()
        measurement = controls / "clock-measurement.json"

        def measure(path, observed_ms, offset_us):
            return sealed(path, dict(schema="aql.continuous-clock-measurement.v1",
                                     method="W32TM_STRIPCHART", measured_ms=observed_ms,
                                     offset_us=offset_us))

        measurement_pin = measure(measurement, end + 2000, 2500)
        body = {
            "schema": "aql.continuous-ws-owner-grant.v1", "symbols": ["BTCUSDT"],
            "producer_sha256": PRODUCER_CODE_SHA256, "close_policy": str(policy),
            "close_policy_sha256": policy_pin, "source_root": str(root), "stop_file": str(stop),
            "owner_reference": "GENERATED_FIXTURE", "stop_authority_reference": "GENERATED_FIXTURE",
            "issued_ms": start, "expires_ms": settings["valid_until_ms"], "previous_sha256": None,
            "trading_authority": "NONE", "continuity_root": str(evidence_root),
            "clock_measurement": str(measurement), "clock_measurement_sha256": measurement_pin,
        }
        if automatic:
            body["schema"] = "aql.continuous-ws-owner-grant.v2"
            body["clock_measurement_sha256"] = sealed(measurement, {
                "method": "HTTPS_NONCE_TIME_V1", "url": "https://time.example.test/utc",
            })
        grant_pin = sealed(grant, body)
    drive = """
import json,sys
from tools.realtime_market_feed import close_pilot
close_pilot.time_ns=lambda: int(sys.argv[3])*1000000
print(json.dumps(close_pilot.run_close_tick(sys.argv[1],sys.argv[2]),sort_keys=True))
"""
    wrong_pin = sealed(policy, {**settings, "job": {**settings["job"], "holdout_start_ms": 1795392000001}})
    refused = subprocess.run([sys.executable, "-B", "-c", drive, str(policy),
                              wrong_pin, str(end + 3000)], cwd=ROOT,
                             text=True, capture_output=True, timeout=90)
    assert refused.returncode != 0 and "CLOSE_PILOT_CONTEXT_SCOPE" in refused.stderr
    assert not outputs.exists()
    assert sealed(policy, settings) == policy_pin

    def tick(at=end+3000):
        entry = drive
        config_path, config_pin = policy, policy_pin
        if rolling:
            active_pin = grant_pin
            if not continuous and not automatic and at > end + 3000:
                fresh = measure(measurement, at - 1000, 2500)
                active_pin = sealed(grant, {**body, "clock_measurement_sha256": fresh})
            entry = """
import json,sys
from tools.realtime_market_feed import close_pilot
import time
from tools.realtime_market_feed.continuous_authority import authorized_close_tick
now = int(sys.argv[3])
if sys.argv[5] == "1":
    from tools.realtime_market_feed import clock_receipt, continuous_authority
    anchor = time.monotonic_ns()
    wall = lambda: now * 1000000 + time.monotonic_ns() - anchor
    time.time_ns = clock_receipt.time_ns = continuous_authority.time_ns = wall
    clock_receipt.fetch = lambda url, nonce: {"nonce": nonce, "unix_time_us": wall() // 1000}
    close_pilot.time_ns = wall
    if sys.argv[6] == "1":
        original = continuous_authority.authorize
        def jump_after_receipt(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs.get("clock_evidence"):
                close_pilot.time_ns = lambda: wall() + 5_000_000
            return result
        continuous_authority.authorize = jump_after_receipt
else:
    close_pilot.time_ns=lambda: now*1000000
    time.time_ns=lambda: now*1000000
print(json.dumps(authorized_close_tick(sys.argv[1],sys.argv[2], now_ms=now, preflight=sys.argv[4]=="1"),sort_keys=True))
"""
            config_path, config_pin = grant, active_pin
        run = subprocess.run([sys.executable, "-B", "-c", entry, str(config_path), config_pin, str(at), str(int(at <= end+3000)), str(int(automatic)), str(int(jump))],
                             cwd=ROOT, text=True, capture_output=True, timeout=90)
        if jump:
            assert run.returncode != 0 and "CONTINUOUS_CLOCK_HANDOFF_DRIFT" in run.stderr, run.stderr
            assert not outputs.exists()
            return None
        assert run.returncode == 0, run.stdout + run.stderr
        return json.loads(run.stdout.splitlines()[-1])

    if rolling:
        refused = subprocess.run([sys.executable, "-B", "-c", drive, str(policy),
                                  policy_pin, str(end + 3000)], cwd=ROOT,
                                 text=True, capture_output=True, timeout=90)
        assert refused.returncode != 0 and "CLOSE_PILOT_ROLLING_GRANT_REQUIRED" in refused.stderr
        cli = subprocess.run(
            [sys.executable, "-B", "-m", "tools.realtime_market_feed.close_pilot",
             str(policy), policy_pin], cwd=ROOT, text=True, capture_output=True, timeout=90)
        assert cli.returncode == 2 and "CLOSE_PILOT_ROLLING_GRANT_REQUIRED" in cli.stderr
        assert not outputs.exists()
    first = tick()
    if jump:
        return
    assert first == tick()
    assert first["status"] == "FORWARD_CLOSE_RESEARCH_COMPLETED"
    assert first["secretary_status"] == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"
    assert first["orders"] == 0 and first["trading_authority"] == "NONE"
    from contextlib import closing
    stores = list(outputs.glob("*/native/factory.sqlite"))
    assert len(stores) == 1
    with closing(sqlite3.connect(stores[0])) as db:
        assert db.execute("SELECT count(*) FROM factory_h_research_results_v1").fetchone() == (1,)
    with closing(sqlite3.connect(stores[0].parent / "secretary" / "warehouse.sqlite")) as db:
        assert db.execute("SELECT count(*) FROM forward_research_wait_v1").fetchone() == (1,)
    if rolling:
        from tools.realtime_market_feed.first_close_readback import verify_first_close
        verified = verify_first_close(first, policy, policy_pin)
        assert verified["status"] == "FORWARD_FIRST_CLOSE_VERIFIED"
        assert verified["orders"] == 0
        with pytest.raises(ValueError, match="FIRST_CLOSE_SECRETARY_BINDING"):
            verify_first_close({**first, "secretary_sha256": "0" * 64}, policy, policy_pin)
        late = drive.replace('sys.argv[2])', 'sys.argv[2],fixed_close=True)')
        failure = subprocess.run([sys.executable, "-B", "-c", late, str(policy), policy_pin,
                                  str(end+900000+3000)], cwd=ROOT, text=True,
                                 capture_output=True, timeout=90)
        assert failure.returncode != 0 and "FIRST_CLOSE_TARGET_MISSED" in failure.stderr
        if continuous:
            stale = subprocess.run(
                [sys.executable, "-B", "-c", """
import sys
from tools.realtime_market_feed import close_pilot
from tools.realtime_market_feed.continuous_authority import authorized_close_tick
def unexpected(*args, **kwargs):
    raise AssertionError("stale clock reached close execution")
close_pilot.run_close_tick = unexpected
authorized_close_tick(sys.argv[1], sys.argv[2], now_ms=int(sys.argv[3]), preflight=False)
""", str(grant), grant_pin, str(end + 900000 + 3000)],
                cwd=ROOT, text=True, capture_output=True, timeout=90)
            assert stale.returncode != 0
            assert "CONTINUOUS_CLOCK_MEASUREMENT_STALE" in stale.stderr
            direct = drive.replace("sys.argv[2])",
                                   "sys.argv[2], owner_grant=(sys.argv[4],sys.argv[5],None))")
            refused = subprocess.run(
                [sys.executable, "-B", "-c", direct, str(policy), policy_pin,
                 str(end + 900000 + 3000), str(grant), grant_pin],
                cwd=ROOT, text=True, capture_output=True, timeout=90)
            assert refused.returncode != 0 and "CONTINUOUS_CLOCK_MEASUREMENT_STALE" in refused.stderr
            assert len(list(outputs.glob("*/dispatch.json"))) == 1
            result = json.loads(Path(first["dispatch_file"]).read_text())
        else:
            second = tick(end+900000+3000)
            assert second == tick(end+900000+3000)
            assert second["secretary_sha256"] != first["secretary_sha256"]
            assert second["orders"] == 0
            result = json.loads(Path(second["dispatch_file"]).read_text())
            assert result["slot"]["close_exclusive_ms"] == end + 900000
        assert result["holdout_start_ms"] == start
        if automatic:
            receipts = [json.loads(path.read_bytes()) for path in evidence_root.glob("clock-receipt-*.json")]
            assert {row["close_ms"] for row in receipts if row["close_ms"] is not None} == {end, end + 900000}
        assert result["context_basis"] == "15_COMMIT_WITNESSED_FORWARD_WAREHOUSE_BARS"
        assert result["warehouse_context_query_sha256"] is None
        if continuous:
            from tools.realtime_market_feed.continuous_authority import authorize
            expired = body["expires_ms"]
            with pytest.raises(ValueError, match="CONTINUOUS_OWNER_SCOPE"):
                authorize(grant, grant_pin, now_ms=expired)
            assert json.loads((evidence_root / f"clock-{grant_pin}.json").read_bytes())["offset_us"] == 2500
            with pytest.raises(ValueError, match="CONTINUOUS_CLOCK_MEASUREMENT_STALE"):
                authorize(grant, grant_pin, now_ms=end+63000)
            renewal_policy = controls / "continuous-renewal-policy.json"
            new_expiry = expired + 4 * 900000
            renewal_pin = sealed(renewal_policy, {**settings, "valid_until_ms": new_expiry})
            renewal = controls / "continuous-renewal-grant.json"
            renewed_clock = controls / "renewal-clock-measurement.json"
            renewal_body = {**body, "close_policy": str(renewal_policy),
                "close_policy_sha256": renewal_pin, "issued_ms": expired - 1000,
                "expires_ms": new_expiry, "previous_sha256": grant_pin,
                "clock_measurement": str(renewed_clock)}
            bad_clock = measure(renewed_clock, expired, -10000)
            bad_pin = sealed(renewal, {**renewal_body, "clock_measurement_sha256": bad_clock})
            with pytest.raises(ValueError, match="CONTINUOUS_CLOCK_OFFSET_TOO_HIGH"):
                authorize(renewal, bad_pin, now_ms=expired, previous=(grant, grant_pin))
            clock_pin = measure(renewed_clock, expired, -3100)
            renewed = sealed(renewal, {**renewal_body, "clock_measurement_sha256": clock_pin})
            assert authorize(renewal, renewed, now_ms=expired, previous=(grant, grant_pin))["symbols"] == ["BTCUSDT"]
            assert json.loads((evidence_root / f"clock-{renewed}.json").read_bytes())["offset_us"] == -3100
            stop.write_text("GENERATED_OPERATOR_STOP", encoding="utf-8")
            with pytest.raises(ValueError, match="CONTINUOUS_OWNER_STOPPED"):
                authorize(renewal, renewed, now_ms=expired, previous=(grant, grant_pin))
        gap_store = FeedStore(root / "gap-case.sqlite")
        with closing(gap_store.db) as db:
            gap_store.begin_run(["BTCUSDT"], 60)
            gap_collector = service.LiveService(["BTCUSDT"], gap_store, websocket_only=True)
            for offset in (0, 2):
                opened = start + offset * minute
                monkeypatch.setattr(service, "utc_ms", lambda at=opened + minute + 5: at)
                message = {**payload, "k": {**payload["k"], "t": opened, "T": opened + minute - 1}}
                gap_collector._on_message(json.dumps(message))
            gaps = db.execute("SELECT start_ms,end_ms,status FROM open_gap").fetchall()
            assert len(gaps) == 1 and tuple(gaps[0]) == (start + minute, start + 2 * minute, "OPEN")
        return dict(close=first, snapshot=before, partition=settings["forward_partition"],
                    open_gap=tuple(gaps[0]),
                    start_ms=start, end_ms=end, holdout_start_ms=settings["job"]["holdout_start_ms"],
                    context_warehouse=warehouse, policy=settings)
    from tools.realtime_market_feed.close_dispatch import reconcile_close
    daily_key = KEY.replace("2024-01-01", "2024-01-02")
    raw, checksum = fixture(start=start, key=daily_key, count=1440)
    next_day = start + 86400000
    with warehouse.writer():
        warehouse.import_archive(raw, checksum, daily_key, observed_ms=next_day)
    archived = warehouse.query("15m", end - 900000, end,
                               cutoff_ms=next_day, include_registry=True)
    daily_path = tmp_path / "daily.json"
    daily_pin = sealed(daily_path, archived)
    dispatch_file = Path(first["dispatch_file"])
    original_dispatch = dispatch_file.read_bytes()
    report = reconcile_close(dispatch_file, first["dispatch_sha256"], daily_path,
                             daily_pin, dispatch_file.with_name("daily-reconciliation.json"),
                             holdout_start_ms=1795392000000)
    assert report["match"]["status"] == "MATCH_IDEMPOTENT"
    assert dispatch_file.read_bytes() == original_dispatch
    with sqlite3.connect(source) as db:
        db.execute("DELETE FROM final_bar_commit_witness WHERE open_ms=?", (start,))
    with pytest.raises(ValueError, match="CLOSE_SNAPSHOT_WAIT_MISSING_OR_LATE_MINUTE"):
        publish_close_snapshot(source, detached / "incomplete.sqlite", cutoff_ms=end + 3000, **kwargs)


def run_generated_daily_tick(tmp_path, state, archive, *, observed_ms):
    """Observe the same forward partition's retained day without altering its close."""
    from tools.realtime_market_feed.continuous_daily import tick

    policy_root = tmp_path / "daily-tick-policy"
    policy_root.mkdir()
    output = tmp_path / "daily-tick-reports"
    output.mkdir()
    sidecar = archive.with_suffix(".zip.CHECKSUM")
    dispatch = Path(state["close"]["dispatch_file"])
    before = dispatch.read_bytes()
    authority = {
        "schema": "aql.continuous-retained-daily.v1", "source_day_ms": state["start_ms"],
        "holdout_start_ms": state["holdout_start_ms"], "forward_partition": state["partition"],
        "valid_until_ms": observed_ms + 60000, "archive": str(archive),
        "zip_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "checksum_sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest(),
        "warehouse_root": None, "report_root": str(output),
        "protected_roots": [str(dispatch.parent), state["policy"]["staging_root"]],
        "rights_reference": "GENERATED", "custody_reference": "GENERATED",
        "trading_authority": "NONE",
    }
    policy = policy_root / "daily-tick.json"
    raw = json.dumps(authority).encode()
    policy.write_bytes(raw)
    pin = hashlib.sha256(raw).hexdigest()
    assert tick(policy, pin, now_ms=observed_ms - 1)["status"] == "WAIT_DAILY_PUBLICATION"
    result = tick(policy, pin, now_ms=observed_ms)
    assert result == tick(policy, pin, now_ms=observed_ms)
    assert result["dataset_id"] == state["partition"]["dataset_id"]
    assert result["status"] == "FORWARD_DAILY_RETAINED_VERIFIED"
    assert result["warehouse_status"] == "UNCHANGED"
    assert dispatch.read_bytes() == before
    return result


def test_synthetic_close_and_daily_tick_share_partition(tmp_path, monkeypatch):
    from tests.test_warehouse import fixture

    state = run_generated_close(tmp_path, monkeypatch, continuous=True)
    directory = tmp_path / "publisher"
    directory.mkdir()
    archive = directory / "BTCUSDT-1m-2026-11-23.zip"
    raw, checksum = fixture(
        start=state["start_ms"], key="data/spot/daily/klines/BTCUSDT/1m/" + archive.name, unit=1000)
    archive.write_bytes(raw)
    archive.with_suffix(".zip.CHECKSUM").write_bytes(checksum)
    result = run_generated_daily_tick(tmp_path, state, archive, observed_ms=state["start_ms"] + 86400000)
    assert result["archive_sha256"] == hashlib.sha256(raw).hexdigest()


def test_continuity_detects_21_nonpositive_lag_witness_skips(tmp_path, monkeypatch):
    from contextlib import closing

    from tools.realtime_market_feed import service
    from tools.realtime_market_feed.close_snapshot import publish_close_snapshot
    from tools.realtime_market_feed.continuous_authority import monitor_close_witnesses

    root = tmp_path / "feed"
    root.mkdir()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    database = root / "market-feed.sqlite"
    start = 1704153600000
    close = start + 225 * 60000
    lags = [-14 + (i % 13) for i in range(21)]
    store = service.Store(database)
    with closing(store.db):
        store.begin_run(["BTCUSDT"], 3600)
        collector = service.LiveService(["BTCUSDT"], store, websocket_only=True)
        for i in range(225):
            opened = start + i * 60000
            closed = opened + 59999
            lag = lags[i] if i < len(lags) else 5
            monkeypatch.setattr(service, "utc_ms", lambda value=closed+lag: value)
            frame = dict(e="kline", s="BTCUSDT", k=dict(
                t=opened, T=closed, i="1m", x=True, o="1", h="2", l="1", c="1", v="3", n=1))
            collector._on_message(json.dumps(frame))
        assert store.db.execute("SELECT count(*) FROM final_bar").fetchone() == (225,)
        assert store.db.execute("SELECT count(*) FROM final_bar_commit_witness").fetchone() == (204,)
    original = hashlib.sha256(database.read_bytes()).hexdigest()
    grant = dict(source_root=str(root), continuity_root=str(evidence), symbols=["BTCUSDT"])
    for _ in range(2):
        with pytest.raises(ValueError, match="CONTINUOUS_FINAL_BAR_WITNESS_MISSING"):
            monitor_close_witnesses(grant, "f" * 64, close)
    [event_file] = evidence.iterdir()
    event = json.loads(event_file.read_bytes())
    assert event["missing_count"] == 21
    assert [row["receipt_minus_close_ms"] for row in event["missing"]] == lags
    assert event["qualification"] == "WAIT_CLOSE_INELIGIBLE" and event["orders"] == 0
    with pytest.raises(ValueError, match="CLOSE_SNAPSHOT_WAIT_MISSING_OR_LATE_MINUTE"):
        publish_close_snapshot(database, evidence / "snapshot.sqlite", symbol="BTCUSDT",
                               start_ms=start, close_ms=close, cutoff_ms=close+25000,
                               producer_code_sha256=PRODUCER_CODE_SHA256)
    assert not (evidence / "snapshot.sqlite").exists()
    assert hashlib.sha256(database.read_bytes()).hexdigest() == original


@pytest.mark.parametrize(("case", "reason"), [
    ("stale_run_witness", "CONTINUOUS_FINAL_BAR_WITNESS_MISSING"),
    ("missing_bar", "CONTINUOUS_FINAL_BAR_ROWS_INCOMPLETE"),
    ("off_grid_bar_with_same_count", "CONTINUOUS_FINAL_BAR_ROWS_INCOMPLETE"),
])
def test_continuity_requires_latest_run_and_consecutive_bars(tmp_path, monkeypatch, case, reason):
    from contextlib import closing

    from tools.realtime_market_feed import service
    from tools.realtime_market_feed.continuous_authority import monitor_close_witnesses

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    start = 1704153600000
    minute = 60000
    close = start + 225 * minute
    database = tmp_path / "market-feed.sqlite"
    store = service.Store(database)
    with closing(store.db) as db:
        monkeypatch.setattr(service, "utc_ms", lambda: start - 1000)
        first_run = store.begin_run(["BTCUSDT"], 3600)
        collector = service.LiveService(["BTCUSDT"], store, websocket_only=True)
        for i in range(225):
            if i == 1 and case == "stale_run_witness":
                monkeypatch.setattr(service, "utc_ms", lambda: start + minute)
                latest_run = store.begin_run(["BTCUSDT"], 3600)
                assert latest_run != first_run
            opened = start + i * minute
            closed = opened + minute - 1
            monkeypatch.setattr(service, "utc_ms", lambda value=closed + 5: value)
            frame = dict(e="kline", s="BTCUSDT", k=dict(
                t=opened, T=closed, i="1m", x=True, o="1", h="2", l="1", c="1", v="3", n=1))
            collector._on_message(json.dumps(frame))
        with db:
            if case == "missing_bar":
                db.execute("DELETE FROM final_bar WHERE open_ms=?", (start + minute,))
            if case == "off_grid_bar_with_same_count":
                db.execute("UPDATE final_bar SET open_ms=open_ms+1 WHERE open_ms=?", (start + minute,))
        if case == "stale_run_witness":
            assert db.execute(
                "SELECT run_id FROM final_bar_commit_witness WHERE open_ms=?", (start,)
            ).fetchone() == (first_run,)
            assert db.execute("SELECT count(*) FROM final_bar_commit_witness").fetchone() == (225,)

    grant = dict(source_root=str(tmp_path), continuity_root=str(evidence), symbols=["BTCUSDT"])
    with pytest.raises(ValueError, match=reason):
        monitor_close_witnesses(grant, "f" * 64, close)
    if case == "stale_run_witness":
        [event_path] = evidence.iterdir()
        assert json.loads(event_path.read_bytes())["missing"] == [
            {"open_ms": start, "receipt_minus_close_ms": 5},
        ]
    else:
        assert not list(evidence.iterdir())


def test_continuous_loop_checks_clock_again_before_each_close(monkeypatch):
    from tools.realtime_market_feed import close_pilot, continuous_authority

    step = 900000
    close = 16 * step
    attempts = []
    policy = {"forward_partition": {}, "valid_until_ms": close + 2 * step,
              "analysis": {"start_ms": 0}}
    grant = {"close_policy": "policy", "close_policy_sha256": "pin", "issued_ms": 0}
    measurement = {"schema": "aql.continuous-clock-measurement.v1",
                   "method": "W32TM_STRIPCHART", "measured_ms": close, "offset_us": 2}
    grant.update(clock_measurement="measurement", clock_measurement_sha256="digest")
    times = iter([close, close + 25000, close + step + 25000, close + 2 * step])
    monkeypatch.setattr(close_pilot, "time_ns", lambda: next(times) * 1000000)
    monkeypatch.setattr(close_pilot, "_pinned", lambda *args: policy)
    monkeypatch.setattr(continuous_authority, "authorize", lambda *args, **kwargs: grant)
    monkeypatch.setattr(continuous_authority, "read", lambda *args: measurement)
    def execute(*args, owner_grant):
        now = times_for_execution.pop(0)
        continuous_authority.check_clock(grant, now, require_fresh=True)
        attempts.append(now - 25000)

    times_for_execution = [close + 25000, close + step + 25000]
    monkeypatch.setattr(close_pilot, "run_close_tick", execute)
    close_pilot.run_continuous("policy", "pin", owner_grant=("grant", "grant-pin", None))
    assert attempts == [close]


@pytest.mark.parametrize(("age_ms", "reason"), [
    (-1, "CONTINUOUS_CLOCK_MEASUREMENT_INVALID"), (60000, None),
    (60001, "CONTINUOUS_CLOCK_MEASUREMENT_STALE"),
])
def test_continuous_clock_age_boundary(monkeypatch, age_ms, reason):
    from tools.realtime_market_feed import continuous_authority

    now = 100000
    sample = {"schema": "aql.continuous-clock-measurement.v1",
              "method": "W32TM_STRIPCHART", "measured_ms": now - age_ms, "offset_us": 2}
    monkeypatch.setattr(continuous_authority, "read", lambda *args: sample)
    grant = {"issued_ms": 0, "clock_measurement": "clock.json", "clock_measurement_sha256": "pin"}
    if reason is None:
        assert continuous_authority.check_clock(grant, now, require_fresh=True) == sample
    else:
        with pytest.raises(ValueError, match=reason):
            continuous_authority.check_clock(grant, now, require_fresh=True)


def test_automatic_clock_receipt_requires_fresh_bound_low_uncertainty(monkeypatch):
    from tools.realtime_market_feed import clock_receipt as clock

    close = 1800000
    wall = close * 1000000
    wall_times = iter((wall, wall + 4_000_000))
    mono_times = iter((0, 4_000_001))
    monkeypatch.setattr(clock, "time_ns", lambda: next(wall_times))
    monkeypatch.setattr(clock, "monotonic_ns", lambda: next(mono_times))
    monkeypatch.setattr(clock, "fetch", lambda url, nonce: {
        "nonce": nonce, "unix_time_us": close * 1000 + 2100,
    })
    source = {"method": clock.METHOD, "url": "https://time.example.test/utc"}
    receipt = clock.acquire(source, "grant", "source", close)
    scope = dict(grant_pin="grant", source_pin="source", close_ms=close, issued_ms=0,
                 now_ms=close + 60004)
    clock.verify(receipt, **scope)
    with pytest.raises(ValueError, match="UNBOUND"):
        clock.verify(None, **scope)
    with pytest.raises(ValueError, match="UNBOUND"):
        clock.verify({**receipt, "nonce": "malformed"}, **scope)
    for change in ({"grant_pin": "other"}, {"source_pin": "other"}, {"close_ms": close + 900000}):
        with pytest.raises(ValueError, match="UNBOUND"):
            clock.verify(receipt, **{**scope, **change})
    with pytest.raises(ValueError, match="STALE"):
        clock.verify(receipt, **{**scope, "now_ms": close + 60005})
    with pytest.raises(ValueError, match="OFFSET_TOO_HIGH"):
        clock.verify({**receipt, "offset_us": 9999}, **scope)


def test_v2_authorization_acquires_two_distinct_durable_close_receipts(tmp_path, monkeypatch):
    from tools.realtime_market_feed import clock_receipt, continuous_authority as authority
    from tools.realtime_market_feed.forward_research import _canonical, _sha
    from tools.realtime_market_feed.close_io import write_immutable

    source, controls, evidence = (tmp_path / name for name in ("source", "controls", "evidence"))
    for path in (source, controls, evidence):
        path.mkdir()
    end = 1800000
    policy = {
        "schema": "aql.forward.close-pilot-policy.v1", "trading_authority": "NONE",
        "valid_until_ms": 5 * 900000, "source_database": str(source / "market-feed.sqlite"),
        "staging_root": str(tmp_path / "staging"), "forward_partition": {},
        "job": {"output_root": str(tmp_path / "output"),
                "research_database": str(tmp_path / "research" / "scratch.sqlite")},
        "analysis": {"symbol": "BTCUSDT", "bar_count": 15,
                     "expected_ws_producer_code_sha256": PRODUCER_CODE_SHA256,
                     "expected_rest_producer_code_sha256": None},
    }
    config = {"method": clock_receipt.METHOD, "url": "https://time.example.test/utc"}
    grant = {
        "schema": "aql.continuous-ws-owner-grant.v2", "symbols": ["BTCUSDT"],
        "producer_sha256": PRODUCER_CODE_SHA256, "source_root": str(source),
        "continuity_root": str(evidence), "stop_file": str(controls / "stop"),
        "close_policy": str(controls / "policy.json"), "close_policy_sha256": _sha(policy),
        "clock_measurement": str(controls / "source.json"), "clock_measurement_sha256": _sha(config),
        "issued_ms": 0, "expires_ms": policy["valid_until_ms"], "previous_sha256": None,
        "owner_reference": "GENERATED", "stop_authority_reference": "GENERATED",
        "trading_authority": "NONE",
    }
    grant_path = controls / "grant.json"
    for path, document in ((grant_path, grant), (Path(grant["close_policy"]), policy),
                           (Path(grant["clock_measurement"]), config)):
        write_immutable(path, _canonical(document))

    def authorize_close(close):
        walls = iter((close * 1000000, close * 1000000 + 4000000))
        monotonic = iter((0, 4000001))
        monkeypatch.setattr(clock_receipt, "time_ns", lambda: next(walls))
        monkeypatch.setattr(clock_receipt, "monotonic_ns", lambda: next(monotonic))
        monkeypatch.setattr(authority, "time_ns", lambda: (close + 5) * 1000000)
        monkeypatch.setattr(clock_receipt, "fetch", lambda url, nonce: {
            "nonce": nonce, "unix_time_us": close * 1000 + 2000,
        })
        return authority.authorize(grant_path, _sha(grant), now_ms=close, preflight=False,
                                   require_fresh=True, close_ms=close)

    assert authorize_close(end) == grant
    assert authorize_close(end + 900000) == grant
    receipts = [json.loads(path.read_bytes()) for path in evidence.glob("clock-receipt-*.json")]
    assert {row["close_ms"] for row in receipts} == {end, end + 900000}
    assert all(row["grant_sha256"] == _sha(grant) for row in receipts)
    assert len({row["nonce"] for row in receipts}) == 2

    monkeypatch.setattr(authority, "write_immutable", lambda *args: None)
    with pytest.raises(OSError):
        authorize_close(end + 1800000)


@pytest.mark.parametrize("jump", [False, True])
def test_clock_v2_close_execution_and_cutoff_handoff(tmp_path, monkeypatch, jump):
    run_generated_close(tmp_path, monkeypatch, automatic=True, jump=jump)


def test_clock_https_transport_boundaries(tmp_path, monkeypatch):
    import ssl
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.error import HTTPError, URLError
    from tools.pit_oos_readiness.proof import openssl_path
    from tools.realtime_market_feed import clock_receipt as clock

    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run([openssl_path(), "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(key), "-out", str(cert), "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                   check=True, capture_output=True)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = self.path.split("?", 1)[0]
            if route == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/valid")
                self.end_headers()
                return
            if route == "/timeout":
                time.sleep(1.2)
                return
            raw = b"x" * 513 if route == "/large" else b'{"unix_time_us":1}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"https://localhost:{server.server_port}"
        try:
            with pytest.raises(URLError) as rejected:
                clock.fetch(base + "/valid", "nonce")
            assert isinstance(rejected.value.reason, ssl.SSLCertVerificationError)
            monkeypatch.setenv("SSL_CERT_FILE", str(cert))
            # Explicitly use a trusted local cert on hosts whose store ignores SSL_CERT_FILE.
            trusted = ssl.create_default_context(cafile=str(cert))
            monkeypatch.setattr(ssl, "_create_default_https_context", lambda: trusted)
            monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
            monkeypatch.setenv("no_proxy", "")
            assert clock.fetch(base + "/valid", "nonce") == {"unix_time_us": 1}
            with pytest.raises(HTTPError, match="302"):
                clock.fetch(base + "/redirect", "nonce")
            with pytest.raises(ValueError, match="RESPONSE_SCOPE"):
                clock.fetch(base + "/large", "nonce")
            with pytest.raises(TimeoutError):
                clock.fetch(base + "/timeout", "nonce")
        finally:
            server.shutdown()
            thread.join(timeout=3)
