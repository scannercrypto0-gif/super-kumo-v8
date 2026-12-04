import json

import pytest

from aql.observation.paper_lifecycle import Observation, apply_synthetic, synthetic_lab_readback
from aql.observation.position_journal import DurablePositionJournal
from tools.atlas_holdout import HOLDOUT_START_MS


def test_outage_restart_pending_and_exit_outside_scanner_universe(tmp_path):
    path = tmp_path / 'positions.jsonl'

    def step(obs):
        return apply_synthetic(DurablePositionJournal(path), obs, strategy_sha256='fixture',
                               symbol='BTCUSDT', holding_ms=10, max_age_ms=2, decide=lambda _: True)

    assert step(Observation('stale', 'BTCUSDT', 1, 4, '10', True, True)) == 'ENTRY_BLOCKED_FEED_OR_CLOCK'
    assert step(Observation('entry', 'BTCUSDT', 5, 5, '10', True, True)) == 'OPEN_MONITORED'
    assert step(Observation('outage', 'BTCUSDT', 9, 9, None, False, True)) == 'OPEN_DATA_INTERRUPTED'
    assert step(Observation('bad-price', 'BTCUSDT', 10, 10, 'NaN', False, True)) == 'OPEN_DATA_INTERRUPTED'
    last = list(DurablePositionJournal(path).ledger.events.values())[-1]
    assert last.price is None and json.loads(last.reason)['blocked_reason'] == 'INVALID_PRICE'
    assert step(Observation('due', 'BTCUSDT', 15, 15, '15', False, False)) == 'EXIT_PENDING'
    assert synthetic_lab_readback(DurablePositionJournal(path))['positions'][0]['exit_price'] is None
    recovered = Observation('recovery', 'BTCUSDT', 16, 16, '12', False, True)
    assert step(recovered) == 'CLOSED_VERIFIED'
    raw = path.read_bytes()
    assert step(recovered) == 'CLOSED_VERIFIED'
    assert path.read_bytes() == raw
    with pytest.raises(ValueError, match='OBSERVATION_CONFLICT'):
        step(Observation('recovery', 'BTCUSDT', 16, 16, '13', False, True))
    with pytest.raises(ValueError, match='OBSERVATION_SCOPE'):
        step(Observation('holdout', 'BTCUSDT', HOLDOUT_START_MS, HOLDOUT_START_MS, '13', True, True))
    result = synthetic_lab_readback(DurablePositionJournal(path))
    assert result['evidence_class'] == 'SYNTHETIC_TEST'
    assert result['positions'][0]['exit_price'] == '12'


def test_decisions_and_position_survive_process_exit(tmp_path):
    import subprocess
    import sys

    path = tmp_path / 'interrupt.jsonl'
    code = """
import os, sys
from aql.observation.paper_lifecycle import Observation, apply_synthetic
from aql.observation.position_journal import DurablePositionJournal
journal = DurablePositionJournal(sys.argv[1])
scope = dict(strategy_sha256='fixture',symbol='BTCUSDT',holding_ms=10,max_age_ms=2,decide=lambda _: True)
assert apply_synthetic(journal, Observation('declined','BTCUSDT',1,1,'10',False,True),**scope) == 'NO_ENTRY'
assert apply_synthetic(journal, Observation('entry','BTCUSDT',5,5,'10',True,True),**scope) == 'OPEN_MONITORED'
os._exit(23)
"""
    assert subprocess.run([sys.executable, '-c', code, str(path)], check=False).returncode == 23
    scope = dict(strategy_sha256='fixture', symbol='BTCUSDT', holding_ms=10, max_age_ms=2,
                 decide=lambda _: pytest.fail('replayed decision'), exit_decision=lambda _: True)
    assert apply_synthetic(DurablePositionJournal(path), Observation('declined','BTCUSDT',1,1,'10',False,True),
                           **scope) == 'NO_ENTRY'
    with pytest.raises(ValueError, match='OBSERVATION_CONFLICT'):
        apply_synthetic(DurablePositionJournal(path), Observation('declined','BTCUSDT',1,1,'11',False,True), **scope)
    assert apply_synthetic(DurablePositionJournal(path), Observation('late','BTCUSDT',3,7,'10',True,True),
                           **scope) == 'OUT_OF_ORDER'
    assert apply_synthetic(DurablePositionJournal(path), Observation('exit','BTCUSDT',8,8,'11',False,True),
                           **scope) == 'CLOSED_VERIFIED'


def test_rejected_newer_observation_blocks_older_candidate(tmp_path):
    path = tmp_path / 'ordered.jsonl'
    scope = dict(strategy_sha256='fixture', symbol='BTCUSDT', holding_ms=10,
                 max_age_ms=2, decide=lambda _: True)
    journal = DurablePositionJournal(path)
    assert apply_synthetic(journal, Observation('newer', 'BTCUSDT', 10, 10, None, False, True),
                           **scope) == 'ENTRY_BLOCKED_FEED_OR_CLOCK'
    assert apply_synthetic(DurablePositionJournal(path), Observation('older', 'BTCUSDT', 9, 11, '12', True, True),
                           **scope) == 'OUT_OF_ORDER'
    assert not path.exists()
