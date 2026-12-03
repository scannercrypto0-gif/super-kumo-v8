from tools.btc_qualification_rehearsal import rehearsal


def test_rehearsal_replays_frozen_pair_and_preserves_real_block():
    report = rehearsal()
    assert report == rehearsal()
    assert report['scope'] == 'SYNTHETIC_TESTED'
    assert report['scientific_verdict'] == 'REAL_PIT_OOS_BLOCKED'
    assert not report['promotion'] and report['orders'] == 0
    assert report['trading_authority'] == 'NONE'
    assert len(report['frozen_pair_result']['slots']) == 2
    assert report['statistical_input_result']['verdict'] == 'INCONCLUSIVE'
    assert report['paired_lab']['scope'] == 'RETROSPECTIVE_NON_PIT_DESCRIPTIVE'
    assert report['paired_lab']['test_only']



def test_direct_rehearsal_is_deterministic_from_outside_repo(tmp_path):
    import json
    from pathlib import Path
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[1] / 'tools' / 'btc_qualification_rehearsal.py'
    args = [sys.executable, '-I', '-B', str(script)]
    first = subprocess.check_output(args, cwd=tmp_path)
    assert first == subprocess.check_output(args, cwd=tmp_path)
    assert json.loads(first)['scientific_verdict'] == 'REAL_PIT_OOS_BLOCKED'


def test_compare_refuses_warehouse_changed_during_simulation(tmp_path, monkeypatch):
    import pytest
    from tests.test_warehouse import warehouse
    from tools import btc_frozen_plan as paired

    def simulate(_plan, _bars):
        (tmp_path / 'changed').write_bytes(b'fixture')
        return {}

    monkeypatch.setattr(paired, 'read_slice', lambda *_: ([], []))
    monkeypatch.setattr(paired, 'compare_bars', simulate)
    with pytest.raises(ValueError, match='PIPELINE_WAREHOUSE_CHANGED'):
        paired.compare(warehouse(tmp_path), paired.freeze())
