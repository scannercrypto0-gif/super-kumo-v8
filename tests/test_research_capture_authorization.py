from datetime import datetime, timedelta, timezone
import json
import subprocess

import pytest

from aql import research_capture_authorization as authorization


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "--quiet")
    source = tmp_path / "src/aql/research_capture_authorization.py"
    source.parent.mkdir(parents=True)
    source.write_text("# synthetic tracked module\n")
    (tmp_path / ".gitignore").write_text("runtime-output/\n")
    git("add", ".")
    git("-c", "user.name=Synthetic fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Synthetic release")
    git("config", "status.showUntrackedFiles", "no")
    monkeypatch.setattr(authorization, "__file__", str(source))
    monkeypatch.setenv("AQL_CAPTURE_AUTHORIZATION", json.dumps({
        "owner_decision": "synthetic-fixture-decision",
        "scope": authorization.CAPTURE_SCOPE,
        "release_sha": git("rev-parse", "HEAD"),
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }))
    return tmp_path, source, git


def test_clean_release_is_accepted(checkout):
    assert authorization.require_capture_authorization() > datetime.now(timezone.utc)


@pytest.mark.parametrize("staged", [False, True])
def test_modified_release_is_rejected(checkout, staged):
    root, source, git = checkout
    source.write_text("# changed tracked module\n")
    if staged:
        git("add", str(source.relative_to(root)))
    with pytest.raises(ValueError, match="ORIGINAL_CAPTURE_RELEASE_TREE_DIRTY"):
        authorization.require_capture_authorization()


def test_nonignored_untracked_file_is_rejected(checkout):
    _, source, _ = checkout
    source.with_name("new.py").write_text("# synthetic untracked module\n")
    with pytest.raises(ValueError, match="ORIGINAL_CAPTURE_RELEASE_TREE_DIRTY"):
        authorization.require_capture_authorization()


def test_gitignored_runtime_output_is_excluded(checkout):
    root, _, _ = checkout
    runtime = root / "runtime-output"
    runtime.mkdir()
    (runtime / "spool.txt").write_text("synthetic output")
    assert authorization.require_capture_authorization() > datetime.now(timezone.utc)
