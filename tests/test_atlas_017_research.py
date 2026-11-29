"""Native warehouse-to-Secretary slice on generated, detached data."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from aql.warehouse.engine import DAY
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
    with pytest.raises(ValueError, match="EXPORT_BYTE_PIN"):
        query_export(export, expected_sha256="0" * 64)
    native["bars"][0]["available_at_ms"] = native["cutoff_ms"] + 1
    export.write_text(json.dumps(native), encoding="utf-8")
    with pytest.raises(ValueError, match="EXPORT_PROJECTION_BINDING"):
        query_export(export, expected_sha256=sha256(export.read_bytes()).hexdigest())
