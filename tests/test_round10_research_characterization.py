"""Synthetic characterization of Observation's time and provenance contract."""
import pytest

from aql.observation.contracts import CONTEXT_KEYS, ContextValue, ContractError, DecisionSnapshot


def snapshot(value, *, reverse=False):
    keys = sorted(CONTEXT_KEYS, reverse=reverse)
    context = {key: ContextValue(None, None, None, None, "unobserved") for key in keys}
    context["liquidity"] = value
    return DecisionSnapshot("synthetic-1", "offline-fixture", 98, 99, 100, "observed", context, 10)


@pytest.mark.parametrize("available_ms", [90, 100])
def test_pit_availability_boundaries_and_canonical_replay(available_ms):
    value = ContextValue("1", "fixture", 89, available_ms)
    first = snapshot(value)
    replay = snapshot(value, reverse=True)
    assert first.serialized() == replay.serialized()
    assert first.snapshot_id == replay.snapshot_id


@pytest.mark.parametrize(("context", "reason"), [
    (ContextValue("1", "fixture", 89, 89), "stale context"),
    (ContextValue("1", "fixture", 89, 101), "future or invalid context"),
    (ContextValue("1", None, 89, 100), "requires provenance"),
    (ContextValue(None, "fixture", None, None, "unobserved"), "fabricated provenance"),
])
def test_pit_refuses_future_stale_or_unproven_context(context, reason):
    with pytest.raises(ContractError, match=reason):
        snapshot(context)
