"""Generated research tests use real disposable owner signatures."""
from pathlib import Path

import pytest

from tests.holdout_fixture import provision_generated_owner_cutoff


@pytest.fixture(scope="session")
def generated_holdout_environment(tmp_path_factory):
    return provision_generated_owner_cutoff(Path(__file__).resolve().parent,
                                            tmp_path_factory.mktemp("signed-owner"))


@pytest.fixture(autouse=True)
def generated_owner_cutoff(monkeypatch, request):
    if request.node.path.name != "test_signed_holdout.py":
        for key, value in request.getfixturevalue("generated_holdout_environment").items():
            monkeypatch.setenv(key, value)
