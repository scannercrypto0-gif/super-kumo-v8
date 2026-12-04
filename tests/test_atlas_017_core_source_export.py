"""Core 017 native export bridge: generated sources ONLY, no owner data."""
from argparse import Namespace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from tests.test_atlas_017_owner_one_shot import prepare, options
from tests.test_warehouse import warehouse, fixture, START, DAY, KEY
from tools.atlas_017_core_source_export import export_and_prepare
from tools.atlas_holdout import HOLDOUT_START_MS
from research_wp_r0.aql_warehouse_research_export_v1 import query_export


def authorized(tmp_path, *, with_source=True):
    native = prepare(tmp_path) if with_source else None
    return Namespace(
        source_root=tmp_path / "detached",
        registry_sha256=native.registry_sha256 if native else "0" * 64,
        source_authorization_reference="TEST_ONLY_EXPLICIT_ORIGINAL_READ",
        custody_reference="TEST_ONLY_DETACHED_CUSTODY",
        rights_reference="TEST_ONLY_RESEARCH_RIGHTS",
        allowed_start_ms=START,
        allowed_end_ms=START + 480 * 60000,
        holdout_start_ms=1795392000000,
        valid_until_ms=int(datetime.now(timezone.utc).timestamp()*1000) + 3600000,
        escrow_root=tmp_path / "escrow",
        output_root=tmp_path / "output",
        authorized_original_read=True,
    )


def test_core_locked_native_export_reuses_existing_intake(tmp_path):
    args = authorized(tmp_path)
    out = export_and_prepare(args, fixture_source=True)
    assert out["status"] == "CORE_017_SOURCE_INTAKE_READY"
    assert out["original_research_run"] == "NOT_STARTED"
    assert out["orders"] == 0
    native_file = args.escrow_root / "native-query.json"
    assert sha256(native_file.read_bytes()).hexdigest() == out["export_sha256"]
    readback = query_export(native_file, expected_sha256=out["export_sha256"], max_end_ms=HOLDOUT_START_MS)
    assert readback["required_bar_count"] == 32
    assert (args.escrow_root / "custody.json").is_file()
    assert (args.output_root / "private-owner-intake.json").is_file()
    assert not (args.output_root / "results").exists()
    assert not (args.output_root / "sanitized-research-status.json").exists()
    with pytest.raises(ValueError, match="CORE017_CREATE_ONLY"):
        export_and_prepare(args, fixture_source=True)


def test_core_requires_scoped_source_authorization_before_read(tmp_path):
    args = authorized(tmp_path, with_source=False)
    args.authorized_original_read = False
    with pytest.raises(ValueError, match="CORE017_EXPLICIT_READ_AUTHORITY"):
        export_and_prepare(args, fixture_source=True)
    assert not args.escrow_root.exists()


def test_core_does_not_traverse_a_source_containing_holdout(tmp_path):
    root = tmp_path / "detached"
    wh = warehouse(root)
    raw, checksum = fixture(count=1440)
    with wh.writer():
        wh.import_archive(raw, checksum, KEY, observed_ms=START + DAY)
    holdout = 1795392000000
    key = KEY.replace("2024-01-01", "2026-11-23")
    raw, checksum = fixture(start=holdout, key=key, unit=1000)
    with wh.writer():
        wh.import_archive(raw, checksum, key, observed_ms=holdout + DAY)
        # Seal the synthetic mixed-window source through the ingestion path.
        registry_pin = wh.report()["registry"]["snapshot_sha256"]
    args = authorized(tmp_path, with_source=False)
    args.registry_sha256 = registry_pin
    with pytest.raises(ValueError, match="CORE017_SOURCE_CONTAINS_SEALED_HOLDOUT_STOP"):
        export_and_prepare(args, fixture_source=True)
    assert not args.escrow_root.exists()
    assert not args.output_root.exists()


def test_core_refuses_wrong_pin_and_live_alias(tmp_path):
    args = authorized(tmp_path)
    args.registry_sha256 = "0" * 64
    with pytest.raises(ValueError, match="CORE017_EXTERNAL_REGISTRY_PIN_NOT_FOUND"):
        export_and_prepare(args, fixture_source=True)
    # Production entry does not allow test roots, regardless of registry pin.
    with pytest.raises(ValueError, match="CORE017_APPROVED_WINDOWS_WAREHOUSE_ONLY"):
        export_and_prepare(args, fixture_source=False)


def test_core_rejects_an_advanced_generation_before_reading_any_shard(tmp_path, monkeypatch):
    args = authorized(tmp_path)
    registry = args.source_root / "catalog" / "registry"
    events = sorted(registry.glob("event-*.json"))
    next_sequence = int(events[-1].stem.split("-")[1]) + 1
    (registry / f"event-{next_sequence:012d}.json").write_text("{}")

    def unexpected_read(*args, **kwargs):
        pytest.fail("stale Registry reached the source payload reader")

    monkeypatch.setattr("tools.atlas_017_canonical_export.read_day", unexpected_read)
    with pytest.raises(ValueError, match="017_CANONICAL_GENERATION_DRIFT"):
        export_and_prepare(args, fixture_source=True)
    assert not args.escrow_root.exists()
    assert not args.output_root.exists()

def test_core_source_export_rejects_alternate_holdout_before_source_access(tmp_path):
    args = authorized(tmp_path, with_source=False)
    args.holdout_start_ms = 1795392000001
    with pytest.raises(ValueError, match="CORE017_WINDOW_OR_HOLDOUT_AUTHORITY"):
        export_and_prepare(args, fixture_source=True)
    assert not args.escrow_root.exists()
