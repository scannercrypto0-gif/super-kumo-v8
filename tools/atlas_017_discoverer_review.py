"""Evaluate a fixed retrospective Discoverer comparison on the saved 017 export."""
import argparse
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

import tools
from research_wp_r0.aql_warehouse_research_export_v1 import need, query_export
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_017_owner_one_shot import safe, write_immutable

DISCOVERER = "9b60eb00aa890ecbd7e617925896e02963c1b5e3"
EVENT_BPS = 100
VOLUME_TRIGGER_PERCENT = 125


def review(export_path, export_sha, receipt_path, receipt_sha, destination):
    from hashlib import sha256

    export_path = safe(export_path)
    receipt_path = safe(receipt_path)
    destination = safe(destination, required=False)
    need(destination.parent.is_dir() and not destination.is_relative_to(export_path.parent)
         and destination != receipt_path, "017_DISCOVERER_OUTPUT_SCOPE")
    with receipt_path.open("rb") as stream:
        raw = stream.read(131073)
    need(0 < len(raw) <= 131072 and sha256(raw).hexdigest() == receipt_sha,
         "017_DISCOVERER_BASELINE_PIN")
    receipt = json.loads(raw)
    query = query_export(export_path, expected_sha256=export_sha)
    need(query["end_exclusive_ms"] <= HOLDOUT_START_MS, "017_DETACHED_EXPORT_HOLDOUT_SCOPE")
    need(receipt.get("schema") == "aql.017.sanitized-research-status.v1"
         and receipt.get("status") == "017_BOUNDED_RETROSPECTIVE_RESEARCH_COMPLETED"
         and receipt.get("secretary_status") == "WAIT_RESEARCH_REVIEW"
         and receipt.get("orders") == 0
         and receipt.get("query_sha256") == query["query_sha256"]
         and receipt.get("registry_sha256") == query["manifest_integrity_sha256"]
         and receipt.get("export_sha256") == export_sha
         and 32 <= len(query["bars"]) <= 96, "017_DISCOVERER_BASELINE_BINDING")
    with TemporaryDirectory(prefix="atlas-017-discoverer-") as root:
        archive = subprocess.check_output(
            ["git", "archive", DISCOVERER, "tools/strategy_discoverer_offline"], timeout=15)
        with tarfile.open(fileobj=BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        module_path = str(Path(root) / "tools")
        previous_path = tools.__path__
        tools.__path__ = [module_path, *previous_path]
        try:
            from tools.strategy_discoverer_offline import continuous_research as native
            need(Path(native.__file__).is_relative_to(root), "017_DISCOVERER_CODE_DRIFT")
            bars = query["bars"]
            samples = []
            for index, row in enumerate(bars):
                change = 10000 * (Decimal(str(row["close"])) / Decimal(str(row["open"])) - 1)
                state = "UP" if change >= EVENT_BPS else "DOWN" if change <= -EVENT_BPS else "NO_EVENT"
                features = {}
                if index >= 2:
                    prior, reference = bars[index - 1], bars[index - 2]
                    if reference["volume"] > 0:
                        ratio = int(100 * Decimal(str(prior["volume"])) / Decimal(str(reference["volume"])))
                        features["volume"] = {"value": ratio}
                samples.append(native.seal(dict(
                    symbol="BTCUSDT", sector="SINGLE_SYMBOL", onset=row["bar_open_ms"],
                    end=row["bar_close_ms"] + 1, state=state, features=features)))
            comparisons = [native.compare(samples, direction, feature="volume",
                                          trigger=VOLUME_TRIGGER_PERCENT)
                           for direction in ("UP", "DOWN")]
            result = native.seal(dict(
                schema="aql.017.discoverer-exploratory-readback.v1",
                status="DISCOVERER_RETROSPECTIVE_COMPARISONS_COMPLETED",
                discoverer_commit=DISCOVERER, query_sha256=query["query_sha256"],
                baseline_receipt_sha256=receipt_sha, export_sha256=export_sha,
                registry_sha256=query["manifest_integrity_sha256"], denominator=len(samples),
                event_threshold_bps=EVENT_BPS, prior_volume_trigger_percent=VOLUME_TRIGGER_PERCENT,
                comparisons=[{k:v for k,v in item.items() if k != "parents"} for item in comparisons],
                comparison_receipt_sha256=[item["sha256"] for item in comparisons],
                historical_pit="NOT_ATTESTED", candidate_routing="NONE_F4_INDEPENDENT_ADMISSION_REQUIRED",
                holdout="SEALED_UNOPENED", trading_authority="NONE", orders=0))
        finally:
            tools.__path__ = previous_path
            import sys
            for name in tuple(sys.modules):
                if name == "tools.strategy_discoverer_offline" or name.startswith("tools.strategy_discoverer_offline."):
                    del sys.modules[name]
    write_immutable(destination, json.dumps(result, sort_keys=True, separators=(",", ":")).encode())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--export-sha256", required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--baseline-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(review(args.export, args.export_sha256, args.baseline,
                            args.baseline_sha256, args.output), sort_keys=True))


if __name__ == "__main__":
    main()
