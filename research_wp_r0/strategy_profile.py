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


def shadow_lineage(parent_definition, parent_dna, parent_profile, child_definition, child_dna,
                   child_profile, *, hypothesis, evidence_sha256, factory_evaluation_sha256):
    """Compare validated immutable versions and seal the exact top-level change manifest."""
    import re
    if (not isinstance(hypothesis, str) or not hypothesis.strip() or len(hypothesis) > 512
            or any(not isinstance(pin, str) or re.fullmatch(r'[0-9a-f]{64}', pin) is None
                   for pin in (evidence_sha256, factory_evaluation_sha256))
            or parent_definition.spec['strategy_id'] != child_definition.spec['strategy_id']
            or parent_definition.spec['risk'] != child_definition.spec['risk']
            or parent_definition.spec['timing'] != child_definition.spec['timing']
            or parent_dna.spec['strategy_id'] != child_dna.spec['strategy_id']
            or parent_dna.spec['strategy_version'] == child_dna.spec['strategy_version']
            or (parent_definition.digest != child_definition.digest and
                parent_definition.spec['strategy_version'] == child_definition.spec['strategy_version'])):
        raise ValueError('SHADOW_LINEAGE_SCOPE')
    parent_pin = profile_pin(parent_definition, parent_dna, parent_profile)
    child_pin = profile_pin(child_definition, child_dna, child_profile)
    changes = {}
    for field, before, after in (('definition', parent_definition.spec, child_definition.spec),
                                 ('dna', parent_dna.spec, child_dna.spec),
                                 ('profile', parent_profile, child_profile)):
        changes[field] = {key: {'before': before.get(key), 'after': after.get(key)}
                          for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)}
    body = dict(parent_definition_sha256=parent_definition.digest, parent_dna_sha256=parent_dna.digest,
                parent_profile_sha256=parent_pin, child_definition_sha256=child_definition.digest,
                child_dna_sha256=child_dna.digest, child_profile_sha256=child_pin,
                changes=changes, lab_hypothesis=hypothesis, supporting_evidence_sha256=evidence_sha256,
                factory_evaluation_sha256=factory_evaluation_sha256,
                status='FACTORY_AND_QUALIFICATION_REQUIRED', orders=0, trading_authority='NONE')
    return dict(body, lineage_sha256=digest(body))


def retain_opportunity(directory, observation, observation_pin, candidates, evaluate_filter):
    """Persist each strategy/profile opportunity outcome using existing immutable evidence I/O."""
    from aql.observation.contracts import canonical
    from tools.realtime_market_feed.close_io import write_immutable

    if (digest(observation) != observation_pin or type(observation.get('decision_ms')) is not int
            or observation['decision_ms'] < 0 or not observation.get('identity')):
        raise ValueError('OPPORTUNITY_EVIDENCE_SCOPE')
    if any(set(candidate) != {'strategy_sha256', 'profile_sha256'} for candidate in candidates):
        raise ValueError('OPPORTUNITY_CANDIDATE_SCOPE')
    keys = [digest(candidate) for candidate in candidates]
    if not 2 <= len(keys) <= 5 or len(keys) != len(set(keys)):
        raise ValueError('SHARED_OPPORTUNITY_SCOPE')
    retained_rows = []
    for key, candidate in zip(keys, candidates):
        filename = digest([observation['identity'], candidate]) + '.json'
        destination = directory / filename
        base = dict(candidate, evidence_class='SYNTHETIC_TEST', opportunity_id=observation['identity'],
                    decision_ms=observation['decision_ms'], observation_sha256=observation_pin,
                    orders=0, trading_authority='NONE')
        if destination.exists():
            import json

            prior = json.loads(destination.read_bytes())
            outcome = prior.pop('outcome')
            reason = prior.pop('reason')
            if prior != base:
                raise ValueError('FORWARD_OUTPUT_CONFLICT')
        else:
            delivery = evaluate_filter(observation['identity'], key)
            outcome, reason = delivery if delivery is not None else ('TECHNICAL_NON_RECEIPT', 'NO_DELIVERY')
            if outcome not in {'OFFERED', 'FILTERED', 'TECHNICAL_NON_RECEIPT'} or not reason:
                raise ValueError('SHARED_OPPORTUNITY_RESULT')
            write_immutable(destination, canonical(dict(base, outcome=outcome, reason=reason)).encode())
        retained_rows.append(dict(strategy_sha256=key, outcome=outcome, reason=reason))
    result = dict(observation_id=observation['identity'], evidence_class='SYNTHETIC_TEST',
                  decisions=retained_rows, orders=0, trading_authority='NONE')
    return dict(result, report_sha256=digest(result))


def retain_scanner_opportunity(directory, observation, observation_pin, candidates, scanner_route):
    """Bind actual synthetic G1–G2 receipts to the admitted observation before retention."""
    from tools.scanner_strategy_f.g1_g2_explicit_opportunity import verify_opportunity

    by_key = {digest(item): item for item in candidates}

    def route(identity, key):
        receipt = scanner_route(identity, by_key[key])
        if receipt is None:
            return None
        verified = verify_opportunity(receipt)
        if (verified['strategy_definition_sha256'] != by_key[key]['strategy_sha256']
                or verified['decision_ms'] != observation['decision_ms']
                or verified['g1_receipt_sha256'] != observation['g1_receipt_sha256']
                or verified['source_bar_close_ms'] != observation['closed_ms']
                or verified['symbol'] != observation['symbol']):
            raise ValueError('OPPORTUNITY_SCANNER_BINDING')
        state = verified['decision_state']
        return ('OFFERED' if state in {'ENTRY_SIGNAL', 'EXIT_SIGNAL'} else 'FILTERED',
                verified['sha256'])

    return retain_opportunity(directory, observation, observation_pin, candidates, route)
