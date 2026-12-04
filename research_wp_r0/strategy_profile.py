"""Offline Definition/DNA profiles and shared opportunity accounting."""

from research_wp_r0.strategy_definition import digest
from research_wp_r0.strategy_dna_v2 import StrategyDNAV2

CATEGORIES = {'LONG_TERM', 'SWING', 'SCALPING', 'LONG_TERM_INVESTMENT'}
REGIMES = {'R1', 'R2', 'R3'}


def profile_pin(definition, dna, profile):
    if not isinstance(dna, StrategyDNAV2) or dna.spec['v1_digest'] != definition.digest:
        raise ValueError('PROFILE_DNA_DEFINITION_MISMATCH')
    if (set(profile) != {'schema', 'definition_sha256', 'dna_sha256', 'category',
                         'primary', 'preferred', 'market_regimes', 'coin_regimes', 'holding_ms', 'exit_recovery'}
            or profile['schema'] != 'aql.strategy-profile.v2'
            or profile['definition_sha256'] != definition.digest
            or profile['dna_sha256'] != dna.digest or profile['category'] not in CATEGORIES):
        raise ValueError('PROFILE_SCOPE')
    # Descriptive placement never alters the critical roles in the verified DNA.
    names = {ref['name'] for ref in dna.spec['indicators']}
    for values, allowed, required in ((profile['primary'], names, True),
                                      (profile['preferred'], names, False),
                                      (profile['market_regimes'], REGIMES, True),
                                      (profile['coin_regimes'], REGIMES, True)):
        if type(values) is not list or (required and not values) or not set(values) <= allowed or values != sorted(set(values)):
            raise ValueError('PROFILE_LABELS')
    if (set(profile['primary']) & set(profile['preferred'])
            or type(profile['holding_ms']) is not int or profile['holding_ms'] <= 0
            or profile['exit_recovery'] != 'FIRST_ELIGIBLE_OBSERVATION'):
        raise ValueError('PROFILE_HOLDING_OR_ROLES')
    return digest(profile)


def shadow_copy(parent, definition, *, version, changes):
    """Copy the immutable DNA with an explicit patch and preserved safeguards."""
    editable = {'indicators', 'scanner_profile', 'decision_profile', 'monitoring_profile'}
    if not changes or not changes.keys() <= editable or version == parent.spec['strategy_version']:
        raise ValueError('SHADOW_PATCH_SCOPE')
    draft = parent.spec
    draft.update(changes, strategy_version=version)
    child = parent.revise(draft, v1_definition=definition)
    return child, dict(parent_dna_sha256=parent.digest, child_dna_sha256=child.digest,
                       definition_sha256=definition.digest, changed_fields=sorted(changes),
                       status='FACTORY_AND_QUALIFICATION_REQUIRED')


def shared_opportunity(identity, candidates, evaluate_filter):
    """Record independent filter outcomes for one Base and up to four copies."""
    if (not identity or not 2 <= len(candidates) <= 5 or len(set(candidates)) != len(candidates)
            or not callable(evaluate_filter)):
        raise ValueError('SHARED_OPPORTUNITY_SCOPE')
    rows = []
    for candidate in candidates:
        delivery = evaluate_filter(identity, candidate)
        status, reason = delivery if delivery is not None else ('TECHNICAL_NON_RECEIPT', 'NO_DELIVERY')
        if status not in {'OFFERED', 'FILTERED', 'TECHNICAL_NON_RECEIPT'} or not reason:
            raise ValueError('SHARED_OPPORTUNITY_RESULT')
        rows.append(dict(strategy_sha256=candidate, outcome=status, reason=reason))
    result = dict(observation_id=identity, evidence_class='SYNTHETIC_TEST', decisions=rows,
                  orders=0, trading_authority='NONE')
    return dict(result, report_sha256=digest(result))
