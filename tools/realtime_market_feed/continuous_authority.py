"""Renew one exact continuous WebSocket scope without repinning individual closes."""
from pathlib import Path

from tools.realtime_market_feed.close_io import exclusive, read
from tools.realtime_market_feed.forward_research import STEP_MS, _is_under, _need, _sha_bytes
from tools.realtime_market_feed.native_consumers import _safe_generated_path
from tools.realtime_market_feed import service

FIELDS = {
    "schema", "symbols", "producer_sha256", "close_policy", "close_policy_sha256",
    "source_root", "stop_file", "owner_reference", "stop_authority_reference",
    "issued_ms", "expires_ms", "previous_sha256", "trading_authority",
}


def authorize(path, pin, *, now_ms, previous=None):
    """Return one immutable, renewable owner grant and its exact close policy."""
    grant = read(path, pin)
    _need(type(grant) is dict and set(grant) == FIELDS
          and grant["schema"] == "aql.continuous-ws-owner-grant.v1"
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
                  "issued_ms", "expires_ms", "previous_sha256", "close_policy_sha256", "close_policy"}),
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
    return grant


def authorized_close_tick(grant_path, grant_pin, *, now_ms, previous=None):
    from tools.realtime_market_feed.close_pilot import run_close_tick

    grant = authorize(grant_path, grant_pin, now_ms=now_ms, previous=previous)
    return run_close_tick(grant["close_policy"], grant["close_policy_sha256"])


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
                authorize(args.grant, args.grant_sha256, now_ms=now(), previous=args.previous_grant)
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
