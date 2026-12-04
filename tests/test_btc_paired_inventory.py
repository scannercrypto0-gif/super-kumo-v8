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
