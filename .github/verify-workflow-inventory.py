"""Verify the committed inventory against the pinned Git tree."""
import csv
import hashlib
import json
import re
import subprocess
from pathlib import Path

import yaml

BASELINE = "8418969e707891792018c3c1862653b9e5a6007c"


def git(*args):
    return subprocess.check_output(["git", *args])


JSON_COLUMNS = {
    "path_filters", "job_conditions", "declared_triggers_and_filters",
    "permissions", "external_uses", "download_indicators",
}
REQUIRED_COLUMNS = JSON_COLUMNS | set("""
    baseline workflow git_blob_sha content_sha256 workflow_inventory_status
    exact_head_ci_status exact_head_ci_run_urls push_to_main pr_base_main
    manual_dispatch secrets_usage explicit_write_permissions pull_request_target
    python_versions_or_expressions declared_install_steps declared_run_steps
""".split())
OPTIONAL_VALUES = {
    "exact_head_ci_run_urls", "python_versions_or_expressions",
    "declared_install_steps", "declared_run_steps",
}
STATUS_VALUES = {
    "workflow_inventory_status": {"VERIFIED_PINNED_TREE"},
    "exact_head_ci_status": {"VERIFIED", "UNVERIFIED"},
}


def validate_header(columns):
    if not columns:
        raise ValueError("Missing TSV header")
    if len(set(columns)) != len(columns):
        raise ValueError("Duplicate TSV column")
    missing = REQUIRED_COLUMNS - set(columns)
    if missing:
        raise ValueError(f"Missing TSV columns: {sorted(missing)}")


def validate_row(row, number):
    if None in row or any(value is None for value in row.values()):
        raise ValueError(f"Row {number}: incorrect TSV field count")
    for field in REQUIRED_COLUMNS - OPTIONAL_VALUES:
        if not row[field].strip():
            raise ValueError(f"Row {number}: empty {field}")
    for field, digits in (("git_blob_sha", 40), ("content_sha256", 64)):
        if not re.fullmatch(rf"[0-9a-f]{{{digits}}}", row[field]):
            raise ValueError(f"Row {number}: invalid {field}")
    for field, allowed in STATUS_VALUES.items():
        if row[field] not in allowed:
            raise ValueError(f"Row {number}: invalid {field}")
    if (row["exact_head_ci_status"] == "VERIFIED") != bool(row["exact_head_ci_run_urls"].strip()):
        raise ValueError(f"Row {number}: CI status and run URLs disagree")
    for field in sorted(JSON_COLUMNS):
        try:
            json.loads(row[field])
        except ValueError as exc:
            raise ValueError(f"Row {number}: invalid JSON in {field}") from exc


def manual_dispatch(events):
    if "workflow_dispatch" not in events:
        return "No manual trigger"
    inputs = (events["workflow_dispatch"] or {}).get("inputs", {})
    return "Declared inputs " + encode(inputs)


def encode(obj):
    return json.dumps(obj, ensure_ascii=True, sort_keys=True)


def eligibility(events, event):
    if event not in events:
        return "NO EVENT"
    config = events[event] or {}
    if event == "push" and set(config) & {"tags", "tags-ignore"} and not set(config) & {"branches", "branches-ignore"}:
        return "TAG ONLY"
    for key, match_result, miss_result in (("branches", "ELIGIBLE", "EXCLUDED"), ("branches-ignore", "EXCLUDED", "ELIGIBLE")):
        if key in config:
            filters = config[key]
            if any(re.search(r"[*!?+\[\]]", pattern) for pattern in filters):
                return "REVIEW PATTERN"
            return match_result if "main" in filters else miss_result
    return "ELIGIBLE"


def extract(source):
    document = yaml.load(source, Loader=yaml.BaseLoader)
    events = document["on"]
    if isinstance(events, str):
        events = {events: {}}
    elif isinstance(events, list):
        events = dict.fromkeys(events, {})
    jobs = document.get("jobs", {})
    uses = sorted({value["uses"] for job in jobs.values()
                   for value in [job, *job.get("steps", [])] if "uses" in value})
    permissions = {"workflow": document.get("permissions", "INHERITED/UNVERIFIED")}
    permissions.update({job_id: job["permissions"] for job_id, job in jobs.items() if "permissions" in job})
    network = re.compile(r"(?i)\b(?:curl|wget|Invoke-WebRequest|Invoke-RestMethod|git\s+(?:clone|fetch|submodule)|(?:pip3?|uv|npm)\s+install|docker\s+pull)\b|https?://|\-\-fetch\b")
    network_steps = [
        f"{job_id}:step-{i}" for job_id, job in jobs.items()
        for i, step in enumerate(job.get("steps", []), 1)
        if network.search(encode(step.get("run", "")))
    ]
    return dict(
        push_to_main=eligibility(events, "push"),
        pr_base_main=eligibility(events, "pull_request"),
        manual_dispatch=manual_dispatch(events),
        path_filters=encode({event: {k: v for k, v in config.items() if k in {"paths", "paths-ignore"}}
                             for event, config in events.items() if isinstance(config, dict) and set(config) & {"paths", "paths-ignore"}}),
        job_conditions=encode({job_id: job["if"] for job_id, job in jobs.items() if "if" in job}),
        secrets_usage="REFERENCED/INHERITED" if re.search(r"(?i)\bsecrets\s*[.\[]|\bsecrets\s*:\s*inherit\b", source)
                      or any("secrets" in job for job in jobs.values()) else "NO_EXPLICIT_SECRET_REFERENCE_FOUND",
        permissions=encode(permissions),
        explicit_write_permissions="YES" if any(p == "write-all" or isinstance(p, dict) and "write" in p.values() for p in permissions.values()) else "NO EXPLICIT WRITE",
        pull_request_target="YES" if "pull_request_target" in events else "NO",
        external_uses=encode([ref for ref in uses if not ref.startswith("./")]),
        download_indicators=encode(network_steps),
    )


def main():
    expected = {}
    for line in git("ls-tree", "-r", BASELINE, ".github/workflows").decode().splitlines():
        metadata, path = line.split("\t", 1)
        if Path(path).suffix in {".yml", ".yaml"}:
            expected[path] = metadata.split()[2]
    with Path(__file__).with_name("workflow-inventory.tsv").open(
        encoding="utf-8", newline=""
    ) as stream:
        reader = csv.DictReader(stream, delimiter="\t", strict=True)
        validate_header(reader.fieldnames)
        rows = list(reader)
    actual = {}
    for number, row in enumerate(rows, start=2):
        validate_row(row, number)
        path = row["workflow"]
        if path in actual:
            raise ValueError(f"Duplicate workflow: {path}")
        if row["baseline"] != BASELINE:
            raise ValueError(f"Unexpected baseline for {path}")
        actual[path] = row["git_blob_sha"]
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    wrong = sorted(path for path in expected.keys() & actual.keys() if expected[path] != actual[path])
    if len(expected) != 59:
        raise ValueError(f"Pinned baseline expected 59 workflows, found {len(expected)}")
    if missing or extra or wrong or len(rows) != len(expected):
        raise ValueError(f"{len(rows)} rows; missing={missing}, extra={extra}, wrong blobs={wrong}")
    for row in rows:
        data = git("cat-file", "blob", row["git_blob_sha"])
        digest = hashlib.sha256(data).hexdigest()
        if digest != row["content_sha256"]:
            raise ValueError(f"Incorrect content hash: {row['workflow']}")
        for field, value in extract(data.decode("utf-8-sig")).items():
            if field in JSON_COLUMNS:
                matches = json.loads(row[field]) == json.loads(value)
            elif field == "manual_dispatch" and value.startswith("Declared inputs "):
                prefix = "Declared inputs "
                try:
                    matches = row[field].startswith(prefix) and json.loads(row[field][len(prefix):]) == json.loads(value[len(prefix):])
                except ValueError as exc:
                    raise ValueError(f"{row['workflow']}: invalid JSON in {field}") from exc
            else:
                matches = row[field] == value
            if not matches:
                raise ValueError(f"{row['workflow']}: extraction mismatch in {field}")
    print(f"TSV structure and status values valid for all {len(rows)} rows")
    print(f"JSON escaping valid in all {len(JSON_COLUMNS)} JSON columns for all {len(rows)} rows")
    print(f"All 11 extracted fields match the pinned YAML for all {len(rows)} rows")
    print(f"{len(rows)}/{len(expected)} unique paths match Git blobs and SHA-256; no extra or missing rows")


if __name__ == "__main__":
    main()
