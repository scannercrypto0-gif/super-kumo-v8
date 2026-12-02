"""Renew one exact continuous WebSocket scope without repinning individual closes."""
from contextlib import closing
from pathlib import Path
import sqlite3
from time import time_ns

from tools.realtime_market_feed import clock_receipt

from tools.realtime_market_feed.close_io import exclusive, read, write_immutable
from tools.realtime_market_feed.forward_research import STEP_MS, _canonical, _is_under, _need, _sha, _sha_bytes
from tools.realtime_market_feed.native_consumers import _safe_generated_database, _safe_generated_path
from tools.realtime_market_feed import service

FIELDS = {
    "schema", "symbols", "producer_sha256", "close_policy", "close_policy_sha256",
    "source_root", "stop_file", "owner_reference", "stop_authority_reference",
    "issued_ms", "expires_ms", "previous_sha256", "trading_authority",
    "clock_measurement", "clock_measurement_sha256", "continuity_root",
}


MAX_OFFSET_US = clock_receipt.MAX_OFFSET_US
MAX_CLOCK_AGE_MS = clock_receipt.MAX_CLOCK_AGE_MS
MINUTE_MS = 60_000


def check_clock(grant, now_ms, *, require_fresh):
    """Accept a bounded, pinned measurement injected by the operator."""
    try:
        value = read(grant["clock_measurement"], grant["clock_measurement_sha256"])
    except (OSError, ValueError) as exc:
        raise ValueError("CONTINUOUS_CLOCK_MEASUREMENT_UNAVAILABLE") from exc
    _need(type(value) is dict and set(value) == {"schema", "method", "measured_ms", "offset_us"}
          and value["schema"] == "aql.continuous-clock-measurement.v1"
          and value["method"] in {"W32TM_STRIPCHART", "INJECTED_INDEPENDENT_TIME_REFERENCE"}
          and type(value["measured_ms"]) is int
          and type(value["offset_us"]) is int
          and grant["issued_ms"] <= value["measured_ms"] <= now_ms,
          "CONTINUOUS_CLOCK_MEASUREMENT_INVALID")
    _need(abs(value["offset_us"]) < MAX_OFFSET_US, "CONTINUOUS_CLOCK_OFFSET_TOO_HIGH")
    if require_fresh:
        _need(now_ms - value["measured_ms"] <= MAX_CLOCK_AGE_MS,
              "CONTINUOUS_CLOCK_MEASUREMENT_STALE")
    return value


def authorize(path, pin, *, now_ms, previous=None, preflight=True, require_fresh=False, close_ms=None, clock_evidence=None):
    """Return one immutable, renewable owner grant and its exact close policy.

    References identify the decisions retained by the project owner. Possessing
    this document does not grant owner or delegated stop authority.
    """
    grant = read(path, pin)
    _need(type(grant) is dict and set(grant) == FIELDS
          and grant["schema"] in {"aql.continuous-ws-owner-grant.v1",
                                  "aql.continuous-ws-owner-grant.v2"}
          and grant["symbols"] == ["BTCUSDT"]
          and grant["trading_authority"] == "NONE"
          and grant["producer_sha256"] == _sha_bytes(Path(service.__file__).read_bytes())
          and all(type(grant[k]) is int for k in ("issued_ms", "expires_ms",))
          and grant["issued_ms"] <= now_ms < grant["expires_ms"]
          and grant["expires_ms"] % STEP_MS == 0
          and all(type(grant[k]) is str and 0 < len(grant[k].strip()) <= 1024
                  for k in ("owner_reference", "stop_authority_reference")),
          "CONTINUOUS_OWNER_SCOPE")
    stop = _safe_generated_path(grant["stop_file"], generated=False)
    _need(stop.parent.is_dir() and not stop.exists(), "CONTINUOUS_OWNER_STOPPED")
    if previous is None:
        _need(grant["previous_sha256"] is None, "CONTINUOUS_RENEWAL_PREVIOUS_REQUIRED")
    else:
        old_path, old_pin = previous
        old = read(old_path, old_pin)
        _need(set(old) == FIELDS and grant["previous_sha256"] == old_pin
              and old["issued_ms"] <= grant["issued_ms"] <= old["expires_ms"] <= now_ms
              and old["expires_ms"] < grant["expires_ms"]
              and all(grant[k] == old[k] for k in FIELDS - {
                  "issued_ms", "expires_ms", "previous_sha256", "close_policy_sha256", "close_policy",
                  "clock_measurement", "clock_measurement_sha256"})
              and (grant["clock_measurement_sha256"] == old["clock_measurement_sha256"]
                   if grant["schema"] == "aql.continuous-ws-owner-grant.v2"
                   else grant["clock_measurement_sha256"] != old["clock_measurement_sha256"]),
              "CONTINUOUS_RENEWAL_SCOPE")
    policy = read(grant["close_policy"], grant["close_policy_sha256"])
    source = _safe_generated_path(grant["source_root"], generated=False).resolve()
    historical = Path("E:/ATLAS/DataWarehouse")
    _need(source.is_dir() and not _is_under(source, historical), "CONTINUOUS_OWNER_SOURCE_ROOT")
    _need(policy.get("schema") == "aql.forward.close-pilot-policy.v1"
          and policy.get("trading_authority") == "NONE"
          and policy.get("valid_until_ms") == grant["expires_ms"]
          and Path(policy["source_database"]).resolve() == source / "market-feed.sqlite"
          and policy["analysis"]["symbol"] == grant["symbols"][0]
          and policy["analysis"]["bar_count"] == 15
          and policy["analysis"]["expected_ws_producer_code_sha256"] == grant["producer_sha256"]
          and policy["analysis"]["expected_rest_producer_code_sha256"] is None
          and isinstance(policy.get("forward_partition"), dict), "CONTINUOUS_CLOSE_POLICY_SCOPE")
    if previous is not None:
        old_policy = read(old["close_policy"], old["close_policy_sha256"])
        _need({k: v for k, v in policy.items() if k != "valid_until_ms"}
              == {k: v for k, v in old_policy.items() if k != "valid_until_ms"},
              "CONTINUOUS_RENEWAL_POLICY_DRIFT")
    automatic = grant["schema"] == "aql.continuous-ws-owner-grant.v2"
    root = _safe_generated_path(grant["continuity_root"], generated=False)
    protected = (source, Path(policy["staging_root"]), Path(policy["job"]["output_root"]),
                 Path(policy["job"]["research_database"]).parent,
                 Path(path).parent, Path(grant["clock_measurement"]).parent)
    _need(root.is_dir() and all(not _is_under(root, parent) and not _is_under(parent, root)
                                  for parent in protected), "CONTINUOUS_EVIDENCE_ROOT_SCOPE")
    if automatic:
        config = read(grant["clock_measurement"], grant["clock_measurement_sha256"])
        clock_receipt.validate_source(config)
        if preflight or require_fresh:
            _need(close_ms is None if preflight else type(close_ms) is int and close_ms % STEP_MS == 0,
                  "CONTINUOUS_CLOCK_CLOSE_SCOPE")
            sample = clock_receipt.acquire(config, pin, grant["clock_measurement_sha256"], close_ms)
            verified_at = time_ns() // 1_000_000
            _need(verified_at < grant["expires_ms"] and not stop.exists(),
                  "CONTINUOUS_OWNER_SCOPE_OR_STOPPED")
            binding = dict(grant_pin=pin, source_pin=grant["clock_measurement_sha256"],
                           close_ms=close_ms, issued_ms=grant["issued_ms"], now_ms=verified_at)
            clock_receipt.verify(sample, **binding)
            receipt_path = root / f"clock-receipt-{_sha(sample)}.json"
            write_immutable(receipt_path, _canonical(sample))
            persisted = read(receipt_path, _sha(sample))
            binding["now_ms"] = time_ns() // 1_000_000
            _need(binding["now_ms"] < grant["expires_ms"] and not stop.exists(),
                  "CONTINUOUS_OWNER_SCOPE_OR_STOPPED")
            clock_receipt.verify(persisted, **binding)
            if clock_evidence is not None:
                clock_evidence.append(persisted)
        return grant
    clock = check_clock(grant, now_ms, require_fresh=preflight or require_fresh)
    if preflight:
        evidence = dict(
            schema="aql.continuous-clock-preflight.v1", grant_sha256=pin,
            measurement_sha256=grant["clock_measurement_sha256"], **{
                key: clock[key] for key in ("method", "measured_ms", "offset_us")},
            max_absolute_offset_us_exclusive=MAX_OFFSET_US, orders=0, trading_authority="NONE",
        )
        write_immutable(root / f"clock-{pin}.json", _canonical(evidence))
    return grant


def monitor_close_witnesses(grant, grant_pin, close_ms):
    """Compare one fixed-size close window without mutating the feed database."""
    _need(type(close_ms) is int and close_ms >= 15 * STEP_MS and close_ms % STEP_MS == 0,
          "CONTINUOUS_WITNESS_WINDOW")
    database = _safe_generated_database(
        Path(grant["source_root"]) / "market-feed.sqlite", generated=False)
    begin = close_ms - 15 * STEP_MS
    expected_opens = list(range(begin, close_ms, MINUTE_MS))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute(
            """SELECT bar.open_ms, bar.received_ms - bar.close_ms, witness.run_id
               FROM final_bar AS bar
               LEFT JOIN final_bar_commit_witness AS witness
                 ON witness.symbol=bar.symbol AND witness.interval=bar.interval
                 AND witness.open_ms=bar.open_ms
                 AND witness.run_id=(
                   SELECT run_id FROM service_run ORDER BY started_ms DESC, rowid DESC LIMIT 1
                 )
               WHERE bar.symbol=? AND bar.interval='1m' AND bar.open_ms>=?
                 AND bar.open_ms<?
               ORDER BY bar.open_ms LIMIT 226""",
            (grant["symbols"][0], begin, close_ms),
        ).fetchall()
    _need([opened for opened, _, _ in rows] == expected_opens,
          "CONTINUOUS_FINAL_BAR_ROWS_INCOMPLETE")
    missing = [dict(open_ms=opened, receipt_minus_close_ms=lag)
               for opened, lag, run_id in rows if run_id is None]
    if not missing:
        return
    event = dict(
        schema="aql.continuity-event.v1", kind="FINAL_BAR_COMMIT_WITNESS_MISSING",
        grant_sha256=grant_pin, symbol=grant["symbols"][0], start_ms=begin, close_exclusive_ms=close_ms,
        expected_minutes=len(expected_opens), missing_count=len(missing), missing=missing,
        qualification="WAIT_CLOSE_INELIGIBLE", orders=0, trading_authority="NONE",
    )
    path = Path(grant["continuity_root"]) / f"witness-skip-{close_ms}-{_sha(event)}.json"
    write_immutable(path, _canonical(event))
    raise ValueError("CONTINUOUS_FINAL_BAR_WITNESS_MISSING")


def authorized_close_tick(grant_path, grant_pin, *, now_ms, previous=None, preflight=True):
    from tools.realtime_market_feed.close_pilot import run_close_tick

    grant = authorize(grant_path, grant_pin, now_ms=now_ms, previous=previous,
                      preflight=preflight)
    if grant["schema"] == "aql.continuous-ws-owner-grant.v1" and not preflight:
        check_clock(grant, now_ms, require_fresh=True)
    return run_close_tick(grant["close_policy"], grant["close_policy_sha256"],
                          owner_grant=(grant_path, grant_pin, previous))


def main():
    """Own the WebSocket process for the same grant that controls rolling closes."""
    import argparse
    import subprocess
    import sys
    from time import sleep, time_ns

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grant", type=Path)
    parser.add_argument("grant_sha256")
    parser.add_argument("--previous-grant", nargs=2, metavar=("PATH", "SHA256"))
    args = parser.parse_args()
    now = lambda: time_ns() // 1_000_000
    grant = authorize(args.grant, args.grant_sha256, now_ms=now(), previous=args.previous_grant)
    common = [sys.executable, "-B", "-m"]
    collector = common + ["tools.realtime_market_feed.service", "--websocket-only", "--root",
                          grant["source_root"], "--symbols", ",".join(grant["symbols"])]
    close = common + ["tools.realtime_market_feed.close_pilot", grant["close_policy"],
                      grant["close_policy_sha256"], "--continuous", "--owner-grant",
                      str(args.grant), args.grant_sha256]
    if args.previous_grant:
        close.extend(["--previous-grant", *args.previous_grant])
    with exclusive(Path(grant["source_root"])):
        supervise(collector, close, grant, args, now, subprocess, sleep)


def supervise(collector, close, grant, args, now, subprocess, sleep):
    workers = []
    try:
        workers.append(subprocess.Popen(collector))
        workers.append(subprocess.Popen(close))
        while all(worker.poll() is None for worker in workers):
            try:
                authorize(args.grant, args.grant_sha256, now_ms=now(), previous=args.previous_grant, preflight=False)
            except ValueError as exc:
                if str(exc) == "CONTINUOUS_OWNER_STOPPED" or now() >= grant["expires_ms"]:
                    return
                raise
            sleep(1)
        if any(worker.poll() not in (None, 0) for worker in workers):
            raise SystemExit("CONTINUOUS_WORKER_FAILED")
    finally:
        for worker in reversed(workers):
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()


if __name__ == "__main__":
    main()
