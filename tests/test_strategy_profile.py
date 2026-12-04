from copy import deepcopy

import pytest

from research_wp_r0.strategy_definition import StrategyDefinition
from research_wp_r0.strategy_profile import SCHEMA, profile_sha256
from tools.atlas_017_owner_one_shot import STRATEGY


@pytest.fixture
def candidate():
    definition = StrategyDefinition(STRATEGY)
    return definition, dict(schema=SCHEMA, strategy_sha256=definition.digest, category="SWING",
                            primary_indicators=["trend"], preferred_indicators=["slow"],
                            preferred_regimes=["TREND_UP"])


def test_profile_pin_is_separate_and_preserves_definition(candidate):
    definition, profile = candidate
    before = definition.to_dict()
    pin = profile_sha256(definition, profile)
    assert profile_sha256(definition, dict(reversed(list(profile.items())))) == pin
    assert profile_sha256(definition, dict(profile, category="SCALPING")) != pin
    assert definition.to_dict() == before

    draft = deepcopy(definition.spec)
    draft["strategy_version"] = "shadow-v1"
    with pytest.raises(ValueError, match="definition pin mismatch"):
        profile_sha256(StrategyDefinition(draft), profile)


@pytest.mark.parametrize("changes", [
    {"category": "OTHER"},
    {"primary_indicators": ["unknown"]},
    {"primary_indicators": ["slow", "trend"]},
    {"preferred_indicators": ["slow", "slow"]},
    {"preferred_regimes": []},
    {"preferred_regimes": ["UNREVIEWED"]},
    {"promotion": True},
])
def test_profile_rejects_unknown_or_ambiguous_fields(candidate, changes):
    definition, profile = candidate
    with pytest.raises(ValueError):
        profile_sha256(definition, dict(profile, **changes))
