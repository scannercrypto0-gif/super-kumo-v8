import tempfile
import unittest
from pathlib import Path
from aql.research_bar_store import ResearchBarStore
from aql.research_forward_core_read import forward_core_window


class ForwardCoreReadTest(unittest.TestCase):
    def test_one_real_durable_15m_is_not_12_bar_strategy(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bars.sqlite"
            with ResearchBarStore(path) as store:
                for i in range(15):
                    store.insert_1m({
                        "symbol": "BTCUSDT", "interval": "1m", "open_ms": i * 60000,
                        "final": True, "o": "10", "h": "12", "l": "9",
                        "c": "11", "v": "2",
                        "source_sha256": ("%064x" % (i + 1)),
                        "available_at_ms": 900001,
                    })
                store.project("BTCUSDT", "15m", 0)
            result = forward_core_window(path, start_ms=0)
            self.assertEqual(result["status"], "WAIT_MORE_FINALIZED_15M")
            self.assertEqual(result["available_bars"], 1)
            self.assertEqual(result["required_bars"], 12)
            self.assertEqual(result["bars"][0]["c"], "11")
            self.assertEqual(result["strategy_evaluation"], "NOT_EXECUTED")
            self.assertEqual(result["orders"], 0)

    def test_invalid_grid_rejected(self):
        with self.assertRaisesRegex(ValueError, "FORWARD_CORE_WINDOW_SCOPE"):
            forward_core_window("unused", start_ms=60000)


if __name__ == "__main__":
    unittest.main()


def test_core_rejects_future_or_unpinned_consumer_input(tmp_path):
    from hashlib import sha256

    import pytest

    from aql.research_timeframes import project_finalized_1m
    from tools.atlas_core_intake import read_core_input
    from tools.realtime_market_feed.forward_research import _canonical, _sha

    start = 1796083200000
    close = start + 900000
    partition = {"dataset_id": "ATLAS-FORWARD-CORE-TEST", "earliest_open_ms": start}

    def write(path, body):
        raw = _canonical(body)
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    minutes = [
        dict(symbol="BTCUSDT", interval="1m", open_ms=start + i * 60000, final=True,
             o="1", h="2", l="1", c="1", v="3", source_sha256=f"{i:064x}",
             available_at_ms=close + 1)
        for i in range(15)
    ]
    bar = project_finalized_1m(minutes, "15m", source_class="FORWARD_UNQUALIFIED")
    dispatch = tmp_path / "dispatch.json"
    pin = write(dispatch, dict(
        schema="aql.forward.close-dispatch.v1", slot={"symbol": "BTCUSDT", "close_exclusive_ms": close},
        secretary_status="WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW",
        orders=0, trading_authority="NONE", forward_partition_sha256=_sha(partition),
        holdout_start_ms=1795392000000, latest_projected_bar=bar,
    ))
    request = tmp_path / "request.json"
    fields = dict(
        schema="aql.core.detached-read-request.v1", consumer="SCANNER", lane="REALTIME",
        source=str(dispatch), source_sha256=pin, parent=str(dispatch), parent_sha256=pin,
        start_ms=start, end_ms=close, as_of_ms=close, valid_until_ms=close + 1000,
        max_age_ms=100, holdout_start_ms=1795392000000, forward_partition=partition,
        trading_authority="NONE",
    )
    with pytest.raises(ValueError, match="CORE_INPUT_FORWARD_PROJECTION"):
        read_core_input(request, write(request, fields), now_ms=close)
    fields["as_of_ms"] = close + 1
    with pytest.raises(ValueError, match="CORE_INPUT_FORWARD_PIN"):
        read_core_input(request, write(request, {**fields, "source_sha256": "0" * 64}), now_ms=close + 1)
    request_pin = write(request, fields)
    receipt = read_core_input(request, request_pin, now_ms=close + 1)
    assert receipt["status"] == "READY"
    assert receipt["evidence_grade"] == "FORWARD_UNQUALIFIED"
    assert receipt["payload"] == bar
    assert read_core_input(request, request_pin, now_ms=close + 102)["payload"] is None


    from tools.realtime_market_feed.atlas_integration import reconcile_daily_bar

    daily_bar = project_finalized_1m(
        [{**minute, "available_at_ms": close + 2} for minute in minutes],
        "15m", source_class="RETROSPECTIVE_NON_PIT")
    daily = tmp_path / "daily.json"
    daily_pin = write(daily, dict(
        schema="aql.forward.detached-daily-match.v1", forward_dispatch_sha256=pin,
        forward_partition_sha256=_sha(partition), orders=0, trading_authority="NONE",
        match=reconcile_daily_bar(bar, daily_bar),
    ))
    fields.update(consumer="LAB", lane="DAILY", source=str(daily),
                  source_sha256=daily_pin, as_of_ms=close + 2)
    receipt = read_core_input(request, write(request, fields), now_ms=close + 2)
    assert receipt["evidence_grade"] == "RETROSPECTIVE_NON_PIT"
    assert receipt["payload"]["match"]["status"] == "MATCH_IDEMPOTENT"


def test_core_factory_request_uses_pinned_native_custody(tmp_path):
    from hashlib import sha256

    import pytest

    from tests.test_atlas_017_core_source_export import authorized
    from tools.atlas_017_core_source_export import export_and_prepare
    from tools.atlas_core_intake import read_core_input
    from tools.realtime_market_feed.forward_research import _canonical

    args = authorized(tmp_path)
    args.holdout_start_ms = 1795392000000
    export = export_and_prepare(args, fixture_source=True)
    custody = args.escrow_root / "custody.json"
    now = args.valid_until_ms - 1
    request = {
        "schema": "aql.core.detached-read-request.v1", "consumer": "FACTORY",
        "lane": "WAREHOUSE", "source": str(args.escrow_root / "native-query.json"),
        "source_sha256": export["export_sha256"], "parent": str(custody),
        "parent_sha256": sha256(custody.read_bytes()).hexdigest(),
        "start_ms": args.allowed_start_ms, "end_ms": args.allowed_end_ms,
        "as_of_ms": now, "valid_until_ms": args.valid_until_ms,
        "max_age_ms": now - args.allowed_start_ms, "holdout_start_ms": args.holdout_start_ms,
        "forward_partition": None, "trading_authority": "NONE",
    }
    path = tmp_path / "factory-request.json"
    raw = _canonical(request)
    path.write_bytes(raw)
    receipt = read_core_input(path, sha256(raw).hexdigest(), now_ms=now)
    assert receipt["status"] == "READY"
    assert receipt["evidence_grade"] == "RETROSPECTIVE_NON_PIT"
    assert receipt["payload"]["required_bar_count"] == 32

    raw = _canonical({**request, "holdout_start_ms": args.allowed_start_ms})
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="CORE_INPUT_HOLDOUT_SCOPE"):
        read_core_input(path, sha256(raw).hexdigest(), now_ms=now)

    from json import loads

    parent = loads(custody.read_bytes())
    raw_parent = _canonical({**parent, "holdout_start_ms": float(args.holdout_start_ms)})
    custody.write_bytes(raw_parent)
    raw = _canonical({**request, "parent_sha256": sha256(raw_parent).hexdigest()})
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="CORE_INPUT_WAREHOUSE_CUSTODY"):
        read_core_input(path, sha256(raw).hexdigest(), now_ms=now)
