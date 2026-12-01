"""Explicit fixture for subprocesses that only exercise generated research data."""
from tools import atlas_holdout

CHILD_SETUP = """
from tests.holdout_fixture import install_generated_owner_cutoff
install_generated_owner_cutoff()
"""


def install_generated_owner_cutoff(monkeypatch=None):
    from unittest.mock import patch

    if monkeypatch is not None:
        monkeypatch.setattr(atlas_holdout, "_verify_runtime_cutoff", lambda: atlas_holdout.HOLDOUT_START_MS)
    else:
        # The synthetic test child exits immediately after the operation.
        patch.object(atlas_holdout, "_verify_runtime_cutoff", lambda: atlas_holdout.HOLDOUT_START_MS).start()
