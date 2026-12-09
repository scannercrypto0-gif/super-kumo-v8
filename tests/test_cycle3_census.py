import pytest

from aql.research.cycle3_census import STEP, produce, reconcile
from aql.warehouse.storage import canonical, seal


def pin(body):
    return seal(canonical(body))


def market():
    source = dict(schema='aql.cycle3.market-evidence.v1', symbol='BTCUSDT', interval='15m',
                  source_identity='fixture', source_version='1', evidence_class='SYNTHETIC_TEST',
                  candles=[dict(open_ms=t, event_time=t+STEP-1, available_at=t+STEP,
                                observation_sha256=pin(t), source_confirmed_close=True,
                                completeness='COMPLETE') for t in (0, STEP, 2*STEP)])
    definition = dict(schema='aql.cycle3.opportunity-definition.v1', warmup_start_ms=0,
                      start_ms=STEP, end_ms=3*STEP, decision_delay_ms=0, directions=['LONG'])
    return source, definition


def test_replay_and_unavailable_evidence():
    source, definition = market()
    source['candles'][1]['available_at'] += 1
    source['candles'][2]['source_confirmed_close'] = False
    census = produce(source, pin(source), definition, pin(definition))
    assert census == produce(source, pin(source), definition, pin(definition))
    assert census['count'] == 0
    assert [row['reason'] for row in census['exclusions']] == [
        'WARMUP_EXCLUDED', 'UNAVAILABLE_AT_DECISION_CUTOFF', 'UNAVAILABLE_INCOMPLETE_OR_GAP_AFFECTED',
    ]


def test_producer_rejects_strategy_state_and_substituted_pin():
    source, definition = market()
    with pytest.raises(ValueError, match='PIN_MISMATCH'):
        produce(source, pin({}), definition, pin(definition))
    definition['strategy_parameters'] = {}
    with pytest.raises(ValueError, match='DEFINITION_SHAPE'):
        produce(source, pin(source), definition, pin(definition))


def test_independent_replay_and_unresolved_evidence():
    source, definition = market()
    args = dict(source=source, source_pin=pin(source), definition=definition, definition_pin=pin(definition))
    census = produce(**args)
    result = reconcile(census, pin(census), decisions=[], **args)
    assert result['status'] == 'PARTIAL'
    assert len(result['dispositions']) == 2
    assert all(row['reason'] and row['evidence_sha256'] == pin([])
               for row in result['dispositions'])
    census['count'] = 0
    with pytest.raises(ValueError, match='CENSUS_DRIFT'):
        reconcile(census, pin(census), decisions=[], **args)


@pytest.mark.parametrize('duplicate', [False, True])
def test_extra_and_duplicate_fail(duplicate):
    source, definition = market()
    args = dict(source=source, source_pin=pin(source), definition=definition, definition_pin=pin(definition))
    census = produce(**args)
    identity = census['opportunities'][0]['opportunity_id'] if duplicate else pin('extra')
    row = dict(opportunity_id=identity, disposition='ACCEPTED', reason='fixture',
               evidence_sha256=pin('evidence'))
    with pytest.raises(ValueError, match='DUPLICATE' if duplicate else 'EXTRA'):
        reconcile(census, pin(census), decisions=[row, row], **args)
