import pytest

from tests.test_warehouse import KEY, fixture, warehouse
from tools import eth_warehouse_readiness as readiness


def test_capacity_targets_eth_only(tmp_path, monkeypatch):
    store = warehouse(tmp_path / 'root', symbol='ETHUSDT')
    monkeypatch.setattr(readiness, 'plan_warehouse', lambda *_args, **_kw: dict(new_data_budget_bytes=123))
    report = readiness.readiness(store)
    assert report['warehouse_root'] == str(store.root)
    assert report['warehouse_root'].endswith('ETHUSDT')
    assert report['capacity']['new_data_budget_bytes'] == 123
    assert report['downloads'] == 0 and report['ETH_DECISION'] == 'PENDING'
    assert not store.root.exists()


def test_archive_checksum_and_holdout_before_open(tmp_path):
    archive_id = KEY.replace('BTCUSDT', 'ETHUSDT')
    raw, manifest = fixture(key=archive_id)
    archive = tmp_path / archive_id.rsplit('/', 1)[-1]
    checksum = archive.with_suffix('.zip.CHECKSUM')
    archive.write_bytes(raw)
    checksum.write_bytes(manifest)
    assert readiness.verify_retained(archive_id, archive, checksum)['rows'] == 1440
    checksum.write_bytes(b'bad fixture')
    with pytest.raises(ValueError, match='PUBLISHER_CHECKSUM_MISMATCH'):
        readiness.verify_retained(archive_id, archive, checksum)
    with pytest.raises(ValueError, match='ETH_READINESS_HOLDOUT'):
        readiness.verify_retained(archive_id.replace('2024-01-01', '2026-11-23'),
                                  tmp_path / 'absent.zip', checksum)



def test_partial_archive_is_descriptive_only_and_cli_refuses(tmp_path, monkeypatch, capsys):
    import json
    import sys

    archive_id = KEY.replace('BTCUSDT', 'ETHUSDT')
    raw, manifest = fixture(key=archive_id, count=1439)
    archive = tmp_path / archive_id.rsplit('/', 1)[-1]
    checksum = archive.with_suffix('.zip.CHECKSUM')
    archive.write_bytes(raw)
    checksum.write_bytes(manifest)
    monkeypatch.setattr(readiness, 'owner_path', lambda path: path)
    monkeypatch.setattr(readiness, 'HistoricalWarehouse', warehouse)
    monkeypatch.setattr(readiness, 'plan_warehouse', lambda *_a, **_kw: dict(new_data_budget_bytes=123))
    monkeypatch.setattr(sys, 'addaudithook', lambda _: None)
    root = tmp_path / 'root'
    monkeypatch.setattr(sys, 'argv', ['eth', '--root', str(root), '--archive-id', archive_id,
                                      '--zip', str(archive), '--checksum', str(checksum)])
    assert readiness.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'STOP_ARCHIVE_BOUNDARY'
    assert report['retained_archive']['missing_suffix_minutes'] == 1
    monkeypatch.setattr(sys, 'argv', ['eth', '--root', str(root)])
    monkeypatch.setattr(readiness, 'plan_warehouse', lambda *_a, **_kw: dict(new_data_budget_bytes=0))
    assert readiness.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == report['capacity']['status'] == 'STOP_CAPACITY'


@pytest.mark.parametrize('path', ['E:/ATLAS/reports/../DataWarehouse', 'E:/OTHER/a',
                                  'E:/ATLAS/item.', 'E:/ATLAS/ARCHIV~1', 'E:/ATLAS/item:stream'])
def test_ambiguous_or_outside_owner_path_refused(path):
    with pytest.raises(ValueError, match='ETH_READINESS_OWNER_E_PATH'):
        readiness.owner_windows_path(path)
