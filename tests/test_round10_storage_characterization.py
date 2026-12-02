"""Measure immutable warehouse objects using disposable synthetic files."""
import hashlib

import pytest

from aql.warehouse.storage import Warehouse


def test_interrupted_warehouse_publish_recovers_without_overwriting_object(tmp_path):
    relative = "raw/sample"
    first = Warehouse(tmp_path, test_root=True, reserve=0)
    pending = first.path(relative + ".pending")
    with first.writer():
        pending.parent.mkdir(exist_ok=True)
        pending.write_bytes(b"incomplete")
    assert not first.path(relative).exists()

    restarted = Warehouse(tmp_path, test_root=True, reserve=0)
    payload = b"synthetic finalized warehouse object"
    with restarted.writer():
        published = restarted.write_once(relative, payload)
        assert restarted.write_once(relative, payload) == published
        with pytest.raises(ValueError, match="IMMUTABLE_OBJECT_CONFLICT"):
            restarted.write_once(relative, b"changed")
    assert not pending.exists()
    assert hashlib.sha256(published.read_bytes()).digest() == hashlib.sha256(payload).digest()
    assert published.stat().st_size == len(payload)


def test_warehouse_parent_escape_preserves_sibling_evidence(tmp_path):
    root = tmp_path / "managed"
    root.mkdir()
    sibling = tmp_path / "owner.json"
    sibling.write_bytes(b"outside disposable warehouse")
    warehouse = Warehouse(root, test_root=True, reserve=0)
    with pytest.raises(ValueError, match="PATH_ESCAPE"):
        warehouse.path("raw/../../owner.json")
    assert sibling.read_bytes() == b"outside disposable warehouse"
