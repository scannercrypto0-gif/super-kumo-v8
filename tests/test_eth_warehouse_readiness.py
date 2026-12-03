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
