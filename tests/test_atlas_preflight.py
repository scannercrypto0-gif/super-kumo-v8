import subprocess

import pytest

from tests.test_warehouse import fixture, warehouse
from tools import atlas_preflight as preflight


def test_missing_prerequisites_emit_status_and_block_without_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(preflight, 'disk', lambda _: ('PASS', 'sufficient synthetic capacity'))
    assert preflight.run(tmp_path) == 2
    lines = capsys.readouterr().out.splitlines()
    assert 'PASS Holdout: 1795392000000' in lines
    assert any(line.startswith('UNKNOWN collector evidence:') for line in lines)
    assert any(line.startswith('FAIL macro store:') for line in lines)
    assert lines[-1] == 'STOP PREFLIGHT_BASE_REQUIREMENTS'
    assert not list(tmp_path.iterdir())


def test_warehouse_requires_native_coverage_and_no_pending_commit(tmp_path, monkeypatch):
    from tests.test_warehouse import KEY, DAY

    start = preflight.START
    key = KEY.replace('2024-01-01', '2023-04-01')

    store = warehouse(tmp_path)
    monkeypatch.setattr(preflight, 'END', start + DAY)
    with pytest.raises(ValueError):
        preflight.inventory(store)
    raw, manifest = fixture(start, key)
    with store.writer():
        store.import_archive(raw, manifest, key, observed_ms=start + DAY)
    assert preflight.inventory(store)[0] == 'PASS'
    from aql.warehouse.commit import INTENT
    store.path(INTENT).write_bytes(b'fixture pending marker')
    with pytest.raises(ValueError, match='COMMIT_PENDING'):
        preflight.inventory(store)


def test_offline_head_guard_compares_actual_local_refs(tmp_path):
    def git(*args):
        subprocess.run(['git', '-C', str(tmp_path), *args], check=True, capture_output=True)

    git('init')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '--allow-empty', '-m', 'initial')
    assert preflight.local_main(tmp_path)[0] == 'UNKNOWN'
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    assert preflight.local_main(tmp_path)[0] == 'PASS'
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '--allow-empty', '-m', 'other checkout')
    assert preflight.local_main(tmp_path)[0] == 'FAIL'


def test_missing_atlas_stops_without_touching_files(tmp_path):
    assert preflight.run(tmp_path / 'absent') == 2
    assert not list(tmp_path.iterdir())


def test_empty_macro_store_refuses(tmp_path):
    with pytest.raises(ValueError, match='PREFLIGHT_MACRO_STORE_EMPTY'):
        preflight.macro_store(tmp_path)
