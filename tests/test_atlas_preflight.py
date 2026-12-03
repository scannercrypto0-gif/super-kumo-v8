from tools import atlas_preflight as preflight


def test_local_preflight_emits_all_statuses_without_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(preflight, 'disk', lambda _: ('PASS', 'sufficient synthetic capacity'))
    monkeypatch.setattr(preflight, 'inventory', lambda _: ('PASS', 'synthetic warehouse'))
    monkeypatch.setattr(preflight, 'verify_accepted_core_bytes', lambda: {'exact_accepted_files': 17})
    monkeypatch.setattr(preflight, 'local_main', lambda: ('UNKNOWN', 'cached main absent'))
    monkeypatch.setattr(preflight, 'imports', lambda: ('PASS', 'synthetic imports'))
    assert preflight.run(tmp_path) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 8
    assert 'PASS Holdout: 1795392000000' in lines
    assert any(line.startswith('UNKNOWN collector evidence:') for line in lines)
    assert any(line.startswith('UNKNOWN macro store:') for line in lines)
    assert not list(tmp_path.iterdir())


def test_missing_atlas_stops_without_touching_files(tmp_path):
    assert preflight.run(tmp_path / 'absent') == 2
    assert not list(tmp_path.iterdir())
