"""One authorized close tick, from source snapshot to durable Secretary WAIT."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic_ns, sleep, time_ns

from tools.atlas_holdout import HOLDOUT_START_MS

from tools.realtime_market_feed.close_io import exclusive, write_immutable
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed.close_dispatch import _pinned, dispatch_close, valid_forward_partition
from tools.realtime_market_feed.close_snapshot import publish_close_snapshot
from tools.realtime_market_feed.native_consumers import _safe_generated_path


def _write_json(path, value):
    raw = fr._canonical(value)
    write_immutable(path, raw)
    return sha256(raw).hexdigest()


def run_close_tick(policy_path, expected_policy_sha256, *, fixed_close=False, owner_grant=None):
    policy = _pinned(policy_path, expected_policy_sha256)
    fields = {
        "schema", "source_database", "staging_root", "analysis", "job",
        "rights_reference", "custody_reference", "valid_until_ms", "trading_authority",
    }
    fr._need(type(policy) is dict and (set(policy) == fields or set(policy) == fields | {"forward_partition"})
        and policy["schema"] == "aql.forward.close-pilot-policy.v1"
        and policy["trading_authority"] == "NONE"
        and all(type(policy[k]) is str and 0 < len(policy[k].strip()) <= 1024
                for k in ("rights_reference", "custody_reference")), "CLOSE_PILOT_POLICY")
    a = dict(policy["analysis"])
    job = dict(policy["job"])
    partition = policy.get("forward_partition")
    fr._need(type(a) is dict and set(a) == {
        "symbol", "start_ms", "bar_count", "config", "expected_config_sha256",
        "expected_ws_producer_code_sha256", "expected_rest_producer_code_sha256",
        "baseline_root", "dependency_root", "warehouse_root",
    } and type(job) is dict and set(job) == {
        "research_database", "output_root", "context_file", "context_sha256",
        "context_registry_sha256", "context_end_ms", "holdout_start_ms",
    }, "CLOSE_PILOT_FIELDS")
    begin = a["start_ms"]
    count = a["bar_count"]
    fr._need(a["symbol"] == "BTCUSDT" and type(begin) is int and begin >= 0
             and begin % fr.STEP_MS == 0 and type(count) is int and 8 <= count <= 96
             and type(job["holdout_start_ms"]) is int
             and job["holdout_start_ms"] == HOLDOUT_START_MS, "CLOSE_PILOT_CONTEXT_SCOPE")
    if partition is None:
        fr._need(job["context_end_ms"] == begin <= job["holdout_start_ms"],
                 "CLOSE_PILOT_CONTEXT_SCOPE")
    else:
        fr._need(valid_forward_partition(partition, begin, job["holdout_start_ms"])
                 and count == 15 and all(job[key] is None for key in (
                     "context_file", "context_sha256", "context_registry_sha256", "context_end_ms")),
                 "CLOSE_PILOT_PARTITION_SCOPE")
        fr._validated_config(a["config"], a["expected_config_sha256"], a["symbol"], begin,
                             count, fr._sha_bytes(Path(fr.__file__).read_bytes()))
    rolling = partition is not None and not fixed_close
    fr._need(rolling == (owner_grant is not None), "CLOSE_PILOT_ROLLING_GRANT_REQUIRED")
    close = begin + count * fr.STEP_MS
    first_clock = monotonic_ns()
    cutoff = time_ns() // 1_000_000
    uncertainty = (monotonic_ns() - first_clock + 999999) // 1000000
    fr._need(type(policy["valid_until_ms"]) is int and cutoff < policy["valid_until_ms"]
             and uncertainty <= 2000, "CLOSE_PILOT_CLOCK_OR_EXPIRY")
    if fixed_close:
        fr._need(cutoff < close + fr.STEP_MS, "FIRST_CLOSE_TARGET_MISSED")
    if rolling:
        from tools.realtime_market_feed.continuous_authority import authorize, monitor_close_witnesses

        grant_path, grant_pin, previous = owner_grant
        receipts = []
        authority = authorize(grant_path, grant_pin, now_ms=cutoff, previous=previous,
                              require_fresh=True, preflight=False, close_ms=cutoff // fr.STEP_MS * fr.STEP_MS,
                              clock_evidence=receipts)
        fr._need(authority["close_policy"] == str(policy_path)
                 and authority["close_policy_sha256"] == expected_policy_sha256,
                 "CONTINUOUS_OWNER_POLICY_PIN")
        latest = cutoff // fr.STEP_MS * fr.STEP_MS
        if authority.get("schema") == "aql.continuous-ws-owner-grant.v2":
            from tools.realtime_market_feed.clock_receipt import verify_handoff

            before = monotonic_ns()
            wall = time_ns()
            after = monotonic_ns()
            fr._need(len(receipts) == 1, "CONTINUOUS_CLOCK_RECEIPT_UNBOUND")
            verify_handoff(receipts[0], wall_ns=wall, before_ns=before, after_ns=after)
            cutoff = wall // 1_000_000
            uncertainty = (after - before + 999999) // 1000000
            fr._need(uncertainty <= 2000 and cutoff // fr.STEP_MS * fr.STEP_MS == latest
                     and cutoff < policy["valid_until_ms"], "CONTINUOUS_CLOCK_CLOSE_DRIFT")
        if latest >= close:
            close = latest
            begin = close - count * fr.STEP_MS
            a["start_ms"] = begin
            a["config"] = {**a["config"], "window_start_ms": begin}
            a["expected_config_sha256"] = fr._sha(a["config"])
    if cutoff < close:
        return {"status": "WAIT_CLOSE_NOT_FINAL", "close_exclusive_ms": close, "orders": 0}
    if rolling:
        monitor_close_witnesses(authority, grant_pin, close)
    stage = _safe_generated_path(policy["staging_root"], generated=False)
    source = _safe_generated_path(policy["source_database"], generated=False)
    output = _safe_generated_path(job["output_root"], generated=False)
    if partition is not None and source.drive.upper() == "E:":
        fr._need(not fr._is_under(source, Path("E:/ATLAS/DataWarehouse")),
                 "CLOSE_PILOT_HISTORICAL_WAREHOUSE_DENIED")
    fr._need(not any(fr._is_under(x, y) or fr._is_under(y, x)
                       for x, y in ((stage, output), (stage, source.parent), (output, source.parent))),
             "CLOSE_PILOT_SOURCE_OUTPUT_COLLISION")
    slot = _safe_generated_path(stage / expected_policy_sha256, generated=False)
    if partition is not None:
        # Isolate each rolling close and its disposable projection store.
        slot = slot / str(close)
        scratch = _safe_generated_path(job["research_database"], generated=False)
        job["research_database"] = str(scratch.with_name(f"{scratch.stem}-{close}{scratch.suffix}"))
        job["forward_partition"] = partition
    slot.mkdir(parents=True, exist_ok=True)
    with exclusive(slot):
        done = slot / "completed.json"
        if done.exists():
            completed = _pinned(done, sha256(done.read_bytes()).hexdigest())
            evidence = completed["evidence"]
            downstream = _pinned(evidence["dispatch_file"], evidence["dispatch_sha256"])
            fr._need(completed["policy_sha256"] == expected_policy_sha256
                     and downstream["slot"] == {"symbol": a["symbol"], "close_exclusive_ms": close}
                     and downstream["secretary_sha256"] == evidence["secretary_sha256"]
                     and downstream["secretary_status"] == "WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW"
                     and downstream["trading_authority"] == "NONE" and downstream["orders"] == 0,
                     "CLOSE_PILOT_REPLAY_DRIFT")
            return evidence
        known_job = slot / "job.json"
        if known_job.exists():
            job_pin = sha256(known_job.read_bytes()).hexdigest()
        else:
            clock_path = slot / "decision-clock.json"
            if clock_path.exists():
                clock = _pinned(clock_path, sha256(clock_path.read_bytes()).hexdigest())
                cutoff, uncertainty = clock["cutoff_ms"], clock["uncertainty_ms"]
            else:
                fr._need(cutoff - close <= a["config"]["max_signal_lag_ms"], "CLOSE_PILOT_STALE_CLOSE")
                _write_json(clock_path, {"cutoff_ms": cutoff, "uncertainty_ms": uncertainty})
            fr._warehouse_api(a["warehouse_root"])
            snapshot = slot / "feed.sqlite"
            result = publish_close_snapshot(source, snapshot, symbol=a["symbol"], start_ms=begin,
                        close_ms=close, cutoff_ms=cutoff,
                        producer_code_sha256=a["expected_ws_producer_code_sha256"])
            scope = {
                "schema": "aql.forward.native-run-authority.v1",
                "source_class": "BINANCE_SPOT_PUBLIC_WEBSOCKET",
                "rights_reference": policy["rights_reference"],
                "custody_reference": policy["custody_reference"],
                "feed_database": str(snapshot), "feed_sha256": result["sha256"],
                "output_root": str(output), "symbol": a["symbol"], "start_ms": begin,
                "end_ms": cutoff, "valid_until_ms": policy["valid_until_ms"],
                "producer_sha256": a["expected_ws_producer_code_sha256"],
                "config_sha256": a["expected_config_sha256"], "trading_authority": "NONE",
            }
            # The authority is a derived child of the external pilot policy.
            # These immutable files keep the cutoff and source pin across retry.
            authority = slot / "source-authority.json"
            authority_pin = _write_json(authority, scope)
            job_pin = _write_json(known_job, {
                "schema": "aql.forward.close-job.v1", **job,
                "feed_database": str(snapshot), "authorization_file": str(authority),
                "authorization_sha256": authority_pin,
                "analysis": {**a, "decision_cutoff_ms": cutoff, "clock_evidence": {
                    "schema": "atlas.realtime-market-feed.validated-clock.v1",
                    "method": "WALL_MONOTONIC_BRACKET_V1", "observed_at_ms": cutoff,
                    "uncertainty_ms": uncertainty,
                }},
            })
        fr._load_kernel(a['baseline_root'], a['dependency_root'])
        import research_wp_r0

        local_exports = str(Path(__file__).resolve().parents[2] / 'research_wp_r0')
        if local_exports not in research_wp_r0.__path__:
            research_wp_r0.__path__.append(local_exports)
        dispatched = dispatch_close(known_job, job_pin)
        dispatch_file = output / fr._sha(dispatched["slot"]) / "dispatch.json"
        evidence = {"status": "FORWARD_CLOSE_RESEARCH_COMPLETED",
                    "dispatch_file": str(dispatch_file), "dispatch_sha256": fr._sha(dispatched),
                    "secretary_sha256": dispatched["secretary_sha256"],
                    "secretary_status": dispatched["secretary_status"], "orders": 0,
                    "trading_authority": "NONE"}
        _write_json(done, {"policy_sha256": expected_policy_sha256, "evidence": evidence})
        return evidence


def run_continuous(policy_path, expected_policy_sha256, *, owner_grant):
    """Run a pinned forward policy without replaying missed market slots."""
    policy = _pinned(policy_path, expected_policy_sha256)
    fr._need(type(policy) is dict and "forward_partition" in policy
             and type(policy.get("valid_until_ms")) is int, "CLOSE_CONTINUOUS_POLICY")
    last_tick = None
    from tools.realtime_market_feed.continuous_authority import authorize
    grant_path, grant_pin, previous = owner_grant
    authority = authorize(grant_path, grant_pin, now_ms=time_ns() // 1_000_000, previous=previous)
    fr._need(authority["close_policy"] == str(policy_path)
             and authority["close_policy_sha256"] == expected_policy_sha256,
             "CONTINUOUS_OWNER_POLICY_PIN")
    while True:
        now = time_ns() // 1_000_000
        if now >= policy["valid_until_ms"]:
            print(json.dumps({"status": "STOP_FORWARD_POLICY_EXPIRED", "orders": 0}), flush=True)
            return
        try:
            authority = authorize(grant_path, grant_pin, now_ms=now, previous=previous, preflight=False)
        except ValueError as exc:
            if str(exc) != "CONTINUOUS_OWNER_STOPPED":
                raise
            print(json.dumps({"status": str(exc), "orders": 0, "trading_authority": "NONE"}), flush=True)
            return
        fr._need(authority["close_policy"] == str(policy_path)
                 and authority["close_policy_sha256"] == expected_policy_sha256,
                 "CONTINUOUS_OWNER_POLICY_PIN")
        close = now // fr.STEP_MS * fr.STEP_MS
        if close == last_tick or now < close + 25000:
            sleep(1)
            continue
        last_tick = close
        try:
            result = run_close_tick(policy_path, expected_policy_sha256, owner_grant=owner_grant)
        except ValueError as exc:
            if str(exc) not in {"CLOSE_SNAPSHOT_WAIT_MISSING_OR_LATE_MINUTE",
                                "CLOSE_SNAPSHOT_OPEN_GAP", "CLOSE_PILOT_STALE_CLOSE",
                                "CONTINUOUS_FINAL_BAR_WITNESS_MISSING",
                                "CONTINUOUS_FINAL_BAR_ROWS_INCOMPLETE",
                                "CONTINUOUS_CLOCK_MEASUREMENT_STALE"}:
                raise
            result = {"status": "WAIT_CLOSE_INELIGIBLE", "reason": str(exc),
                      "close_exclusive_ms": close, "orders": 0}
        print(json.dumps(result, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("policy_sha256")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--continuous", action="store_true")
    mode.add_argument("--fixed-close", action="store_true")
    parser.add_argument("--owner-grant", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--previous-grant", nargs=2, metavar=("PATH", "SHA256"))
    args = parser.parse_args()
    if args.continuous and not args.owner_grant:
        parser.error("--continuous requires --owner-grant PATH SHA256")
    if (args.owner_grant or args.previous_grant) and not args.continuous:
        parser.error("owner grants are scoped to --continuous")
    try:
        if args.continuous:
            run_continuous(args.policy, args.policy_sha256,
                           owner_grant=(*args.owner_grant, args.previous_grant))
            return
        result = run_close_tick(args.policy, args.policy_sha256, fixed_close=args.fixed_close)
    except (ValueError, OSError) as exc:
        parser.exit(2, str(exc) + "\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
