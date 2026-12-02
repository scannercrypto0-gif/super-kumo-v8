"""Stage the exact code dependencies of the reference pytest suite."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

INTEGRATION = Path(".integration")
SCANNER = "0251dc0bb89eb9e501225653a85f7ead90ce06a8"
DISCOVERER = "9b60eb00aa890ecbd7e617925896e02963c1b5e3"
FACTORY = "04b63cc9b406b1f3eae2ac7de5d43ebda26dbfdf"
G3 = "d072544427d6b08473c88b2e36d5857cfd8581dc"
BASELINE = "eb49308d61ffdfc24ed5032df2cb541f37c48bfe"
WAREHOUSE = "ae60b3e367241fec14753ac78e08147603b7af84"
ROLES = {
    "factory": "factory291",
    "discoverer": "discoverer276",
    "scanner": "scanner277",
    "core": "core290",
    "work235": "work235",
    "scanner_b": "scanner_b",
}

# The pinned Analyzer imports these two Scanner modules outside its original plan.
REFERENCE_IMPORT_MANIFEST = {
    "scanner/tools/scanner_strategy_e/historical_policy_approval_request.py":
        "5714edfdd8f69a5eae92a12d790e49c5a694610ef84525395bd8d5334a20cb5c",
    "scanner/tools/scanner_strategy_e/historical_research_policy.py":
        "60c7cddc13a874c0815cd29d87c18b9d1e5ff1433a12a61c59ac0f38aa447d60",
}


def fetch(commit):
    subprocess.run(["git", "fetch", "--no-tags", "--depth=1", "origin", commit], check=True)


def sparse_checkout(name, commit, pattern):
    destination = INTEGRATION / name
    subprocess.run(
        ["git", "worktree", "add", "--detach", "--no-checkout", str(destination), commit],
        check=True,
    )
    git = ["git", "-C", str(destination)]
    subprocess.run([*git, "sparse-checkout", "set", "--no-cone", pattern], check=True)
    subprocess.run([*git, "checkout", "--detach", commit], check=True)


def extract(commit, destination, paths):
    archive = subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
         "archive", commit, "--", *paths]
    )
    destination.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(destination, filter="data")


def stage_kernel(plan):
    for role, head_key in ROLES.items():
        commit = plan["dependency_heads"][head_key]
        entries = {
            entry["path"].removeprefix(f"{role}/"): entry["sha256"]
            for entry in plan["dependency_files"]
            if entry["path"].startswith(f"{role}/")
        }
        if not entries or any("holdout" in path.lower() for path in entries):
            raise ValueError(f"Invalid code dependency manifest for {role}")
        entries.update({
            path.removeprefix(f"{role}/"): digest
            for path, digest in REFERENCE_IMPORT_MANIFEST.items()
            if path.startswith(f"{role}/")
        })
        destination = INTEGRATION / "research-kernel" / role
        extract(commit, destination, sorted(entries))
        for path, digest in entries.items():
            if hashlib.sha256((destination / path).read_bytes()).hexdigest() != digest:
                raise ValueError(f"Pinned dependency digest mismatch: {role}/{path}")
    print(f"Verified {len(plan['dependency_files']) + len(REFERENCE_IMPORT_MANIFEST)} pinned dependency files")


def main():
    for commit in (SCANNER, DISCOVERER, FACTORY, G3, BASELINE, WAREHOUSE):
        fetch(commit)
    sparse_checkout("research-baseline", BASELINE, "/tools/first_research_cycle/")
    sparse_checkout("warehouse", WAREHOUSE, "/src/")

    plan_path = INTEGRATION / "research-baseline/tools/first_research_cycle/market-plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    for commit in dict.fromkeys(plan["dependency_heads"].values()):
        fetch(commit)
    stage_kernel(plan)

    extract(SCANNER, INTEGRATION / "scanner",
            ("src", "tools/scanner_strategy_f/g1_g2_explicit_opportunity.py"))
    extract(G3, INTEGRATION / "g3",
            ("src/aql/observation/prospective.py", "src/aql/observation/durable_bridge_v1.py"))


if __name__ == "__main__":
    main()
