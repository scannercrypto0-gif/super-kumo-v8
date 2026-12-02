"""Verify the deployed protocol with ephemeral keys and real Git commits."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.holdout_fixture import provision_generated_owner_cutoff
from tools import atlas_holdout


@pytest.fixture
def authority(tmp_path, monkeypatch):
    root = tmp_path / "release"
    tools = root / "tools"
    tools.mkdir(parents=True)
    module = tools / "atlas_holdout.py"
    shutil.copyfile(atlas_holdout.__file__, module)
    (root / ".gitignore").write_text("ignored.py\n")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Generated test")
    git("config", "user.email", "generated@example.invalid")
    git("add", ".")
    git("commit", "-qm", "release")
    for key, value in provision_generated_owner_cutoff(root, tmp_path / "owner").items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("generated_release_holdout", module)
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return root, git, runtime


def test_runtime_owner_record_required(monkeypatch):
    monkeypatch.delenv("ATLAS_HOLDOUT_OWNER_RECORD", raising=False)
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        atlas_holdout.required_holdout()
    from research_wp_r0.aql_warehouse_research_export_v1 import query_export

    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        query_export(Path("missing-export"), expected_sha256="0" * 64,
                     max_end_ms=atlas_holdout.HOLDOUT_START_MS)


def test_real_signature_and_tree_checks_on_each_call(authority):
    root, git, runtime = authority
    assert runtime.required_holdout() == 1795392000000
    assert runtime.required_holdout() == 1795392000000
    assert runtime._verified_signature.cache_info().hits == 1
    for name in ("untracked.py", "ignored.py"):
        path = root / name
        path.write_text("pass\n")
        with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
            runtime.required_holdout()
        assert str(rejected.value.__cause__) == "HOLDOUT_RELEASE_DIRTY"
        path.unlink()
    tracked = root / ".gitignore"
    original = tracked.read_bytes()
    tracked.write_bytes(original + b"extra.py\n")
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        runtime.required_holdout()
    assert str(rejected.value.__cause__) == "HOLDOUT_RELEASE_DIRTY"
    tracked.write_bytes(original)
    git("commit", "--allow-empty", "-qm", "changed release")
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        runtime.required_holdout()
    assert str(rejected.value.__cause__) == "HOLDOUT_OWNER_RECORD_SCOPE"


def test_invalid_signature_and_alternate_cutoff_are_refused(authority, monkeypatch):
    import os

    _, _, runtime = authority
    record = Path(os.environ["ATLAS_HOLDOUT_OWNER_RECORD"])
    original = json.loads(record.read_bytes())
    record.write_text(json.dumps({**original, "signature": "A" * 86 + "=="}))
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        runtime.required_holdout()
    assert str(rejected.value.__cause__) == "SIGNATURE_INVALID_OWNER"
    record.write_text(json.dumps({**original, "payload": {
        **original["payload"], "holdout_start_ms": 1795392000001,
    }}))
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        runtime.required_holdout()
    assert str(rejected.value.__cause__) == "HOLDOUT_OWNER_RECORD_SCOPE"
    monkeypatch.setenv("ATLAS_HOLDOUT_OPENSSL_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        runtime.required_holdout()
    assert str(rejected.value.__cause__) == "HOLDOUT_TOOL_PIN"


def test_checkout_file_cannot_be_its_own_trust_root(authority, monkeypatch):
    root, _, runtime = authority
    monkeypatch.setenv("ATLAS_HOLDOUT_OWNER_PUBLIC_KEY", str(root / ".gitignore"))
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        runtime.required_holdout()
