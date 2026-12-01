"""Owner-signed historical cutoff for the running Atlas checkout."""

import json
import os
from pathlib import Path
import subprocess

HOLDOUT_START_MS = 1795392000000
SCHEMA = "atlas.owner-holdout-cutoff.v1"


def _read_external(value, root, limit):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("HOLDOUT_EXTERNAL_PATH_REQUIRED")
    path = path.resolve(strict=True)
    if path.is_relative_to(root) or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("HOLDOUT_EXTERNAL_PATH_REQUIRED")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("HOLDOUT_AUTHORITY_FILE_SIZE")
    return raw


def _release_sha(root):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    common = ["git", "-C", str(root)]

    def git(*args):
        return subprocess.run([*common, *args], env=env, check=True, capture_output=True,
                              timeout=8, text=True).stdout.strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("HOLDOUT_RELEASE_CHECKOUT")
    release = git("rev-parse", "--verify", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("HOLDOUT_RELEASE_DIRTY")
    return release


def verify_owner_cutoff(record, public_key, release_sha):
    from tools.pit_oos_readiness.proof import public_key_identity, verify_signature

    expected = {"schema": SCHEMA, "holdout_start_ms": HOLDOUT_START_MS, "release_sha": release_sha}
    if (type(release_sha) is not str or len(release_sha) != 40
            or any(c not in "0123456789abcdef" for c in release_sha)
            or type(record) is not dict or type(record.get("payload")) is not dict
            or type(record["payload"].get("holdout_start_ms")) is not int
            or record["payload"] != expected):
        raise ValueError("HOLDOUT_OWNER_RECORD_SCOPE")
    public_key_identity(public_key)
    verify_signature("owner", record, public_key)
    return HOLDOUT_START_MS


def required_holdout():
    """Verify the externally provisioned cutoff before an Atlas Holdout gate."""
    return _verify_runtime_cutoff()


def _verify_runtime_cutoff():
    root = Path(__file__).resolve().parents[1]
    try:
        key_path = os.environ["ATLAS_HOLDOUT_OWNER_PUBLIC_KEY"]
        record_path = os.environ["ATLAS_HOLDOUT_OWNER_RECORD"]
        key = _read_external(key_path, root, 256).decode("ascii")
        record = json.loads(_read_external(record_path, root, 4096))
        return verify_owner_cutoff(record, key, _release_sha(root))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError("HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") from exc
