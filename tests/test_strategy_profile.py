import pytest

from research_wp_r0.strategy_dna_v2_example import example
from research_wp_r0.strategy_profile import profile_pin, shadow_copy, shared_opportunity


def test_bound_profile_and_independent_shadow_copy():
    definition, parent, _ = example()
    initial = parent.payload
    profile = dict(schema='aql.strategy-profile.v2', definition_sha256=definition.digest,
                   dna_sha256=parent.digest, category='SWING', primary=[parent.spec['indicators'][0]['name']],
                   preferred=[], market_regimes=['R1'], coin_regimes=['R2'], holding_ms=60000, exit_recovery='FIRST_ELIGIBLE_OBSERVATION')
    assert len(profile_pin(definition, parent, profile)) == 64
    changed = parent.spec['decision_profile']
    changed['entry']['threshold'] = .9
    child, lineage = shadow_copy(parent, definition, version='shadow_1', changes={'decision_profile': changed})
    assert parent.payload == initial and lineage['child_dna_sha256'] == child.digest != parent.digest
    with pytest.raises(ValueError, match='PROFILE_SCOPE'):
        profile_pin(definition, child, profile)
    with pytest.raises(ValueError, match='SHADOW_PATCH_SCOPE'):
        shadow_copy(parent, definition, version='shadow_2', changes={'execution': 'PAPER'})
    inputs = {parent.digest: ('OFFERED', 'ELIGIBLE'), child.digest: ('FILTERED', 'RULE')}
    seen = []
    def evaluate(identity, candidate):
        seen.append((identity, candidate))
        return inputs.get(candidate)
    result = shared_opportunity('fixture', [parent.digest, child.digest, 'third'], evaluate)
    assert seen == [('fixture', candidate) for candidate in [parent.digest, child.digest, 'third']]
    with pytest.raises(ValueError, match='PROFILE_LABELS'):
        profile_pin(definition, parent, dict(profile, coin_regimes=['HIGH_VOLATILITY']))
    assert [row['outcome'] for row in result['decisions']] == ['OFFERED', 'FILTERED', 'TECHNICAL_NON_RECEIPT']
