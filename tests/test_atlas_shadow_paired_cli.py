"""The Shadow entry point uses the existing paired model and reservation."""

import json
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from tests.test_warehouse import KEY, warehouse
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
    day = date(2023, 6, 4).isoformat()
    key = KEY.replace('2024-01-01', day)
    filename = key.rsplit('/', 1)[-1]
    csv_rows = []
    for i, opened in enumerate(range(start, end, 60_000)):
        price = 20 if i % 60 < 30 else 30
        csv_rows.append(f'{opened},{price},{price},{price},{price},3,{opened+59_999},4,1,2,3,0\n')
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr(filename[:-4] + '.csv', ''.join(csv_rows))
    raw = stream.getvalue()
    manifest = f'{paired.seal(raw)}  {filename}\n'.encode()
    store = warehouse(root)
    with store.writer():
        store.import_archive(raw, manifest, key, observed_ms=end)

    shadow.main(['paired-evaluate', '--plan', str(plan_path), '--plan-sha256', pin,
                 '--root', str(root), '--out', str(ledger)])
    result = json.loads(capsys.readouterr().out)
    assert result['verdict'] == 'INCONCLUSIVE'
    assert [row[0] for row in result['slots']] == [end]
    assert result['orders'] == 0 and not result['promotion']
    assert result['trading_authority'] == 'NONE'
    assert json.loads((ledger / 'attempt-1.result.json').read_bytes()) == result
