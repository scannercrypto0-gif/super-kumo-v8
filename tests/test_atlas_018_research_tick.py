from hashlib import sha256
import json
import time

import pytest

from aql.warehouse.engine import DAY
from tests.test_warehouse import fixture, warehouse, START, KEY
from tools import atlas_018_research_tick as runner


def plan(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    wh = warehouse(tmp_path / "warehouse")
    raw, checksum = fixture(count=960)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START + DAY)
    jobs = []
    for index in range(2):
        start = START + index * 480 * 60_000
        end = start + 480 * 60_000
        query = wh.query("15m", start, end, cutoff_ms=START + DAY, include_registry=True)
        export = source / f"export-{index}.json"
        body = json.dumps(query).encode()
        export.write_bytes(body)
        jobs.append(dict(export=str(export), export_sha256=sha256(body).hexdigest(),
                         registry_sha256=query["registry"]["snapshot_sha256"],
                         custody_reference="GENERATED_FIXTURE", rights_reference="GENERATED_FIXTURE",
                         allowed_start_ms=start, allowed_end_ms=end, holdout_start_ms=1795392000000,
                         valid_until_ms=time.time_ns() // 1_000_000 + 3_600_000))
    return jobs


@pytest.mark.parametrize("boundary", [1795391999999, 1795392000001, 1795392000000.0])
def test_pinned_manifest_cannot_override_project_holdout(tmp_path, boundary):
    jobs = plan(tmp_path)[:1]
    jobs[0]["holdout_start_ms"] = boundary
    args = freeze(tmp_path, jobs)
    with pytest.raises(ValueError, match="018_HOLDOUT_SCOPE"):
        runner.tick(*args)
    assert not args[-1].exists()


def freeze(tmp_path, jobs):
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    manifest = config / "jobs.json"
    raw = runner.encode(dict(schema="atlas.018.detached-jobs.v1", jobs=jobs))
    manifest.write_bytes(raw)
    return manifest, sha256(raw).hexdigest(), tmp_path / "output"


def test_native_ticks_distinct_jobs_wait_and_restart(tmp_path, monkeypatch):
    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    assert runner.tick(*args)["status"] == "INSPECT_ONLY"
    assert runner.report(*args)["completed"] == 0
    assert not args[-1].exists()
    first = runner.tick(*args, execute_detached=True)
    second = runner.tick(*args, execute_detached=True)
    assert first["experiment_id"] != second["experiment_id"]
    assert runner.report(*args)["completed"] == 2
    for result in (first, second):
        assert result["secretary_status"] == "WAIT_RESEARCH_REVIEW"
        assert result["orders"] == 0
        assert result["trading_authority"] == "NONE"
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("duplicate native execution"))
    assert runner.tick(*args, execute_detached=True)["status"] == "WAIT_NO_NEW_ELIGIBLE_JOB"


def test_recovery_after_native_commit_reuses_exact_result(tmp_path, monkeypatch):
    args = freeze(tmp_path, plan(tmp_path)[:1])
    original = runner.research.write_immutable

    def interrupted(path, raw):
        if path.parent == args[-1] and path.name != "research-manifest.json":
            raise OSError("simulated loss before job receipt publication")
        original(path, raw)

    with monkeypatch.context() as patch:
        patch.setattr(runner.research, "write_immutable", interrupted)
        with pytest.raises(OSError, match="simulated loss"):
            runner.tick(*args, execute_detached=True)
    native = next(args[-1].glob("*/sanitized-research-status.json"))
    fixed = runner.tick(*args, execute_detached=True)
    assert fixed["experiment_id"] == json.loads(native.read_bytes())["experiment_id"]
    assert runner.tick(*args, execute_detached=True)["status"] == "WAIT_NO_NEW_ELIGIBLE_JOB"


def test_pin_overlap_expiry_and_lock_refused(tmp_path):
    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    with pytest.raises(ValueError, match="018_MANIFEST_PIN"):
        runner.tick(args[0], "0" * 64, args[2], execute_detached=True)
    with pytest.raises(ValueError, match="018_INPUT_OUTPUT_OVERLAP"):
        runner.tick(args[0], args[1], tmp_path / "source" / "unsafe", execute_detached=True)
    args[2].mkdir()
    with runner.exclusive(args[2]):
        with pytest.raises(OSError):
            runner.tick(*args, execute_detached=True)
    jobs[0]["valid_until_ms"] = 1
    args = freeze(tmp_path, jobs)
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS_OR_EXTERNAL_CUSTODY_EVIDENCE"):
        runner.tick(*args, execute_detached=True)
    assert not list(args[2].glob("*/private-research-evidence.json"))


def test_tampered_result_is_refused_by_readback_and_tick(tmp_path):
    args = freeze(tmp_path, plan(tmp_path)[:1])
    result = runner.tick(*args, execute_detached=True)
    record = args[-1] / (result["job_id"] + ".json")
    modified = json.loads(record.read_bytes())
    modified["orders"] = 1
    record.write_bytes(runner.encode(modified))
    with pytest.raises(ValueError, match="018_RESULT_REPLAY_DRIFT"):
        runner.report(*args)
    with pytest.raises(ValueError, match="018_RESULT_REPLAY_DRIFT"):
        runner.tick(*args, execute_detached=True)


def test_mcp_stdio_lists_and_reads_only_verified_research(tmp_path):
    import subprocess
    import sys
    from tools.atlas_018_mcp_readonly import URI, ResearchMCP

    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    ready = runner.tick(*args, execute_detached=True)
    request = [
        ("initialize", {"protocolVersion": "2025-11-25"}),
        ("resources/list", {}),
        ("resources/read", {"uri": URI}),
        ("resources/read", {"uri": "file:///private.sqlite"}),
        ("tools/call", {"name": "write"}),
    ]
    wire = "".join(json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)) + "\n"
                   for i, (method, params) in enumerate(request))
    result = subprocess.run([sys.executable, "-B", "-m", "tools.atlas_018_mcp_readonly",
                             "--manifest", str(args[0]), "--manifest-sha256", args[1],
                             "--output", str(args[2])], input=wire, text=True, capture_output=True,
                            check=True, timeout=20)
    messages = [json.loads(line) for line in result.stdout.splitlines()]
    assert [x["id"] for x in messages] == list(range(5))
    assert messages[1]["result"]["resources"][0]["uri"] == URI
    data = json.loads(messages[2]["result"]["contents"][0]["text"])
    assert data["status"] == "VERIFIED_RESULTS_AVAILABLE"
    assert data["results"][0]["experiment_id"] == ready["experiment_id"]
    assert data["results"][0]["orders"] == 0
    assert str(tmp_path) not in result.stdout
    assert all(m["error"]["code"] == -32602 for m in messages[3:])
    server = ResearchMCP(*args, clock=lambda: (jobs[0]["valid_until_ms"], 1))
    assert server.current_view()["status"] == "STALE"
    record = args[2] / (ready["job_id"] + ".json")
    record.write_text("{}", encoding="utf-8")
    assert server.current_view()["status"] == "UNKNOWN"


def test_process_death_after_native_commit_reuses_identity(tmp_path):
    import subprocess
    import sys

    args = freeze(tmp_path, plan(tmp_path)[:1])
    child = """
import os, sys
from pathlib import Path
from tools import atlas_018_research_tick as r
manifest, pin, root = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
original = r.research.write_immutable
def interrupted(path, raw):
    if path.parent == root and path.name.endswith('.json') and path.name != 'research-manifest.json':
        os._exit(37)
    original(path, raw)
r.research.write_immutable = interrupted
r.tick(manifest, pin, root, execute_detached=True)
"""
    result = subprocess.run([sys.executable, "-B", "-c", child, *map(str, args)], timeout=30)
    assert result.returncode == 37
    native = next(args[-1].glob("*/sanitized-research-status.json"))
    before = json.loads(native.read_bytes())
    assert runner.report(*args)["completed"] == 0
    resumed = runner.tick(*args, execute_detached=True)
    assert resumed["experiment_id"] == before["experiment_id"]
    assert runner.report(*args)["completed"] == 1


def test_manifest_preparation_from_pinned_intakes_never_runs_research(tmp_path):
    jobs = plan(tmp_path)
    intake = tmp_path / "intake"
    intake.mkdir()
    refs = []
    for index, job in enumerate(jobs):
        env = {"ATLAS017_" + key.upper(): str(value) for key, value in job.items()
               if key != "export"}
        env["ATLAS017_DETACHED_EXPORT"] = job["export"]
        raw = runner.encode({"schema": "aql.017.private-owner-intake.v1", "environment": env})
        path = intake / f"intake-{index}.json"
        path.write_bytes(raw)
        refs.append((str(path), sha256(raw).hexdigest()))
    config = tmp_path / "config"
    config.mkdir()
    target = config / "jobs.json"
    result = runner.prepare_manifest(refs[::-1], target)
    assert result["status"] == "MANIFEST_PREPARED_NO_EXECUTION"
    assert runner.load_jobs(target, result["manifest_sha256"]) == jobs
    assert not (tmp_path / "output").exists()
    with pytest.raises(ValueError, match="018_MANIFEST_PIN"):
        runner.prepare_manifest([refs[0], (refs[1][0], "0" * 64)], target)


def test_repeated_tick_refuses_manifest_rebinding(tmp_path, monkeypatch):
    jobs = plan(tmp_path)
    first = freeze(tmp_path, jobs[:1])
    initial = runner.tick(*first, execute_detached=True)
    assert initial["orders"] == 0
    second = freeze(tmp_path, jobs[1:])
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("new manifest reached Factory"))
    with pytest.raises(ValueError, match="018_OUTPUT_MANIFEST_DRIFT"):
        runner.tick(*second, execute_detached=True)
