"""Isolated Paper registration for the synthetic qualification rehearsal."""
import argparse
import json
from pathlib import Path
from time import time_ns

from aql.paper_sim.contracts import Policy, digest, need, sha
from tools.realtime_market_feed.close_io import read, write_immutable
from tools.realtime_market_feed.forward_research import _canonical, _is_under
from tools.realtime_market_feed.native_consumers import _safe_generated_path


def register(approval_path, approval_pin, *, now_ms=None):
    """Create one local registration with exact Factory and approval lineage."""
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    approval_file = _safe_generated_path(approval_path)
    approval = read(approval_file, approval_pin)
    need(type(approval) is dict and set(approval) == {
        "schema", "scope", "decision", "owner_reference", "expires_ms", "output_root",
        "factory_evidence", "factory_evidence_sha256", "strategy_sha256",
        "factory_package_sha256", "policy", "trading_authority",
    } and approval["schema"] == "aql.local-paper-approval.v1", "REGISTRATION_APPROVAL")
    need(approval["scope"] == "SYNTHETIC_TESTED" and approval["trading_authority"] == "NONE",
         "REAL_PIT_OOS_BLOCKED")
    need(approval["decision"] == "APPROVED_SYNTHETIC_REHEARSAL"
         and type(approval["expires_ms"]) is int and 0 <= now < approval["expires_ms"]
         and type(approval["owner_reference"]) is str
         and 0 < len(approval["owner_reference"].strip()) <= 1024, "REGISTRATION_APPROVAL")
    Policy(**approval["policy"])
    for key in ("factory_evidence_sha256", "strategy_sha256", "factory_package_sha256"):
        need(sha(approval[key]), "REGISTRATION_PIN")
    source = _safe_generated_path(approval["factory_evidence"])
    output = _safe_generated_path(approval["output_root"])
    need(output.is_dir() and all(not _is_under(output, item.parent) and not _is_under(item, output)
                                 for item in (approval_file, source)), "REGISTRATION_ROOT_SCOPE")
    factory = read(source, approval["factory_evidence_sha256"])
    need(type(factory) is dict and factory.get("schema") == "aql.017.owner-private-research-evidence.v1"
         and factory.get("strategy_sha256") == approval["strategy_sha256"]
         and factory.get("factory_package_sha256") == approval["factory_package_sha256"]
         and type(factory.get("orders")) is int and factory["orders"] == 0
         and factory.get("trading_authority") == "NONE"
         and factory.get("scientific_oos") == "NOT_ATTESTED"
         and factory.get("secretary_status") == "WAIT_RESEARCH_REVIEW", "REGISTRATION_FACTORY_EVIDENCE")
    result = dict(
        schema="aql.local-paper-registration.v1", approval_sha256=approval_pin,
        strategy_sha256=approval["strategy_sha256"], factory_package_sha256=approval["factory_package_sha256"],
        factory_evidence_sha256=approval["factory_evidence_sha256"], policy=digest(approval["policy"]),
        expires_ms=approval["expires_ms"], evidence_grade="SYNTHETIC_TESTED",
        scientific_status="REAL_PIT_OOS_BLOCKED", status="REGISTERED_SYNTHETIC_PAPER",
        orders=0, trading_authority="NONE",
    )
    write_immutable(output / f"{approval_pin}.json", _canonical(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("approval", type=Path)
    parser.add_argument("approval_sha256")
    args = parser.parse_args()
    print(json.dumps(register(args.approval, args.approval_sha256), sort_keys=True))


if __name__ == "__main__":
    main()
