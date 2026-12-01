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


def execute(manifest, pin, output):
    """Build pinned Core requests for this detached Warehouse fixture."""
    from tools.realtime_market_feed.close_dispatch import query_export

    def seal(path, value):
        raw = runner.encode(value)
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    requests = {}
    for job in runner.load_jobs(manifest, pin):
        identity = sha256(runner.encode(job)).hexdigest()
        query = query_export(job["export"], expected_sha256=job["export_sha256"])
        parent = manifest.parent / f"{identity}-custody.json"
        parent_pin = seal(parent, {
            "schema": "aql.core.017.locked-source-export.v1",
            "source_class": "RETROSPECTIVE_NON_PIT", "trading_authority": "NONE",
            "export_sha256": job["export_sha256"], "query_sha256": query["query_sha256"],
            "registry_sha256": job["registry_sha256"], "start_ms": job["allowed_start_ms"],
            "end_exclusive_ms": job["allowed_end_ms"], "holdout_start_ms": job["holdout_start_ms"],
        })
        request = manifest.parent / f"{identity}-request.json"
        as_of = query["decision_cutoff_ms"]
        request_pin = seal(request, {
            "schema": "aql.core.detached-read-request.v1", "consumer": "FACTORY",
            "lane": "WAREHOUSE", "source": job["export"], "source_sha256": job["export_sha256"],
            "parent": str(parent), "parent_sha256": parent_pin, "start_ms": job["allowed_start_ms"],
            "end_ms": job["allowed_end_ms"], "as_of_ms": as_of, "valid_until_ms": 4102444800000,
            "max_age_ms": 4102444800000, "holdout_start_ms": job["holdout_start_ms"],
            "forward_partition": None, "trading_authority": "NONE",
        })
        requests[identity] = {"path": str(request), "sha256": request_pin}
    core_plan = manifest.parent / "core-plan.json"
    core_pin = seal(core_plan, {"schema": "atlas.018.core-requests.v1",
                                "manifest_sha256": pin, "requests": requests})
    return runner.tick(manifest, pin, output, execute_detached=True,
                       core_plan=core_plan, core_plan_sha256=core_pin)


def test_detached_execution_requires_core_plan(tmp_path, monkeypatch, capsys):
    manifest, pin, output = freeze(tmp_path, plan(tmp_path)[:1])
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("Factory ran without Core"))
    with pytest.raises(ValueError, match="018_CORE_PLAN_REQUIRED"):
        runner.tick(manifest, pin, output, execute_detached=True)
    import sys
    monkeypatch.setattr(sys, "argv", ["tick", "--manifest", str(manifest),
                                    "--manifest-sha256", pin, "--output", str(output),
                                    "--execute-detached"])
    with pytest.raises(SystemExit) as refused:
        runner.main()
    assert refused.value.code == 2
    assert "--execute-detached requires --core-plan and --core-plan-sha256" in capsys.readouterr().err
    assert not output.exists()


def test_native_ticks_distinct_jobs_wait_and_restart(tmp_path, monkeypatch):
    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    assert runner.tick(*args)["status"] == "INSPECT_ONLY"
    assert runner.report(*args)["completed"] == 0
    assert not args[-1].exists()
    first = execute(*args)
    second = execute(*args)
    assert first["experiment_id"] != second["experiment_id"]
    assert runner.report(*args)["completed"] == 2
    for result in (first, second):
        assert result["secretary_status"] == "WAIT_RESEARCH_REVIEW"
        assert result["orders"] == 0
        assert result["trading_authority"] == "NONE"
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("duplicate native execution"))
    assert execute(*args)["status"] == "WAIT_NO_NEW_ELIGIBLE_JOB"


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
            execute(*args)
    native = next(args[-1].glob("*/sanitized-research-status.json"))
    fixed = execute(*args)
    assert fixed["experiment_id"] == json.loads(native.read_bytes())["experiment_id"]
    assert execute(*args)["status"] == "WAIT_NO_NEW_ELIGIBLE_JOB"


def test_pin_overlap_expiry_and_lock_refused(tmp_path):
    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    with pytest.raises(ValueError, match="018_MANIFEST_PIN"):
        execute(args[0], "0" * 64, args[2])
    with pytest.raises(ValueError, match="018_INPUT_OUTPUT_OVERLAP"):
        execute(args[0], args[1], tmp_path / "source" / "unsafe")
    args[2].mkdir()
    with runner.exclusive(args[2]):
        with pytest.raises(OSError):
            execute(*args)
    jobs[0]["valid_until_ms"] = 1
    args = freeze(tmp_path, jobs)
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS_OR_EXTERNAL_CUSTODY_EVIDENCE"):
        execute(*args)
    assert not list(args[2].glob("*/private-research-evidence.json"))


def test_tampered_result_is_refused_by_readback_and_tick(tmp_path):
    args = freeze(tmp_path, plan(tmp_path)[:1])
    result = execute(*args)
    record = args[-1] / (result["job_id"] + ".json")
    modified = json.loads(record.read_bytes())
    modified["orders"] = 1
    record.write_bytes(runner.encode(modified))
    with pytest.raises(ValueError, match="018_RESULT_REPLAY_DRIFT"):
        runner.report(*args)
    with pytest.raises(ValueError, match="018_RESULT_REPLAY_DRIFT"):
        execute(*args)


def test_mcp_stdio_lists_and_reads_only_verified_research(tmp_path):
    import subprocess
    import sys
    from tools.atlas_018_mcp_readonly import URI, ResearchMCP

    jobs = plan(tmp_path)
    args = freeze(tmp_path, jobs)
    ready = execute(*args)
    request = [
        ("initialize", {"protocolVersion": "2025-11-25"}),
        ("resources/list", {}),
        ("resources/read", {"uri": URI}),
        ("resources/read", {"uri": "file:///private.sqlite"}),
        ("tools/call", {"name": "write"}),
    ]
    wire = "".join(json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)) + "\n"
                   for i, (method, params) in enumerate(request))
    from tests.holdout_fixture import CHILD_SETUP

    result = subprocess.run([sys.executable, "-B", "-c", CHILD_SETUP +
                             'from tools.atlas_018_mcp_readonly import main; main()',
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
    from tests.holdout_fixture import CHILD_SETUP

    child = CHILD_SETUP + """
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
from tests.test_atlas_018_research_tick import execute
execute(manifest, pin, root)
"""
    result = subprocess.run([sys.executable, "-B", "-c", child, *map(str, args)], timeout=30)
    assert result.returncode == 37
    native = next(args[-1].glob("*/sanitized-research-status.json"))
    before = json.loads(native.read_bytes())
    assert runner.report(*args)["completed"] == 0
    resumed = execute(*args)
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
    initial = execute(*first)
    assert initial["orders"] == 0
    second = freeze(tmp_path, jobs[1:])
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("new manifest reached Factory"))
    with pytest.raises(ValueError, match="018_OUTPUT_MANIFEST_DRIFT"):
        execute(*second)


def test_factory_execution_has_no_job_or_admission_callback_bypass(tmp_path, monkeypatch):
    manifest, pin, output = freeze(tmp_path, plan(tmp_path))
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("unadmitted Factory execution"))
    assert not hasattr(runner, "_execute_admitted")
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        runner.tick_from_core(manifest, pin, output, None, None, admit=lambda *_: None)
    path = manifest.with_name("wrong-plan.json")
    raw = runner.encode({"schema": "atlas.018.core-requests.v1",
                         "manifest_sha256": pin, "requests": {"unlisted-job": {}}})
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="018_CORE_PLAN_BINDING"):
        runner.tick_from_core(manifest, pin, output, path, sha256(raw).hexdigest())
    assert not output.exists()


def test_output_root_refuses_core_plan_rebinding_and_unbound_legacy_results(tmp_path, monkeypatch):
    manifest, pin, output = freeze(tmp_path, plan(tmp_path)[:1])
    assert execute(manifest, pin, output)["orders"] == 0
    core_plan = manifest.parent / "core-plan.json"
    original = core_plan.read_bytes()
    core_plan.write_bytes(original + b"\n")
    alternate_pin = sha256(core_plan.read_bytes()).hexdigest()
    monkeypatch.setattr(runner.research, "execute", lambda _: pytest.fail("core plan drift reached Factory"))
    with pytest.raises(ValueError, match="018_OUTPUT_CORE_PLAN_DRIFT"):
        runner.tick_from_core(manifest, pin, output, core_plan, alternate_pin)
    binding = output / "research-manifest.json"
    assert json.loads(binding.read_bytes()) == {
        "manifest_sha256": pin, "core_plan_sha256": sha256(original).hexdigest(),
    }
    binding.write_bytes(runner.encode({"manifest_sha256": pin}))
    with pytest.raises(ValueError, match="018_OUTPUT_CORE_PLAN_DRIFT"):
        runner.report(manifest, pin, output)
    with pytest.raises(ValueError, match="018_OUTPUT_CORE_PLAN_DRIFT"):
        runner.tick_from_core(manifest, pin, output, core_plan, alternate_pin)
