"""The Shadow entry point uses the existing paired model and reservation."""

import json

from tests.test_warehouse import warehouse
from tools import atlas_shadow_cycle as shadow, btc_frozen_plan as paired


def test_shadow_cli_freezes_and_evaluates_same_slots(tmp_path, monkeypatch, capsys):
    root = tmp_path / 'warehouse'
    ledger = tmp_path / 'ledger'
    plan_path = tmp_path / 'plan.json'
    monkeypatch.setattr(paired, 'OWNER_WAREHOUSE', root)
    monkeypatch.setattr(paired, 'OWNER_PREFLIGHT', tmp_path / 'preflight')
    monkeypatch.setattr(paired, 'OWNER_EXPERIMENTS', tmp_path / 'budget')
    monkeypatch.setattr(paired, 'owner_path', paired.safe)
    monkeypatch.setattr(paired.sys, 'addaudithook', lambda _: None)
    monkeypatch.setattr(paired, 'HistoricalWarehouse', lambda root, **_: warehouse(root))
    root.mkdir()

    original_freeze = paired.freeze

    def short_freeze(**options):
        options.setdefault('evaluation', ('2023-06-04', '2023-06-05'))
        return original_freeze(**options)

    monkeypatch.setattr(paired, 'freeze', short_freeze)
    shadow.main(['paired-freeze', '--out', str(plan_path), '--ledger', str(ledger),
                 '--shadow-slow', '25'])
    pin = capsys.readouterr().out.strip()
    plan = json.loads(plan_path.read_bytes())
    assert plan['base']['slow'] == 21 and plan['shadow']['slow'] == 25
    start, end = plan['windows']['evaluation']
    bars = []
    for i, opened in enumerate(range(start, end, 60_000)):
        price = 20 if i % 60 < 30 else 30
        bars.append((opened, opened + 59_999, price, price, price, price, 1))
    monkeypatch.setattr(paired, 'read_slice', lambda *_: (bars, []))

    shadow.main(['paired-evaluate', '--plan', str(plan_path), '--plan-sha256', pin,
                 '--root', str(root), '--out', str(ledger)])
    result = json.loads(capsys.readouterr().out)
    assert result['verdict'] == 'INCONCLUSIVE'
    assert [row[0] for row in result['slots']] == [end]
    assert result['orders'] == 0 and not result['promotion']
    assert result['trading_authority'] == 'NONE'
    assert json.loads((ledger / 'attempt-1.result.json').read_bytes()) == result
