"""Create the owner-local, expiry-bound first-close policy (no market I/O)."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

PRODUCER = "ec216c43377d4cef30aaa4f2d53af2a5b0fa31150a932720967a0a1d6dd726c1"
ADAPTER = "261210e85c0a546b8ea876fcb930914e3458766a4f082ebe8d9f65e756057121"


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("date", choices=("2026-11-30", "2026-12-01", "2026-12-02"))
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    suffix = args.date.replace("-", "") + ("-0930" if args.date == "2026-11-30" else "")
    if args.root.name != f"ForwardFirstClose-{suffix}":
        parser.error("FIRST_CLOSE_ROOT_SLOT_MISMATCH")
    time_utc = "T09:30:00" if args.date == "2026-11-30" else "T00:00:00"
    start = int(datetime.fromisoformat(args.date + time_utc).replace(tzinfo=timezone.utc).timestamp() * 1000)
    if datetime.now(timezone.utc).timestamp() * 1000 >= start + 13_500_000:
        parser.error("FIRST_CLOSE_TARGET_ALREADY_CLOSED")
    for file, expected in (("service.py", PRODUCER), ("forward_research.py", ADAPTER)):
        source = root / "release" / "tools" / "realtime_market_feed" / file
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            parser.error(f"RELEASE_BYTES_MISMATCH: {file}")
    rights = input("Approved source-rights reference: ").strip()
    custody = input("Approved source custody reference: ").strip()
    if not all(0 < len(value) <= 1024 for value in (rights, custody)):
        parser.error("ACTUAL_RIGHTS_AND_CUSTODY_REQUIRED")
    scratch = Path(tempfile.gettempdir()) / f"ATLAS-FirstClose-{root.name}"
    scratch.mkdir(exist_ok=True)
    config = dict(adapter_code_sha256=ADAPTER, bar_count=15, max_age_ms=120000,
                  max_signal_lag_ms=60000, schema="atlas.realtime-market-feed.forward-analysis-config.v1",
                  strategy_definition_sha256="bab9bac7e8cbb6dca5db21ba685a5027d2f197babbc2ec7c60468233a724aabf",
                  symbol="BTCUSDT", window_start_ms=start)
    config_sha = hashlib.sha256(encode(config)).hexdigest()
    policy = dict(
        schema="aql.forward.close-pilot-policy.v1",
        source_database=str(root / "source" / "market-feed.sqlite"),
        staging_root=str(root / "staging"),
        analysis=dict(symbol="BTCUSDT", start_ms=start, bar_count=15, config=config,
                      expected_config_sha256=config_sha, expected_ws_producer_code_sha256=PRODUCER,
                      expected_rest_producer_code_sha256=None, baseline_root=str(root / "baseline"),
                      dependency_root=str(root / "kernel"), warehouse_root=str(root / "warehouse-code")),
        job=dict(research_database=str(scratch / "close.sqlite"), output_root=str(root / "output"),
                 context_file=None, context_sha256=None, context_registry_sha256=None, context_end_ms=None,
                 holdout_start_ms=1795392000000),
        forward_partition=dict(dataset_id=f"ATLAS-FORWARD-BTCUSDT-{root.name.removeprefix('ForwardFirstClose-')}",
                               earliest_open_ms=start),
        rights_reference=rights, custody_reference=custody,
        valid_until_ms=start + 13_560_000, trading_authority="NONE",
    )
    filename = root / "first-close-policy.json"
    data = encode(policy)
    with filename.open("xb") as file:
        file.write(data)
    print(f"POLICY={filename}")
    print(f"LOCAL_POLICY_SHA256={hashlib.sha256(data).hexdigest()}")
    print(f"CONFIG_SHA256={config_sha}")


if __name__ == "__main__":
    main()
