"""Isolated Paper registration for the synthetic qualification rehearsal."""
import argparse
from hashlib import sha256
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
    parser.add_argument("--qualified-trust-sha256")
    parser.add_argument("--owner-trust-approval", type=Path)
    parser.add_argument("--owner-trust-approval-sha256",
                        help="Approval file SHA-256 retained independently by the project owner")
    args = parser.parse_args()
    qualified_inputs = (args.qualified_trust_sha256, args.owner_trust_approval,
                        args.owner_trust_approval_sha256)
    if any(qualified_inputs) and not all(qualified_inputs):
        parser.error("Qualified registration requires the trust pin and independently pinned owner approval")
    if args.qualified_trust_sha256 is None:
        result = register(args.approval, args.approval_sha256)
    else:
        result = register_qualified(args.approval, args.approval_sha256,
                                    trust_pin=args.qualified_trust_sha256,
                                    trust_approval_path=args.owner_trust_approval,
                                    trust_approval_pin=args.owner_trust_approval_sha256)
    print(json.dumps(result, sort_keys=True))


def register_qualified(authorization_path, authorization_pin, *, trust_pin,
                       trust_approval_path=None, trust_approval_pin=None, now_ms=None):
    """Write the existing qualified Paper registration after complete validation."""
    receipt, output = verify_qualified_scope(
        authorization_path, authorization_pin, trust_pin=trust_pin,
        trust_approval_path=trust_approval_path, trust_approval_pin=trust_approval_pin,
        now_ms=now_ms,
    )
    write_immutable(output / f"{authorization_pin}.json", _canonical(receipt))
    return receipt


def verify_qualified_scope(authorization_path, authorization_pin, *, trust_pin,
                           trust_approval_path=None, trust_approval_pin=None, now_ms=None,
                           temporary_root=None):
    """Register a prospective Factory result only under independently verified approvals.

    The witness bundle is a prerequisite. Separate Audit and owner signatures
    decide qualification and local Paper registration for the exact result.
    The caller must obtain the approval file hash from the owner out of band.
    The evidence submitter's authorization cannot supply that trust anchor.
    """
    from research_wp_r0.frozen_research_plan import verify_research_plan
    from tools.pit_oos_readiness.proof import (
        ROLES, public_key_identity, verify_bundle, verify_signature,
    )

    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    auth_path = _safe_generated_path(authorization_path, generated=False)
    authorization = read(auth_path, authorization_pin)
    need(type(authorization) is dict and set(authorization) == {
        "schema", "trust", "bundle", "bundle_sha256", "plan", "plan_sha256",
        "factory_result", "factory_result_sha256", "audit", "owner",
        "output_root", "protected_roots", "policy",
    } and authorization["schema"] == "aql.pit-qualified-paper-request.v1",
        "REAL_PIT_OOS_BLOCKED")
    trust_file = _safe_generated_path(authorization["trust"], generated=False)
    need(trust_file.parent.resolve() != auth_path.parent.resolve(), "QUALIFIED_TRUST_COLOCATED")
    need(trust_approval_path is not None and sha(trust_approval_pin),
         "QUALIFIED_OWNER_TRUST_APPROVAL_REQUIRED")
    approval_file = _safe_generated_path(trust_approval_path, generated=False)
    need(approval_file.parent.resolve() != auth_path.parent.resolve() and approval_file != trust_file,
         "QUALIFIED_OWNER_TRUST_APPROVAL_NOT_SEPARATE")
    approval = read(approval_file, trust_approval_pin)
    need(type(approval) is dict and set(approval) == {"schema", "trust_sha256"}
         and approval["schema"] == "aql.paper.owner-trust-approval.v1"
         and sha(trust_pin) and trust_pin == approval["trust_sha256"],
         "QUALIFIED_TRUST_NOT_OWNER_APPROVED")
    trust = read(trust_file, trust_pin)
    need(type(trust) is dict and set(trust) == {*ROLES, "audit"}
         and len({public_key_identity(key) for key in trust.values()}) == len(trust),
         "QUALIFIED_INDEPENDENT_ROLES")
    audit = verify_signature("audit", authorization["audit"], trust["audit"], temporary_root=temporary_root)
    owner = verify_signature("owner", authorization["owner"], trust["owner"], temporary_root=temporary_root)
    need(type(audit) is dict and audit.get("decision") == "ACCEPTED_REAL_PROSPECTIVE_PIT_OOS"
         and audit.get("factory_result_sha256") == authorization["factory_result_sha256"]
         and audit.get("plan_sha256") == authorization["plan_sha256"]
         and audit.get("bundle_sha256") == authorization["bundle_sha256"]
         and audit.get("holdout") == "SEALED_UNOPENED"
         and all(sha(audit.get(key)) for key in (
             "population_sha256", "timing_sha256", "custody_sha256", "independent_review_sha256")),
         "REAL_PIT_OOS_BLOCKED")
    policy = Policy(**authorization["policy"])
    policy_pin = digest(policy.__dict__)
    need(type(owner) is dict and owner.get("decision") == "APPROVED_LOCAL_PAPER_REGISTRATION"
         and owner.get("trading_authority") == "NONE"
         and owner.get("factory_result_sha256") == authorization["factory_result_sha256"]
         and owner.get("audit_sha256") == sha256(_canonical(authorization["audit"])).hexdigest()
         and owner.get("policy_sha256") == policy_pin
         and owner.get("output_root") == authorization["output_root"]
         and owner.get("protected_roots") == authorization["protected_roots"]
         and all(type(value) is int for value in
                 (audit.get("reviewed_ms"), owner.get("approved_ms"), owner.get("expires_ms")))
         and 0 <= audit["reviewed_ms"] <= owner["approved_ms"] <= now < owner["expires_ms"],
         "QUALIFIED_PAPER_OWNER_SCOPE")

    bundle_path = _safe_generated_path(authorization["bundle"], generated=False)
    plan_path = _safe_generated_path(authorization["plan"], generated=False)
    result_path = _safe_generated_path(authorization["factory_result"], generated=False)
    output = _safe_generated_path(authorization["output_root"], generated=False)
    protected = authorization["protected_roots"]
    need(type(protected) is list and bool(protected) and all(type(root) is str for root in protected),
         "REGISTRATION_ROOT_SCOPE")
    restricted = [Path(root) for root in protected]
    restricted.extend(item.parent for item in (auth_path, trust_file, approval_file, bundle_path, plan_path, result_path))
    need(output.is_dir() and all(not _is_under(output, root) and not _is_under(root, output)
                                 for root in restricted), "REGISTRATION_ROOT_SCOPE")
    bundle = read(bundle_path, authorization["bundle_sha256"])
    need(plan_path.is_file() and plan_path.stat().st_size <= 65536 and plan_path.stat().st_nlink == 1,
         "QUALIFIED_PLAN_FILE")
    with plan_path.open("rb") as stream:
        plan_raw = stream.read(65537)
    need(len(plan_raw) <= 65536 and sha256(plan_raw).hexdigest() == authorization["plan_sha256"],
         "QUALIFIED_PLAN_PIN")
    role_trust = {role: trust[role] for role in ROLES}
    proof = verify_bundle(bundle, role_trust, sha256(_canonical(role_trust)).hexdigest(), plan_raw,
                          temporary_root=temporary_root)
    need(proof["status"] == "SIGNED_PROOF_CONTRACT_VERIFIED_RELATIVE_TO_SUPPLIED_PINS"
         and proof["bundle_sha256"] == authorization["bundle_sha256"]
         and proof["plan_sha256"] == authorization["plan_sha256"], "REAL_PIT_OOS_BLOCKED")

    plan = verify_research_plan(plan_raw, authorization["plan_sha256"])
    need(bundle["owner"]["payload"]["oos_end_ms"] <= audit["reviewed_ms"],
         "QUALIFIED_AUDIT_BEFORE_OOS_COMPLETION")
    factory = read(result_path, authorization["factory_result_sha256"])
    need(type(factory) is dict and factory.get("schema") == "aql.factory.prospective-result.v1"
         and factory.get("evidence_grade") == "REAL_PROSPECTIVE_PIT_OOS"
         and factory.get("plan_sha256") == authorization["plan_sha256"]
         and factory.get("population_sha256") == audit["population_sha256"]
         and factory.get("holdout") == "SEALED_UNOPENED"
         and factory.get("trading_authority") == "NONE"
         and type(factory.get("orders")) is int and factory["orders"] == 0
         and sha(factory.get("strategy_sha256")) and sha(factory.get("factory_package_sha256"))
         and any(item["strategy_digest"] == factory["strategy_sha256"] for item in plan["candidates"])
         and factory["strategy_sha256"] == audit.get("strategy_sha256") == owner.get("strategy_sha256"),
         "REAL_PIT_OOS_BLOCKED")
    receipt = dict(
        schema="aql.local-paper-registration.v1", status="REGISTERED_QUALIFIED_PAPER",
        evidence_grade="REAL_PROSPECTIVE_PIT_OOS", authorization_sha256=authorization_pin,
        trust_sha256=trust_pin, trust_approval_sha256=trust_approval_pin, plan_sha256=authorization["plan_sha256"],
        factory_evidence_sha256=authorization["factory_result_sha256"],
        strategy_sha256=factory["strategy_sha256"], factory_package_sha256=factory["factory_package_sha256"],
        policy=policy_pin, expires_ms=owner["expires_ms"], orders=0, trading_authority="NONE",
    )
    return receipt, output


if __name__ == "__main__":
    main()
