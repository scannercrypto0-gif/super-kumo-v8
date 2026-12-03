"""Native warehouse-to-Secretary slice on generated, detached data."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from aql.warehouse.engine import DAY
from tools.atlas_holdout import HOLDOUT_START_MS
from research_wp_r0.aql_warehouse_research_export_v1 import query_export
from tests.test_warehouse import fixture, warehouse, START, KEY
from tools.atlas_017_research import factory, run, seal


def test_native_export_research_replay(tmp_path):
    original = tmp_path / "warehouse"
    wh = warehouse(original)
    raw, check = fixture(count=180)
    with wh.writer():
        wh.import_archive(raw, check, KEY, observed_ms=START + DAY)
    source = tmp_path / "detached"
    source.mkdir()
    export = source / "export.json"
    native = wh.query("15m", START, START + 180 * 60000,
                      cutoff_ms=START + DAY, include_registry=True)
    export.write_text(json.dumps(native), encoding="utf-8")
    pin = sha256(export.read_bytes()).hexdigest()
    costs = {k: "1" for k in factory.COST_KEYS}
    costs["funding_bps_per_bar"] = "0"
    cost = seal(dict(schema=factory.COST_SCHEMA, costs=costs, market="SPOT", direction="LONG",
                     scenario_class="SYNTHETIC_TEST_EXPLICIT", owner_operator_authorized=False,
                     fill_semantics="NEXT_ELIGIBLE_OPEN_UNKNOWN_ON_INTRABAR_TOUCH",
                     holdout="SEALED_UNOPENED", trading_authority="NONE"))
    definition = json.loads(Path("tools/strategy_service_offline/fixtures/strategies.json")
                            .read_text(encoding="utf-8"))[0]["payload"]["definition"]
    args = export, pin, definition, cost, tmp_path / "output"
    kwargs = dict(rights_reference="generated fixture", valid_until_ms=4102444800000)
    result = run(*args, **kwargs)
    replay = run(*args, **kwargs)
    assert replay["query_sha256"] == result["query_sha256"]
    assert replay["modeled"] == result["modeled"]
    for key in ("experiment_id", "factory_package_sha256", "secretary_route_sha256"):
        assert replay["secretary"][key] == result["secretary"][key]
    assert sum(result["opportunities"].values()) == 12
    assert result["secretary"]["status"] == "WAIT_RESEARCH_REVIEW"
    assert result["experimental"]["historical_pit"] == "NOT_ATTESTED"
    assert result["secretary"]["trading_authority"] == "NONE"
    import sqlite3
    from contextlib import closing
    from tools.atlas_017_research import TABLE
    from tools.atlas_research_evolution import catalog_generated_context, retain_generated_context
    db = args[-1] / result["secretary"]["experiment_id"] / "results.sqlite"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        package = json.loads(connection.execute(f"SELECT document FROM {TABLE}").fetchone()[0])
    query = query_export(export, expected_sha256=pin, max_end_ms=HOLDOUT_START_MS)
    inputs = (query, result["query_sha256"], package,
              result["secretary"]["factory_package_sha256"], tmp_path / "memory.json")
    scope = dict(fixture_reference="GENERATED_FIXTURE_ONLY")
    memory = retain_generated_context(*inputs, **scope)
    assert json.loads((tmp_path / "memory.json").read_bytes()) == memory
    assert len(memory["decisions"]) == 12
    assert len(memory["outcomes"]) == len(package["trade_event_ledger"]["outcomes"])
    assert all(row["context"]["state"] == "UNKNOWN" for row in memory["decisions"])
    assert retain_generated_context(*inputs, **scope) == memory
    alternate_cost = seal({**{k: v for k, v in cost.items() if k != "sha256"},
                           "costs": {**cost["costs"], "fee_entry_bps": "2"}})
    other = run(*args[:3], alternate_cost, args[-1], **kwargs)
    db = args[-1] / other["secretary"]["experiment_id"] / "results.sqlite"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        other_package = json.loads(connection.execute(f"SELECT document FROM {TABLE}").fetchone()[0])
    other_path = tmp_path / "other-memory.json"
    other_memory = retain_generated_context(query, result["query_sha256"], other_package,
        other["secretary"]["factory_package_sha256"], other_path, **scope)
    first = (tmp_path / "memory.json", memory["sha256"])
    second = (other_path, other_memory["sha256"])
    catalog_path = tmp_path / "catalog.json"
    from research_wp_r0.attempt_ledger import AttemptLedger
    ledger = AttemptLedger(tmp_path / "attempts.sqlite")
    failed = ledger.record_attempt(dict(state="FAILED", family_id="fixture-family",
        candidate_id="failed", input_digest="a" * 64, strategy_digest="b" * 64,
        error_type="FixtureFailure"))
    checkpoint = ledger.record_attempt(dict(state="INVALID", family_id="fixture-family",
        candidate_id="rejected", input_digest="c" * 64, error_type="FixtureRejection"))
    attempt_sources = [(ledger, checkpoint), (ledger, checkpoint)]
    catalog = catalog_generated_context([first, second, first], catalog_path,
                                        attempt_ledgers=attempt_sources)
    assert [list(row["transitions"]) for row in catalog["attempts"]] == [["FAILED"], ["INVALID"]]
    assert len(catalog["attempt_checkpoints"]) == 1
    with pytest.raises(ValueError, match="EVOLUTION_ATTEMPT_CHECKPOINT"):
        catalog_generated_context([first], catalog_path, attempt_ledgers=[(ledger, failed)])
    assert len(catalog["records"]) == 2
    assert sum(row["decisions"] for row in catalog["records"]) == 24
    assert catalog_generated_context([second, first], catalog_path, attempt_ledgers=[(ledger, checkpoint)]) == catalog
    with pytest.raises(ValueError, match="EVOLUTION_PARENT_PIN"):
        catalog_generated_context([(other_path, memory["sha256"])], catalog_path)
    with pytest.raises(ValueError, match="EVOLUTION_PARENT_PIN"):
        retain_generated_context(query, "0" * 64, *inputs[2:], **scope)
    with pytest.raises(ValueError, match="EXPORT_BYTE_PIN"):
        query_export(export, expected_sha256="0" * 64, max_end_ms=HOLDOUT_START_MS)
    native["bars"][0]["available_at_ms"] = native["cutoff_ms"] + 1
    export.write_text(json.dumps(native), encoding="utf-8")
    with pytest.raises(ValueError, match="EXPORT_PROJECTION_BINDING"):
        query_export(export, expected_sha256=sha256(export.read_bytes()).hexdigest(), max_end_ms=HOLDOUT_START_MS)


def test_context_availability_and_staleness():
    from tools.atlas_research_evolution import STEP, trend

    bars = [dict(bar_open_ms=i * STEP, bar_close_ms=(i + 1) * STEP - 1,
                 observation_lower_bound_ms=(i + 1) * STEP, close=i + 1,
                 bar_checksum=str(i) * 64) for i in range(3)]
    assert trend(bars, 2 * STEP)["state"] == "UP"
    bars[1]["observation_lower_bound_ms"] += 1
    assert trend(bars, 2 * STEP)["state"] == "UNKNOWN"
    assert trend(bars, 6 * STEP)["reason"] == "STALE"
    assert trend([bars[0], bars[2]], 3 * STEP)["reason"] == "CONTEXT_GAP"


def catalog_memory(tmp_path):
    """Explicit generated parent for isolating native AttemptLedger histories."""
    memory = seal(dict(schema="aql.research.generated-context-memory.v1",
        evidence="GENERATED_FIXTURE_ONLY", holdout="SEALED_UNOPENED",
        trading_authority="NONE", source_sha256="a" * 64, window=[0, 900000],
        query_sha256="b" * 64, strategy_sha256="c" * 64,
        config_sha256="d" * 64, cost_sha256="e" * 64, policy_sha256="f" * 64,
        factory_package_sha256="1" * 64, decisions=[], outcomes=[]))
    path = tmp_path / "generated-memory.json"
    path.write_text(json.dumps(memory), encoding="utf-8")
    return [(path, memory["sha256"])]


def attempt_source(tmp_path, name, states):
    from research_wp_r0.attempt_ledger import AttemptLedger
    ledger = AttemptLedger(tmp_path / (name + ".sqlite"))
    for state in states:
        anchor = ledger.record_attempt(dict(state=state, family_id="fixture-family",
            candidate_id="same-candidate", input_digest="a" * 64,
            strategy_digest="b" * 64))
    return ledger, anchor


@pytest.mark.parametrize("left,right,pending", [
    ("FAILED", "INVALID", False),
    ("FAILED", "INVALID", True),
    ("FAILED", "ABANDONED", True),
])
def test_cross_ledger_terminal_conflict_never_publishes(tmp_path, left, right, pending):
    from tools.atlas_research_evolution import catalog_generated_context
    memories = catalog_memory(tmp_path)
    prefix = ("PENDING",) if pending else ()
    a = attempt_source(tmp_path, "first", prefix + (left,))
    b = attempt_source(tmp_path, "second", prefix + (right,))
    retained = tmp_path / "retained.json"
    catalog_generated_context(memories, retained, attempt_ledgers=[a])
    before = retained.read_bytes()
    for i, sources in enumerate(([a, b], [b, a])):
        target = tmp_path / ("conflict-" + str(i) + ".json")
        with pytest.raises(ValueError, match="EVOLUTION_ATTEMPT_HISTORY_CONFLICT"):
            catalog_generated_context(memories, target, attempt_ledgers=sources)
        assert not target.exists()
        with pytest.raises(ValueError, match="EVOLUTION_ATTEMPT_HISTORY_CONFLICT"):
            catalog_generated_context(memories, retained, attempt_ledgers=sources)
        assert retained.read_bytes() == before


def test_cross_ledger_compatible_prefix_is_order_independent(tmp_path):
    from tools.atlas_research_evolution import catalog_generated_context
    memories = catalog_memory(tmp_path)
    prefix = attempt_source(tmp_path, "prefix", ("PENDING",))
    complete = attempt_source(tmp_path, "complete", ("PENDING", "FAILED"))
    path = tmp_path / "catalog.json"
    first = catalog_generated_context(memories, path, attempt_ledgers=[prefix, complete])
    before = path.read_bytes()
    assert set(first["attempts"][0]["transitions"]) == {"PENDING", "FAILED"}
    assert len(first["attempt_checkpoints"]) == 2
    assert catalog_generated_context(memories, path, attempt_ledgers=[complete, prefix, complete]) == first
    assert path.read_bytes() == before


def test_cross_ledger_identical_history_deduplicates(tmp_path):
    from tools.atlas_research_evolution import catalog_generated_context
    memories = catalog_memory(tmp_path)
    a = attempt_source(tmp_path, "first", ("PENDING", "FAILED"))
    b = attempt_source(tmp_path, "second", ("PENDING", "FAILED"))
    first = catalog_generated_context(memories, tmp_path / "catalog.json", attempt_ledgers=[a, b])
    assert len(first["attempts"]) == len(first["attempt_checkpoints"]) == 1
    assert catalog_generated_context(memories, tmp_path / "catalog.json", attempt_ledgers=[b, a]) == first


def test_legacy_research_and_discoverer_reject_holdout_before_projecting_rows(tmp_path):
    from tools.atlas_017_discoverer_review import review

    start = 1795392000000
    key = KEY.replace("2024-01-01", "2026-11-23")
    wh = warehouse(tmp_path / "warehouse")
    raw, checksum = fixture(start=start, key=key, count=480, unit=1000)
    with wh.writer():
        wh.import_archive(raw, checksum, key, observed_ms=start + DAY)
    source = tmp_path / "inputs"
    source.mkdir()
    export = source / "export.json"
    with pytest.raises(ValueError, match="GAP_REGISTRY_HOLDOUT"):
        wh.query("15m", start, start + 480 * 60000,
                 cutoff_ms=start + DAY, include_registry=True)
    # Model an externally supplied out-of-scope export without asking the
    # now-guarded native reader to open or project any Holdout shard.
    native = dict(bars=[None], registry={}, requested_window=[start, start + 480 * 60000],
                  cutoff_ms=start + DAY)
    export.write_text(json.dumps(native), encoding="utf-8")
    pin = sha256(export.read_bytes()).hexdigest()
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="EXPORT_WINDOW_LIMIT"):
        run(export, pin, None, None, output, rights_reference="generated", valid_until_ms=4102444800000)
    receipt = source / "receipt.json"
    receipt.write_bytes(b"{}")
    with pytest.raises(ValueError, match="EXPORT_WINDOW_LIMIT"):
        review(export, pin, receipt, sha256(receipt.read_bytes()).hexdigest(), output)
    assert not output.exists()


def test_export_requires_valid_limit_before_opening_file(tmp_path, monkeypatch):
    def unexpected_open(*args, **kwargs):
        pytest.fail("an absent or invalid window limit reached filesystem I/O")

    monkeypatch.setattr(Path, "open", unexpected_open)
    path = tmp_path / "unused.json"
    with pytest.raises(TypeError, match="max_end_ms"):
        query_export(path, expected_sha256="0" * 64)
    for value in (None, True, 0, float(HOLDOUT_START_MS)):
        with pytest.raises(ValueError, match="EXPORT_WINDOW_LIMIT_REQUIRED"):
            query_export(path, expected_sha256="0" * 64, max_end_ms=value)
