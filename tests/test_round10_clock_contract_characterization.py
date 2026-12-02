"""Optional #366 contract tests. Main has no Clock v2 authority."""
import importlib.util

import pytest


MODULE = "tools.realtime_market_feed.clock_receipt"


@pytest.fixture
def clock_module():
    if importlib.util.find_spec(MODULE) is None:
        pytest.skip("Clock v2 is unavailable on this baseline. Run against the exact #366 target.")
    from tools.realtime_market_feed import clock_receipt
    return clock_receipt


@pytest.mark.parametrize(("changes", "reason"), [
    ({}, None),
    ({"nonce": "invalid"}, "CONTINUOUS_CLOCK_RECEIPT_UNBOUND"),
    ({"close_ms": 99_999}, "CONTINUOUS_CLOCK_RECEIPT_UNBOUND"),
    ({"source_sha256": "wrong"}, "CONTINUOUS_CLOCK_RECEIPT_UNBOUND"),
    ({"measured_ms": 100_001}, "CONTINUOUS_CLOCK_MEASUREMENT_INVALID"),
])
def test_clock_receipt_structural_binding(clock_module, changes, reason):
    receipt = {
        "schema": "aql.continuous-clock-receipt.v1", "method": clock_module.METHOD,
        "grant_sha256": "a" * 64, "source_sha256": "b" * 64, "close_ms": 100_000,
        "nonce": "c" * 64, "orders": 0, "trading_authority": "NONE",
        "measured_ms": 100_000, "offset_us": 0, "uncertainty_us": 1,
    }
    receipt.update(changes)
    bindings = dict(grant_pin="a" * 64, source_pin="b" * 64,
                    close_ms=100_000, issued_ms=99_000, now_ms=100_000)
    if reason is None:
        assert clock_module.verify(receipt, **bindings) is None
    else:
        with pytest.raises(ValueError, match=reason):
            clock_module.verify(receipt, **bindings)
