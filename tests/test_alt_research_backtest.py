import json

import pytest

from aql.warehouse.gap_registry import HOLDOUT_START_MS, MINUTE, publish
from tests.test_warehouse import DAY, KEY, START, fixture, warehouse
from tools import alt_research_backtest as alt


@pytest.mark.parametrize('symbol', ['ETHUSDT', 'LINKUSDT'])
def test_native_sections_reset_simulation_and_publish_outside_warehouse(tmp_path, monkeypatch, symbol):
    root = tmp_path / 'warehouse'
    store = warehouse(root, symbol=symbol)
    key = KEY.replace('BTCUSDT', symbol)
    raw, checksum = fixture(key=key, count=61, missing=(30,), changed=25)
    with store.writer():
        store.import_archive(raw, checksum, key, observed_ms=START + DAY)
        publish(store, {})
    window = START, START + 61 * MINUTE
    before = {path: path.read_bytes() for path in root.rglob('*') if path.is_file()}
    with pytest.raises(ValueError, match='ALT_RESEARCH_GAP_OVERLAP'):
        alt.run(store, *window, cutoff_ms=START+DAY)
    monkeypatch.setattr(alt, 'validate_output', lambda _: None)
    monkeypatch.setattr(alt, 'owner_path', alt.Path)
    monkeypatch.setattr(alt, 'HistoricalWarehouse', lambda *_args, **_kwargs: store)
    monkeypatch.setattr(alt.sys, 'addaudithook', lambda hook: None)
    output = tmp_path / 'reports' / 'alt.json'
    args = ['--root', str(root), '--out', str(output), '--symbol', symbol,
            '--start-ms', str(window[0]), '--end-ms', str(window[1]),
            '--cutoff-ms', str(START+DAY), '--allow-gaps']
    alt.main(args)
    report = json.loads(output.read_bytes())
    assert report['gap_overlap'] and report['coverage']['missing_candles'] == 1
    assert [section['warmup_candles'] for section in report['sections']] == [21, 21]
    assert report['sections'][0]['metrics']['open_position'] is not None
    assert report['sections'][1]['metrics']['open_position'] is None
    assert report['sections'][1]['metrics']['net_return'] == 0
    assert report['orders'] == 0 and report['trading_authority'] == 'NONE'
    alt.main(args)
    assert json.loads(output.read_bytes()) == report
    assert {path: path.read_bytes() for path in root.rglob('*') if path.is_file()} == before
    args[3] = str(root / 'nested' / 'alt.json')
    with pytest.raises(ValueError, match='ALT_OUTPUT_INSIDE_WAREHOUSE'):
        alt.main(args)


def test_cli_validates_holdout_before_resolving_any_path(monkeypatch):
    monkeypatch.setattr(alt, 'owner_path', lambda *_: pytest.fail('attempted path I/O'))
    with pytest.raises(ValueError, match='HOLDOUT'):
        alt.main(['--root', 'unused', '--out', 'unused', '--symbol', 'ETHUSDT',
                  '--start-ms', str(HOLDOUT_START_MS - MINUTE),
                  '--end-ms', str(HOLDOUT_START_MS + MINUTE),
                  '--cutoff-ms', str(HOLDOUT_START_MS + MINUTE)])

def test_alternative_warehouse_cannot_target_operational_store():
    with pytest.raises(ValueError, match='ALT_OUTPUT_REQUIRES_REPORT_NAMESPACE'):
        alt.main(['--root', r'E:\ATLAS\alternate', '--out',
                  r'E:\ATLAS\DataWarehouse\bars\alt.json', '--symbol', 'ETHUSDT',
                  '--start-ms', str(START), '--end-ms', str(START + MINUTE),
                  '--cutoff-ms', str(START + DAY)])
