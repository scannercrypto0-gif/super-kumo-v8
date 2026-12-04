"""Separate, descriptive profiles for immutable strategy definitions."""

import hashlib

from research_wp_r0.strategy_definition import StrategyDefinition, canonical

SCHEMA = "aql.strategy-profile.v1"
CATEGORIES = frozenset({"LONG_TERM", "SWING", "SCALPING", "LONG_TERM_INVESTMENT"})
REGIMES = frozenset({"TREND_UP", "TREND_DOWN", "RANGING", "HIGH_VOLATILITY", "LOW_VOLATILITY"})
FIELDS = frozenset({"schema", "strategy_sha256", "category", "primary_indicators",
                    "preferred_indicators", "preferred_regimes"})


def _labels(values, allowed, *, minimum=0):
    if (type(values) is not list or not minimum <= len(values) <= len(allowed)
            or any(type(value) is not str or value not in allowed for value in values)
            or values != sorted(set(values))):
        raise ValueError("Profile lists must contain sorted, unique admissible labels")


def profile_sha256(definition: StrategyDefinition, profile: dict) -> str:
    """Validate the profile against its definition and return its separate pin."""
    if type(profile) is not dict or profile.keys() != FIELDS or profile["schema"] != SCHEMA:
        raise ValueError("Unsupported strategy profile schema")
    if profile["strategy_sha256"] != definition.digest:
        raise ValueError("Strategy profile definition pin mismatch")
    category = profile["category"]
    if type(category) is not str or category not in CATEGORIES:
        raise ValueError("Unsupported strategy profile category")

    references = {indicator["name"] for indicator in definition.spec["indicators"]}
    primary, preferred = profile["primary_indicators"], profile["preferred_indicators"]
    _labels(primary, references, minimum=1)
    _labels(preferred, references)
    if set(primary).intersection(preferred):
        raise ValueError("Strategy profile indicator roles must be disjoint")
    _labels(profile["preferred_regimes"], REGIMES, minimum=1)
    return hashlib.sha256(canonical(profile)).hexdigest()
