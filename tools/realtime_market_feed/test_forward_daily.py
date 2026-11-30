"""Generated detached inputs only. No provider traffic or original storage."""
from hashlib import sha256

import pytest

from aql.research_timeframes import project_finalized_1m
from tests.test_warehouse import fixture
from tools.realtime_market_feed import forward_research as fr
from tools.realtime_market_feed.close_dispatch import reconcile_close
from tools.realtime_market_feed.forward_daily import reconcile_forward_daily

START = 1796083200000
DAY = 86400000
HOLDOUT = 1795392000000
KEY = "data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2026-12-01.zip"


def _write(path, document):
    raw = fr._canonical(document)
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def detached_inputs(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    return inputs, output


@pytest.mark.parametrize("changed, result", [(None, "MATCH_IDEMPOTENT"), (14, "CONFLICT")])
def test_reconcile_forward_day_without_touching_history(detached_inputs, changed, result):
    _check_reconciliation(detached_inputs, changed, result)


def test_midday_partition_refuses_full_day_reconciliation(detached_inputs):
    _check_reconciliation(detached_inputs, None, None, start=START + 570 * 60000)


def _check_reconciliation(detached_inputs, changed, result, *, start=START):
    tmp_path, output = detached_inputs
    partition = {"dataset_id": "ATLAS-FORWARD-DAILY-FIXTURE", "earliest_open_ms": start}
    rows = [dict(symbol="BTCUSDT", interval="1m", open_ms=start + i * 60000,
                 final=True, o="1", h="2", l="1", c="1", v="3",
                 source_sha256=f"{i:064x}", available_at_ms=start + (i + 1) * 60000)
            for i in range(15)]
    row = project_finalized_1m(rows, "15m", source_class="FORWARD_UNQUALIFIED")
    dispatch = tmp_path / "dispatch.json"
    body = dict(schema="aql.forward.close-dispatch.v1",
                context_basis="15_COMMIT_WITNESSED_FORWARD_WAREHOUSE_BARS",
                warehouse_context_query_sha256=None, warehouse_context_registry_sha256=None,
                secretary_status="WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW",
                orders=0, trading_authority="NONE", latest_projected_bar=row,
                slot={"symbol": "BTCUSDT", "close_exclusive_ms": start + 900000},
                holdout_start_ms=HOLDOUT, forward_partition_sha256=fr._sha(partition))
    dispatch_pin = _write(dispatch, body)
    archive = tmp_path / "day.zip"
    checksum = tmp_path / "day.zip.CHECKSUM"
    raw, check = fixture(start=START, key=KEY, changed=changed, unit=1000)
    archive.write_bytes(raw)
    checksum.write_bytes(check)
    grant = tmp_path / "authority.json"
    authority = dict(schema="aql.forward.detached-daily-authority.v1", dispatch_sha256=dispatch_pin,
                     partition=partition, holdout_start_ms=HOLDOUT, archive_sha256=sha256(raw).hexdigest(),
                     checksum_sha256=sha256(check).hexdigest(), observed_ms=START + DAY,
                     rights_reference="GENERATED", custody_reference="GENERATED", trading_authority="NONE")

    def run(overrides=None):
        pin = _write(grant, {**authority, **(overrides or {})})
        return reconcile_forward_daily(dispatch, dispatch_pin, grant, pin, archive, checksum, output_root=output)

    if start != START:
        with pytest.raises(ValueError, match="FORWARD_DAILY_PERIOD_SCOPE"):
            run()
        assert not list(output.iterdir())
        return

    pin = _write(grant, authority)
    with pytest.raises(ValueError, match="FORWARD_DAILY_OUTPUT_SCOPE"):
        reconcile_forward_daily(dispatch, dispatch_pin, grant, pin, archive, checksum,
                                output_root=tmp_path)
    checksum.unlink()
    with pytest.raises(ValueError, match="FORWARD_DAILY_PUBLICATION_PENDING"):
        run()
    checksum.write_bytes(check)

    with pytest.raises(ValueError, match="FORWARD_DAILY_HOLDOUT"):
        reconcile_close(dispatch, dispatch_pin, archive, authority["archive_sha256"],
                        tmp_path / "daily-reconciliation.json", holdout_start_ms=HOLDOUT)
    with pytest.raises(ValueError, match="FORWARD_DAILY_PARTITION_SCOPE"):
        run({"partition": {**partition, "earliest_open_ms": START - DAY}})
    with pytest.raises(ValueError, match="FORWARD_DAILY_PERIOD_SCOPE"):
        run({"observed_ms": START + DAY - 1})
    with pytest.raises(ValueError, match="FORWARD_DAILY_INPUT_PIN"):
        run({"checksum_sha256": "0" * 64})
    with pytest.raises(ValueError, match="FORWARD_FILE_PIN"):
        reconcile_forward_daily(dispatch, dispatch_pin, grant, "0" * 64, archive, checksum, output_root=output)
    bad_sidecar = check.replace(sha256(raw).hexdigest().encode(), b"0" * 64)
    checksum.write_bytes(bad_sidecar)
    with pytest.raises(ValueError, match="PUBLISHER_CHECKSUM_MISMATCH"):
        run({"checksum_sha256": sha256(bad_sidecar).hexdigest()})
    checksum.write_bytes(check)
    assert not (tmp_path / "forward-daily-reconciliation.json").exists()
    original = dispatch.read_bytes()
    first = run()
    assert first["match"]["status"] == result
    assert first["orders"] == 0 and first["trading_authority"] == "NONE"
    assert first == run()
    assert (output / "forward-daily-reconciliation.json").is_file()
    assert not (tmp_path / "forward-daily-reconciliation.json").exists()
    assert dispatch.read_bytes() == original
    assert archive.read_bytes() == raw and checksum.read_bytes() == check
