"""017 owner one-shot: generated detached native custody only; no original inputs."""
from argparse import Namespace
from datetime import datetime, timezone
from hashlib import sha256

import pytest

from aql.warehouse.engine import DAY
from tests.test_warehouse import fixture, warehouse, START, KEY
from tools.atlas_017_owner_one_shot import execute, frozen_assets, selected_window, STEP


def options(tmp_path, registry_sha):
    return Namespace(detached_root=tmp_path/"detached", export=None,
                     export_sha256=None, registry_sha256=registry_sha,
                     custody_reference="GENERATED_DETACHED_FIXTURE_PROOF",
                     rights_reference="GENERATED_FIXTURE_RESEARCH_ONLY",
                     allowed_start_ms=START, allowed_end_ms=START+480*60000,
                     valid_until_ms=int(datetime.now(timezone.utc).timestamp()*1000)+3600000,
                     holdout_start_ms=1795392000000,
                     output=tmp_path/"output", preflight_only=True)


def prepare(tmp_path):
    wh = warehouse(tmp_path/"detached")
    raw, checksum = fixture(count=480)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START+DAY)
    native = wh.query("15m",START,START+480*60000,
                      cutoff_ms=START+DAY,include_registry=True)
    return options(tmp_path,native["registry"]["snapshot_sha256"])


def test_one_shot_native_detached_preflight_and_replay(tmp_path):
    args = prepare(tmp_path)
    definition, costs = frozen_assets()
    assert definition["digest"] and costs["sha256"]
    first = execute(args)
    again = execute(args)
    assert first == again
    assert first["bars"] == 32
    assert first["status"] == "017_PREFLIGHT_VERIFIED_NO_RESEARCH_RUN"
    assert (args.output/"research-plan.json").is_file()
    assert not (args.output/"results").exists()
    args.preflight_only = False
    result = execute(args)
    replay = execute(args)
    assert result["status"] == "017_BOUNDED_RETROSPECTIVE_RESEARCH_COMPLETED"
    assert result["secretary_status"] == "WAIT_RESEARCH_REVIEW"
    assert result["orders"] == 0
    assert result["discoverer"] == "NOT_RUN_SEPARATE_PROOF_REQUIRED"
    assert (args.output/"private-research-evidence.json").is_file()
    raw = (args.output/"private-research-evidence.json").read_bytes()
    assert sha256(raw).hexdigest() == result["private_evidence_sha256"]
    assert (args.output/"sanitized-research-status.json").is_file()
    assert replay == result


def test_detached_pin_and_journal_fail_closed(tmp_path):
    args = prepare(tmp_path)
    args.registry_sha256 = "0"*64
    with pytest.raises(ValueError, match="017_EXACT_SOURCE_NOT_FOUND"):
        execute(args)
    args = options(tmp_path,"0"*64)
    journal = tmp_path/"detached"/"bars"/"unrelated.sqlite-wal"
    journal.write_bytes(b"live")
    with pytest.raises(ValueError, match="017_NOT_QUIESCENT_DETACHED_SNAPSHOT"):
        execute(args)


def test_absent_permission_and_missing_grid_refused(tmp_path):
    args = prepare(tmp_path)
    args.rights_reference = ""
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS"):
        execute(args)
    with pytest.raises(ValueError, match="017_NO_COVERED_NON_HOLDOUT_SLICE"):
        selected_window({"covered_intervals":[[START,START+20*STEP]]},
                        START,START+20*STEP)


def test_sealed_holdout_and_expired_rights_denied(tmp_path):
    args = prepare(tmp_path)
    args.holdout_start_ms = START+15*60000
    with pytest.raises(ValueError, match="017_HOLDOUT_OR_NON_HOLDOUT_BOUND_REQUIRED"):
        execute(args)
    args.holdout_start_ms = 1795392000000
    args.valid_until_ms = 4102444800000
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS_OR_EXTERNAL_CUSTODY_EVIDENCE"):
        execute(args)


def test_detached_snapshot_containing_sealed_holdout_never_traversed(tmp_path):
    wh = warehouse(tmp_path/"detached")
    raw, checksum = fixture(count=1440)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START+DAY)
    holdout = 1795392000000
    key = KEY.replace("2024-01-01", "2026-11-23")
    raw, checksum = fixture(start=holdout, key=key, unit=1000)
    with wh.writer():
        wh.import_archive(raw, checksum, key, observed_ms=holdout + DAY)
        # Seal the synthetic mixed-window source through the ingestion path.
        registry_pin = wh.report()["registry"]["snapshot_sha256"]
    args = options(tmp_path, registry_pin)
    with pytest.raises(ValueError, match="017_DETACHED_ROOT_CONTAINS_SEALED_HOLDOUT_USE_EXPORT"):
        execute(args)


def test_detached_export_refuses_busy_native_writer_without_source_changes(tmp_path):
    import subprocess
    import sys

    args = prepare(tmp_path)
    source = args.detached_root

    def hashes():
        return {p.relative_to(source): sha256(p.read_bytes()).hexdigest()
                for p in source.rglob("*") if p.is_file()}

    before = hashes()
    code = """
from pathlib import Path
import sys
from tests.test_warehouse import warehouse
with warehouse(Path(sys.argv[1])).writer():
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen([sys.executable, "-B", "-c", code, str(source)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as worker:
        try:
            assert worker.stdout.readline().strip() == "LOCKED"
            with pytest.raises(ValueError, match="017_DETACHED_WRITER_BUSY"):
                execute(args)
            assert not (args.output / "exports").exists()
        finally:
            worker.stdin.write("\n")
            worker.stdin.flush()
        assert worker.wait(timeout=10) == 0
    result = execute(args)
    assert result["status"] == "017_PREFLIGHT_VERIFIED_NO_RESEARCH_RUN"
    assert (args.output / "exports/custody.json").is_file()
    assert hashes() == before


def test_interrupted_export_publish_never_exposes_partial_file(tmp_path, monkeypatch):
    from tools.atlas_017_owner_one_shot import write_immutable

    target = tmp_path / "export.json"
    with monkeypatch.context() as patcher:
        def fail_link(*_):
            raise OSError("interrupted before publication")
        patcher.setattr("os.link", fail_link)
        with pytest.raises(OSError, match="interrupted"):
            write_immutable(target, b'{"sealed":true}')
    assert not target.exists()
    assert not list(tmp_path.iterdir())
    write_immutable(target, b'{"sealed":true}')
    write_immutable(target, b'{"sealed":true}')
    with pytest.raises(ValueError, match="017_OUTPUT_CONFLICT"):
        write_immutable(target, b'{}')


def test_prepare_private_intake_is_pinned_replay_and_never_runs_factory(tmp_path):
    import json
    from tools.atlas_017_owner_one_shot import prepare_intake

    args = prepare(tmp_path)
    result = prepare_intake(args)
    assert result == prepare_intake(args)
    assert result["status"] == "CORE_017_SOURCE_INTAKE_READY"
    assert result["original_run"] == "NOT_STARTED"
    assert not (args.output / "results").exists()
    raw = (args.output / result["private_intake_name"]).read_bytes()
    assert sha256(raw).hexdigest() == result["private_intake_sha256"]
    intake = json.loads(raw)
    assert intake["schema"] == "aql.017.private-owner-intake.v1"
    assert intake["environment"]["ATLAS017_DETACHED_ROOT"] == str(args.detached_root)
    assert intake["environment"]["ATLAS017_REGISTRY_SHA256"] == args.registry_sha256
    assert "ATLAS017_DETACHED_EXPORT" not in intake["environment"]

    args.rights_reference = ""
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS"):
        prepare_intake(args)


def test_canonical_single_day_export_matches_native_query_and_refuses_unsafe_inputs(tmp_path):
    from time import time_ns
    from tools.atlas_017_canonical_export import export, export_and_research

    wh = warehouse(tmp_path / "source")
    raw, checksum = fixture(count=480)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START + DAY)
    native = wh.query("15m", START, START + 32 * STEP,
                      cutoff_ms=START + DAY, include_registry=True)
    (tmp_path / "detached").mkdir()
    output = tmp_path / "detached" / "export.json"
    before = {p.relative_to(wh.root): sha256(p.read_bytes()).hexdigest()
              for p in wh.root.rglob("*") if p.is_file()}
    params = dict(registry_sha256=native["registry"]["snapshot_sha256"],
                  begin=START, end=START + 32 * STEP, holdout_start=1795392000000,
                  rights_ref="generated", custody_ref="generated",
                  live_access_ref="generated", valid_until_ms=time_ns() // 1_000_000 + 60000)
    proof = export(wh, output, **params)
    import json
    assert json.loads(output.read_bytes()) == native
    assert export(wh, output, **params) == proof
    assert before == {p.relative_to(wh.root): sha256(p.read_bytes()).hexdigest()
                      for p in wh.root.rglob("*") if p.is_file()}
    result = export_and_research(wh, output, tmp_path / "research", **params)
    assert result["intake"]["status"] == "CORE_017_SOURCE_INTAKE_READY"
    assert result["research"]["secretary_status"] == "WAIT_RESEARCH_REVIEW"
    assert result["research"]["orders"] == 0
    assert result == export_and_research(wh, output, tmp_path / "research", **params)
    assert before == {p.relative_to(wh.root): sha256(p.read_bytes()).hexdigest()
                      for p in wh.root.rglob("*") if p.is_file()}
    from tools.atlas_017_discoverer_review import review
    baseline = tmp_path / "research" / "sanitized-research-status.json"
    baseline_sha = sha256(baseline.read_bytes()).hexdigest()
    destination = tmp_path / "research" / "discoverer-review.json"
    discovery = review(output, proof["export_sha256"], baseline, baseline_sha, destination)
    assert discovery["denominator"] == 32
    assert all(sum(c["counts"].values()) == 32 for c in discovery["comparisons"])
    assert discovery["orders"] == 0
    assert discovery == review(output, proof["export_sha256"], baseline, baseline_sha, destination)
    with pytest.raises(ValueError, match="017_DISCOVERER_BASELINE_PIN"):
        review(output, proof["export_sha256"], baseline, "0" * 64, destination)
    alternate = output.with_name("unpublished.json")
    with pytest.raises(ValueError, match="017_CANONICAL_SCOPED_AUTHORITY_REQUIRED"):
        export(wh, alternate, **dict(params, live_access_ref=""))
    with pytest.raises(ValueError, match="017_CANONICAL_SINGLE_PRE_HOLDOUT_DAY_REQUIRED"):
        export(wh, alternate, **dict(params, holdout_start=params["end"]))
    mark = native["registry"]["event_watermark"]
    next_event = wh.path(f"catalog/registry/event-{mark + 1:012d}.json")
    next_event.write_bytes(b"new generation")
    with pytest.raises(ValueError, match="017_CANONICAL_GENERATION_DRIFT"):
        export(wh, alternate, **params)
    next_event.unlink()
    sidecar = wh.path("bars/2024-01-01.sqlite-wal")
    sidecar.write_bytes(b"not opened")
    with pytest.raises(ValueError, match="017_CANONICAL_SIDECAR"):
        export(wh, alternate, **params)
    assert not alternate.exists()

def test_direct_detached_snapshot_export_rejects_alternate_holdout(tmp_path):
    from tools.atlas_017_owner_one_shot import detached_export

    args = options(tmp_path, "0" * 64)
    args.holdout_start_ms = 1795392000001
    with pytest.raises(ValueError, match="017_HOLDOUT_OR_NON_HOLDOUT_BOUND_REQUIRED"):
        detached_export(args, args.output)
    assert not args.output.exists()
