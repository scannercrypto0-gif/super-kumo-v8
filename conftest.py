"""Generated research tests use a deterministic dummy owner authorization."""
import pytest

from tests.holdout_fixture import install_generated_owner_cutoff


@pytest.fixture(autouse=True)
def generated_owner_cutoff(monkeypatch, request):
    if request.node.path.name != "test_signed_holdout.py":
        install_generated_owner_cutoff(monkeypatch)
