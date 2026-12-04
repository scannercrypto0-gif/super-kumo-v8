import json

import pytest

from aql.observation.position_journal import DurablePositionJournal
from aql.observation.positions import PositionEvent
from aql.observation.strategy_regime_results import report


def test_report_from_durable_position_journal(tmp_path):
    path = tmp_path / 'positions.jsonl'
    journal = DurablePositionJournal(path)
    context = json.dumps(dict(strategy_sha256='fixture', coin_regime='R1'))
    journal.append(PositionEvent('p', 'open', 'opened', 1, 1, 'SYNTHETIC_TEST', '100', context))
    journal.append(PositionEvent('p', 'exit', 'closed', 2, 2, 'SYNTHETIC_TEST', '102', '{}'))
    args = dict(strategy_sha256='fixture', months=['1970-01'], evidence_class='SYNTHETIC_TEST',
                fee_bps=10, minimum=2)
    value = report(DurablePositionJournal(path), **args)
    assert value == report(DurablePositionJournal(path), **args)
    row = value['rows'][0]
    assert row['wins'] == 1 and float(row['net_expectancy']) < .02
    assert row['win_rate_ci'][0] < 1 and row['sample_status'] == 'INSUFFICIENT_SAMPLE'
    assert value['rows'][1]['sample_status'] == 'NO_EVIDENCE'
    assert row['portfolio_regime_return'] is None
    with pytest.raises(ValueError, match='MIXED_EVIDENCE'):
        report(journal, **dict(args, evidence_class='LIVE_PAPER'))
