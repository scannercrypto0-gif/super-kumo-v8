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


def test_executable_shadow_lineage_and_durable_opportunity(tmp_path):
    import json

    from research_wp_r0.strategy_definition import StrategyDefinition, digest
    from research_wp_r0.strategy_dna_v2 import StrategyDNAV2
    from research_wp_r0.strategy_profile import retain_opportunity, shadow_lineage

    definition, dna, _ = example()
    spec = definition.spec
    spec['strategy_version'] = 'shadow_r2'
    spec['entry'] = spec['exit']
    child_definition = StrategyDefinition(spec)
    dna_spec = dict(dna.spec, strategy_version='shadow_r2', v1_digest=child_definition.digest)
    child = StrategyDNAV2(dna_spec, v1_definition=child_definition)

    def profile(v1, v2):
        return dict(schema='aql.strategy-profile.v2', definition_sha256=v1.digest, dna_sha256=v2.digest,
                    category='SWING', primary=[v2.spec['indicators'][0]['name']], preferred=[],
                    market_regimes=['R1'], coin_regimes=['R2'], holding_ms=60000,
                    exit_recovery='FIRST_ELIGIBLE_OBSERVATION')

    base_profile, child_profile = profile(definition, dna), profile(child_definition, child)
    lineage = shadow_lineage(definition, dna, base_profile, child_definition, child, child_profile,
                             hypothesis='Synthetic exit comparison', evidence_sha256='a'*64,
                             factory_evaluation_sha256='b'*64)
    assert lineage['parent_definition_sha256'] == definition.digest
    assert lineage['child_profile_sha256'] == profile_pin(child_definition, child, child_profile)
    assert lineage['changes']['definition']['entry']['after'] == spec['exit']
    scopes = [dict(strategy_sha256=v.digest, profile_sha256=profile_pin(v, d, p))
              for v,d,p in ((definition, dna, base_profile), (child_definition, child, child_profile))]
    observation = dict(identity='fixture-close', decision_ms=120000)
    retain_opportunity(tmp_path, observation, digest(observation), scopes, lambda *_: ('FILTERED', 'RULE'))
    assert {json.loads(p.read_bytes())['observation_sha256'] for p in tmp_path.glob('*.json')} == {digest(observation)}
    retained = retain_opportunity(tmp_path, observation, digest(observation), scopes,
                                 lambda *_: pytest.fail('retained receipt re-evaluated'))
    assert [row['outcome'] for row in retained['decisions']] == ['FILTERED', 'FILTERED']
    changed = dict(observation, decision_ms=120001)
    with pytest.raises(ValueError, match='OUTPUT_CONFLICT'):
        retain_opportunity(tmp_path, changed, digest(changed), scopes, lambda *_: pytest.fail('conflict re-evaluated'))


def test_retains_native_scanner_receipt_on_admitted_observation(tmp_path):
    from research_wp_r0.strategy_definition import digest
    from research_wp_r0.strategy_profile import retain_scanner_opportunity
    from tools.scanner_strategy_f.test_g1_g2_explicit_opportunity import OpportunityBridgeTests

    bridge = OpportunityBridgeTests()
    bridge.setUp()
    try:
        bridge.commit()
        receipt = bridge.emit()
        observation = dict(identity='native', symbol=receipt['symbol'],
                           closed_ms=receipt['source_bar_close_ms'], decision_ms=receipt['decision_ms'],
                           g1_receipt_sha256=receipt['g1_receipt_sha256'])
        candidates = [dict(strategy_sha256=receipt['strategy_definition_sha256'], profile_sha256='b'*64),
                      dict(strategy_sha256='c'*64, profile_sha256='d'*64)]

        def scanner(_identity, candidate):
            return receipt if candidate == candidates[0] else None

        first = retain_scanner_opportunity(tmp_path, observation, digest(observation), candidates, scanner)
        assert [row['outcome'] for row in first['decisions']] == ['OFFERED', 'TECHNICAL_NON_RECEIPT']
        assert retain_scanner_opportunity(tmp_path, observation, digest(observation), candidates,
                                          lambda *_: pytest.fail('re-evaluated')) == first
    finally:
        bridge.doCleanups()
