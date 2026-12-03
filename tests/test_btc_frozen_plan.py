"""Synthetic paired evaluation, budget and boundary tests."""

import json
from pathlib import Path
import sys

import pytest

from tools import btc_frozen_plan as frozen


def test_plan_canonical_and_embargoes():
    body = frozen.freeze()
    pin = frozen.seal(frozen.canonical(body))
    frozen.verify_plan(body, pin)
    assert body['base']['slow'] == 21 and body['shadow']['slow'] == 26
    assert frozen.freeze() == body
    with pytest.raises(ValueError, match='FROZEN_EMBARGO_SCOPE'):
        frozen.freeze(validation=('2023-05-03', '2023-06-01'))
    with pytest.raises(ValueError, match='FROZEN_WINDOW_SCOPE'):
        frozen.freeze(evaluation=('2023-06-04', '2026-11-24'))
    with pytest.raises(ValueError, match='FROZEN_PLAN_DIGEST_MISMATCH'):
        frozen.verify_plan(dict(body, trial_budget=3), pin)


def test_paired_arms_share_bars_and_slots_and_are_deterministic(monkeypatch):
    plan = frozen.freeze(evaluation=('2023-06-04', '2023-06-06'))
    start, end = plan['windows']['evaluation']
    minute = 60_000
    prices = [20] * 23 + [30] * 25 + [10] * 26 + [40] * 26 + [15] * 26
    bars = []
    for index, opened in enumerate(range(start, end, minute)):
        price = prices[index % len(prices)]
        bars.append((opened, opened + minute - 1, price, price, price, price, 1))
    store = type('Store', (), dict(symbol='BTCUSDT', locked=False))()
    monkeypatch.setattr(frozen, 'refuse_pending_commit', lambda _: None)
    monkeypatch.setattr(frozen, 'read_slice', lambda *args: (bars, []))
    monkeypatch.setattr(frozen, 'inventory', lambda _: 'same')
    result = frozen.compare(store, plan)
    assert result == frozen.compare(store, plan)
    assert [row[0] for row in result['slots']] == [start + frozen.DAY, end]
    assert result['bar_count'] == 2880 and result['verdict'] == 'INCONCLUSIVE'
    assert result['coverage'] == '1' and result['paired_statistics']['unknown_slots'] == 0


def test_failed_attempt_spends_budget_and_is_retained(tmp_path, monkeypatch):
    root = tmp_path / 'warehouse'
    ledger = tmp_path / 'ledger'
    preflight = tmp_path / 'preflight'
    plan = frozen.freeze(ledger_path=ledger)
    pin = frozen.seal(frozen.canonical(plan))

    def missing(*_):
        raise ValueError('missing synthetic minute')

    monkeypatch.setattr(frozen, 'compare', missing)
    result = frozen.evaluate(root, plan, pin, ledger, preflight=preflight, test_root=True)
    assert result['verdict'] == 'INCONCLUSIVE' and 'missing synthetic minute' in result['failure']
    assert result['promotion'] is False and result['orders'] == 0
    assert json.loads((ledger / 'attempt-1.pending.json').read_bytes())['state'] == 'PENDING'
    assert json.loads((ledger / 'attempt-1.result.json').read_bytes()) == result
    with pytest.raises(ValueError, match='FROZEN_TRIAL_BUDGET_EXHAUSTED'):
        frozen.evaluate(root, plan, pin, ledger, preflight=preflight, test_root=True)
    alternate = tmp_path / 'alternate'
    refrozen = frozen.freeze(ledger_path=alternate)
    assert frozen.experiment_identity(refrozen) == frozen.experiment_identity(plan)
    assert frozen.seal(frozen.canonical(refrozen)) != pin
    with pytest.raises(ValueError, match='FROZEN_TRIAL_BUDGET_EXHAUSTED'):
        frozen.evaluate(root, refrozen, frozen.seal(frozen.canonical(refrozen)), alternate,
                        preflight=preflight, test_root=True)
    assert not (alternate / 'attempt-1.pending.json').exists()
    assert not root.exists()


def test_preflight_ledger_is_bound_to_frozen_absolute_path(tmp_path):
    root = tmp_path / 'warehouse'
    ledger = tmp_path / 'approved'
    rejected = tmp_path / 'preflight'
    plan = frozen.freeze(ledger_path=ledger)
    pin = frozen.seal(frozen.canonical(plan))
    with pytest.raises(ValueError, match='FROZEN_LEDGER_PATH_MISMATCH'):
        frozen.evaluate(root, plan, pin, tmp_path / 'different', preflight=rejected, test_root=True)
    with pytest.raises(ValueError, match='FROZEN_OUTPUT_INSIDE_WAREHOUSE'):
        frozen.evaluate(root, plan, pin, root / 'reports', preflight=rejected, test_root=True)
    with pytest.raises(ValueError, match='FROZEN_PLAN_DIGEST_MISMATCH'):
        frozen.evaluate(root, plan, '0'*64, ledger, preflight=rejected, test_root=True)
    records = list(rejected.glob('rejected-*.json'))
    assert len(records) == 3
    rows = [json.loads(record.read_text()) for record in records]
    assert {row['state'] for row in rows} == {'PREFLIGHT_REJECTED'}
    assert {row['experiment_sha256'] for row in rows} == {frozen.experiment_identity(plan)}
    assert {row['plan_sha256'] for row in rows} == {pin, '0' * 64}
    assert not ledger.exists() and not root.exists() and not (tmp_path / 'different').exists()


def test_owner_cli_rejects_test_temp_for_output_and_records_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(frozen, 'OWNER_WAREHOUSE', tmp_path / 'warehouse')
    monkeypatch.setattr(frozen, 'OWNER_PREFLIGHT', tmp_path / 'preflight')
    original = frozen.owner_path
    monkeypatch.setattr(frozen, 'owner_path', lambda path: (
        Path(path) if path in (frozen.OWNER_WAREHOUSE, frozen.OWNER_PREFLIGHT) else original(path)))
    monkeypatch.setattr(sys, 'addaudithook', lambda _hook: None)
    monkeypatch.setattr(sys, 'argv', ['freeze', 'freeze', '--out', str(tmp_path / 'out')])
    with pytest.raises(ValueError, match='RESEARCH_OWNER_PATH_REQUIRES_E_DRIVE'):
        frozen.main()
    assert len(list(frozen.OWNER_PREFLIGHT.glob('rejected-*.json'))) == 1


def test_argument_parse_rejection_keeps_supplied_plan_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(frozen, 'OWNER_WAREHOUSE', tmp_path / 'warehouse')
    monkeypatch.setattr(frozen, 'OWNER_PREFLIGHT', tmp_path / 'preflight')
    monkeypatch.setattr(frozen, 'owner_path', Path)
    monkeypatch.setattr(sys, 'addaudithook', lambda _hook: None)
    pin = '1' * 64
    monkeypatch.setattr(sys, 'argv', ['frozen', 'evaluate', '--plan-sha256', pin])
    with pytest.raises(SystemExit):
        frozen.main()
    record, = frozen.OWNER_PREFLIGHT.glob('rejected-*.json')
    assert json.loads(record.read_text())['plan_sha256'] == pin


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_paired_reader_refuses_pending_commit(tmp_path, monkeypatch, phase):
    from aql.warehouse.commit import INTENT
    from tests.test_warehouse import warehouse
    store = warehouse(tmp_path)
    marker = store.path(INTENT)
    marker.parent.mkdir()
    if phase == 'before':
        marker.touch()

    def read(*_):
        assert phase == 'after'
        marker.touch()
        return [], []

    monkeypatch.setattr(frozen, 'read_slice', read)
    monkeypatch.setattr(frozen, 'simulate', lambda *_: pytest.fail('pending commit reached replay'))
    with pytest.raises(ValueError, match='RESEARCH_WAREHOUSE_COMMIT_PENDING'):
        frozen.compare(store, frozen.freeze())
