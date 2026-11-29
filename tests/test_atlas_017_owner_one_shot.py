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
                     holdout_start_ms=START+DAY,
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
    with pytest.raises(ValueError, match="017_REGISTRY_EXTERNAL_PIN_DRIFT"):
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
    args.holdout_start_ms = START+DAY
    args.valid_until_ms = 4102444800000
    with pytest.raises(ValueError, match="017_MISSING_RIGHTS_OR_EXTERNAL_CUSTODY_EVIDENCE"):
        execute(args)


def test_detached_snapshot_containing_sealed_holdout_never_traversed(tmp_path):
    wh = warehouse(tmp_path/"detached")
    raw, checksum = fixture(count=1440)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START+DAY)
    native = wh.query("15m",START,START+480*60000,
                      cutoff_ms=START+DAY,include_registry=True)
    args = options(tmp_path,native["registry"]["snapshot_sha256"])
    args.holdout_start_ms = START+480*60000
    with pytest.raises(ValueError, match="017_DETACHED_ROOT_CONTAINS_SEALED_HOLDOUT_USE_EXPORT"):
        execute(args)
