"""Execute at most one approved detached 017 job per scheduler tick."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat

from tools.atlas_holdout import required_holdout

from tools import atlas_017_owner_one_shot as research

MAX_DOCUMENT = 64 * 1024
MAX_JOBS = 8
JOB_FIELDS = {
    "export", "export_sha256", "registry_sha256", "custody_reference",
    "rights_reference", "allowed_start_ms", "allowed_end_ms",
    "holdout_start_ms", "valid_until_ms",
}


@contextmanager
def exclusive(root):
    path = research.safe(root / "research.lock", required=False)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as stream:
        info = os.fstat(stream.fileno())
        research.need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                      and os.path.samestat(info, research.safe(path).lstat()), "018_LOCK_SCOPE")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def read(path, expected=None):
    path = research.safe(path)
    research.need(path.is_file() and path.stat().st_nlink == 1, "018_FILE_SCOPE")
    with path.open("rb") as stream:
        raw = stream.read(MAX_DOCUMENT + 1)
    research.need(0 < len(raw) <= MAX_DOCUMENT, "018_DOCUMENT_BOUND")
    if expected is not None:
        research.need(sha256(raw).hexdigest() == expected, "018_MANIFEST_PIN")
    return json.loads(raw), raw


def load_jobs(manifest, expected):
    research.need(research.check_pin(expected), "018_MANIFEST_PIN")
    value, _ = read(manifest, expected)
    research.need(isinstance(value, dict) and set(value) == {"schema", "jobs"}
                  and value["schema"] == "atlas.018.detached-jobs.v1", "018_MANIFEST_SCHEMA")
    return validate_jobs(value["jobs"])


def validate_jobs(jobs):
    research.need(isinstance(jobs, list) and 0 < len(jobs) <= MAX_JOBS, "018_JOB_LIMIT")
    seen = set()
    previous_end = None
    for job in jobs:
        research.need(isinstance(job, dict) and set(job) == JOB_FIELDS, "018_JOB_SCHEMA")
        start, end = job["allowed_start_ms"], job["allowed_end_ms"]
        holdout = job["holdout_start_ms"]
        research.need(type(holdout) is int and holdout == required_holdout(), "018_HOLDOUT_SCOPE")
        research.need(all(type(v) is int for v in (start, end, holdout, job["valid_until_ms"]))
                      and 0 <= start < end <= holdout
                      and (previous_end is None or previous_end <= start), "018_WINDOW_SCOPE_OR_OVERLAP")
        research.need(all(type(job[k]) is str and 0 < len(job[k].strip()) <= 4096
                          for k in ("export", "custody_reference", "rights_reference"))
                      and Path(job["export"]).is_absolute()
                      and Path(os.path.abspath(job["export"])) == Path(job["export"])
                      and research.check_pin(job["export_sha256"])
                      and research.check_pin(job["registry_sha256"]), "018_JOB_PINS")
        research.need(job["export_sha256"] not in seen, "018_DUPLICATE_EXPORT")
        seen.add(job["export_sha256"])
        previous_end = end
    return jobs


def prepare_manifest(intakes, target):
    """Freeze jobs from exact, pre-existing 017 detached intake receipts."""
    research.need(2 <= len(intakes) <= MAX_JOBS, "018_INTAKE_COUNT")
    jobs = []
    for path, pin in intakes:
        research.need(research.check_pin(pin), "018_INTAKE_PIN")
        document, _ = read(Path(path), pin)
        research.need(isinstance(document, dict)
                      and document.get("schema") == "aql.017.private-owner-intake.v1"
                      and isinstance(document.get("environment"), dict), "018_INTAKE_SCHEMA")
        env = document["environment"]
        research.need("ATLAS017_DETACHED_ROOT" not in env, "018_DETACHED_EXPORT_REQUIRED")
        job = {"export": env["ATLAS017_DETACHED_EXPORT"]}
        for field in JOB_FIELDS - {"export"}:
            raw = env["ATLAS017_" + field.upper()]
            research.need(type(raw) is str, "018_INTAKE_FIELD")
            job[field] = int(raw) if field.endswith("_ms") else raw
        jobs.append(job)
    jobs.sort(key=lambda job: job["allowed_start_ms"])
    validate_jobs(jobs)
    raw = encode({"schema": "atlas.018.detached-jobs.v1", "jobs": jobs})
    research.need(len(raw) <= MAX_DOCUMENT, "018_DOCUMENT_BOUND")
    target = research.safe(os.path.abspath(target), required=False)
    for child in [*(Path(path) for path, _ in intakes), *(Path(job["export"]) for job in jobs)]:
        research.need(not target.is_relative_to(Path(os.path.abspath(child)).parent),
                      "018_MANIFEST_INPUT_OVERLAP")
    research.write_immutable(target, raw)
    return {"status": "MANIFEST_PREPARED_NO_EXECUTION", "manifest_sha256": sha256(raw).hexdigest(),
            "configured": len(jobs), "orders": 0, "trading_authority": "NONE"}


def receipt(job_root, job_id, job, result):
    private, raw = read(job_root / "private-research-evidence.json")
    research.need(result.get("status") == "017_BOUNDED_RETROSPECTIVE_RESEARCH_COMPLETED"
                  and result.get("secretary_status") == "WAIT_RESEARCH_REVIEW"
                  and type(result.get("orders")) is int and result["orders"] == 0
                  and private.get("orders") == 0 and private.get("trading_authority") == "NONE"
                  and private.get("secretary_status") == "WAIT_RESEARCH_REVIEW"
                  and result.get("private_evidence_sha256") == sha256(raw).hexdigest()
                  and all(result.get(key) == private.get(key) for key in (
                      "export_sha256", "registry_sha256", "query_sha256", "experiment_id",
                      "factory_package_sha256", "secretary_route_sha256"))
                  and result["export_sha256"] == job["export_sha256"]
                  and result["registry_sha256"] == job["registry_sha256"], "018_RESULT_EVIDENCE")
    return dict(schema="atlas.018.research-job-result.v1", job_id=job_id,
                evidence_sha256=result["private_evidence_sha256"],
                experiment_id=result["experiment_id"], factory_package_sha256=result["factory_package_sha256"],
                secretary_route_sha256=result["secretary_route_sha256"], secretary_status="WAIT_RESEARCH_REVIEW",
                export_sha256=job["export_sha256"], orders=0, trading_authority="NONE")


def verified_result(root, job, job_id):
    completed = root / (job_id + ".json")
    if not (completed.exists() or completed.is_symlink()):
        return None
    child = research.safe(root / job_id)
    existing, _ = read(completed)
    status, _ = read(child / "sanitized-research-status.json")
    research.need(existing == receipt(child, job_id, job, status), "018_RESULT_REPLAY_DRIFT")
    return existing


def report(manifest, expected, root):
    """Return only verified status evidence, without locks or database reads."""
    jobs = load_jobs(manifest, expected)
    root = research.safe(os.path.abspath(root), required=False)
    results = []
    if root.exists():
        binding, _ = read(root / "research-manifest.json")
        research.need(type(binding) is dict and binding.get("manifest_sha256") == expected,
                      "018_OUTPUT_MANIFEST_DRIFT")
        research.need(set(binding) == {"manifest_sha256", "core_plan_sha256"}
                      and research.check_pin(binding["core_plan_sha256"]), "018_OUTPUT_CORE_PLAN_DRIFT")
        for job in jobs:
            result = verified_result(root, job, sha256(encode(job)).hexdigest())
            if result is not None:
                results.append({**result, "valid_until_ms": job["valid_until_ms"]})
    return dict(schema="atlas.018.research-readback.v1", configured=len(jobs),
                completed=len(results), results=results,
                scope_valid_until_ms=max(job["valid_until_ms"] for job in jobs),
                orders=0, trading_authority="NONE")


def tick(manifest, expected, root, *, execute_detached=False,
         core_plan=None, core_plan_sha256=None):
    """Inspect a manifest or execute via a pinned Core plan."""
    if execute_detached:
        research.need(core_plan is not None and core_plan_sha256 is not None,
                      "018_CORE_PLAN_REQUIRED")
        return tick_from_core(manifest, expected, root, core_plan, core_plan_sha256)
    jobs = load_jobs(manifest, expected)
    return dict(status="INSPECT_ONLY", configured=len(jobs), orders=0)


def tick_from_core(manifest, expected, root, core_plan, core_plan_sha256):
    """Run at most one job after independently pinned Core admission."""
    from tools.atlas_core_intake import read_core_input

    research.need(research.check_pin(core_plan_sha256), "018_CORE_PLAN_PIN")
    plan, _ = read(core_plan, core_plan_sha256)
    jobs = load_jobs(manifest, expected)
    job_ids = [sha256(encode(job)).hexdigest() for job in jobs]
    research.need(type(plan) is dict and set(plan) == {"schema", "manifest_sha256", "requests"}
                  and plan["schema"] == "atlas.018.core-requests.v1"
                  and plan["manifest_sha256"] == expected and type(plan["requests"]) is dict
                  and set(plan["requests"]) == set(job_ids), "018_CORE_PLAN_BINDING")
    root = research.safe(os.path.abspath(root), required=False)
    protected = [research.safe(core_plan).parent]
    requests = {}
    for identity in job_ids:
        item = plan["requests"][identity]
        research.need(type(item) is dict and set(item) == {"path", "sha256"}
                      and research.check_pin(item["sha256"]), "018_CORE_REQUEST_PIN")
        path = research.safe(item["path"])
        protected.append(path.parent)
        requests[identity] = (path, item["sha256"])
    research.need(all(not root.is_relative_to(source) and not source.is_relative_to(root)
                      for source in protected), "018_CORE_REQUEST_OUTPUT_OVERLAP")

    root = research.safe(os.path.abspath(root), required=False)
    for path in [Path(manifest), *(Path(job["export"]) for job in jobs)]:
        source = Path(os.path.abspath(path)).parent
        research.need(not root.is_relative_to(source) and not source.is_relative_to(root),
                      "018_INPUT_OUTPUT_OVERLAP")
    research.need(root.parent.is_dir() and shutil.disk_usage(root.parent).free >= 256 * 1024 * 1024,
                  "018_OUTPUT_BUDGET")
    root.mkdir(exist_ok=True)
    binding = root / "research-manifest.json"
    with exclusive(root):
        if not binding.exists():
            research.need(not any(p.name != "research.lock" for p in root.iterdir()),
                          "018_DEDICATED_OUTPUT_REQUIRED")
            research.write_immutable(binding, encode({
                "manifest_sha256": expected, "core_plan_sha256": core_plan_sha256,
            }))
        stored_binding, _ = read(binding)
        research.need(type(stored_binding) is dict and stored_binding.get("manifest_sha256") == expected,
                      "018_OUTPUT_MANIFEST_DRIFT")
        research.need(stored_binding == {"manifest_sha256": expected, "core_plan_sha256": core_plan_sha256},
                      "018_OUTPUT_CORE_PLAN_DRIFT")
        for job in jobs:
            job_id = sha256(encode(job)).hexdigest()
            child = research.safe(root / job_id, required=False)
            completed = root / (job_id + ".json")
            if verified_result(root, job, job_id) is not None:
                continue
            path, pin = requests[job_id]
            result = read_core_input(path, pin)
            research.need(result["status"] == "READY" and result["consumer"] == "FACTORY"
                          and result["lane"] == "WAREHOUSE"
                          and result["source_sha256"] == job["export_sha256"]
                          and result["payload"]["manifest_integrity_sha256"] == job["registry_sha256"]
                          and result["start_ms"] == job["allowed_start_ms"]
                          and result["end_ms"] == job["allowed_end_ms"],
                          "018_CORE_CUSTODY_JOB_MISMATCH")
            # 017 owns source admission and native result replay. A crash before
            # this wrapper's receipt leaves the exact same 017 output root.
            result = research.execute(argparse.Namespace(**job, detached_root=None,
                                                         output=child, preflight_only=False))
            published = receipt(child, job_id, job, result)
            research.write_immutable(completed, encode(published))
            return dict(status="RESEARCH_JOB_COMPLETED", **published)
    return dict(status="WAIT_NO_NEW_ELIGIBLE_JOB", configured=len(jobs), orders=0, trading_authority="NONE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute-detached", action="store_true")
    mode.add_argument("--report-only", action="store_true")
    mode.add_argument("--prepare-intake", action="append", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--core-plan", type=Path)
    parser.add_argument("--core-plan-sha256")
    args = parser.parse_args()
    if (args.core_plan is None) != (args.core_plan_sha256 is None) or (
            args.core_plan is not None and not args.execute_detached):
        parser.error("--core-plan and --core-plan-sha256 require --execute-detached")
    if args.execute_detached and args.core_plan is None:
        parser.error("--execute-detached requires --core-plan and --core-plan-sha256")
    if args.prepare_intake:
        if args.manifest_sha256 is not None or args.output is not None:
            parser.error("--prepare-intake writes only the specified --manifest")
    elif args.output is None or args.manifest_sha256 is None:
        parser.error("--output and --manifest-sha256 are required")
    try:
        if args.prepare_intake:
            result = prepare_manifest(args.prepare_intake, args.manifest)
        elif args.report_only:
            result = report(args.manifest, args.manifest_sha256, args.output)
        elif args.core_plan:
            result = tick_from_core(args.manifest, args.manifest_sha256, args.output,
                                    args.core_plan, args.core_plan_sha256)
        else:
            result = tick(args.manifest, args.manifest_sha256, args.output,
                          execute_detached=args.execute_detached)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        reason = str(exc)
        print(json.dumps(dict(status="BLOCKED_EXACT", reason=reason if reason.isidentifier()
                              else type(exc).__name__, orders=0, trading_authority="NONE")))
        raise SystemExit(2) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
