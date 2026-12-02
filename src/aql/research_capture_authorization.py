"""Validate the operator's structured authorization for original 1m research capture."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess

CAPTURE_SCOPE = "binance-spot:BTCUSDT:1m:original-research"
_FIELDS = {"owner_decision", "scope", "release_sha", "expires_at"}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate authorization field")
    return fields


class CaptureAuthorizationExpired(ValueError):
    def __init__(self):
        super().__init__("ORIGINAL_CAPTURE_AUTHORIZATION_EXPIRED")
        self.partial_capture = None


def _authorization_now():
    return datetime.now(timezone.utc)


def capture_authorization_remaining(expires_at):
    remaining = (expires_at - _authorization_now()).total_seconds()
    if remaining <= 0:
        raise CaptureAuthorizationExpired()
    return remaining


def _capture_release_sha():
    root = Path(__file__).resolve().parents[2]
    # Resolve the source checkout rather than an inherited Git index/worktree.
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ["git", "--no-optional-locks", "-C", str(root)]

    def read(*args):
        return subprocess.check_output(
            [*git, *args], env=git_env, stderr=subprocess.DEVNULL, timeout=5,
        )

    try:
        top = Path(os.fsdecode(read("rev-parse", "--show-toplevel").rstrip(b"\r\n")))
        if top.resolve() != root:
            raise ValueError("ORIGINAL_CAPTURE_RELEASE_UNVERIFIED")
        head = read("rev-parse", "--verify", "HEAD^{commit}")
        # Git-ignored outputs are excluded. Tracked edits, unignored files,
        # and dirty submodules all appear in this porcelain status.
        if read("status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--ignore-submodules=none"):
            raise ValueError("ORIGINAL_CAPTURE_RELEASE_TREE_DIRTY")
        if read("rev-parse", "--verify", "HEAD^{commit}") != head:
            raise ValueError("ORIGINAL_CAPTURE_RELEASE_UNVERIFIED")
        return head.decode("ascii").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError("ORIGINAL_CAPTURE_RELEASE_UNVERIFIED") from None


def require_capture_authorization():
    """Require a scoped, unexpired operator assertion bound to checkout HEAD."""
    value = os.environ.get("AQL_CAPTURE_AUTHORIZATION")
    if value is None or not value.strip():
        raise ValueError("ORIGINAL_CAPTURE_AUTHORIZATION_REQUIRED")
    try:
        fields = json.loads(value, object_pairs_hook=_unique_fields)
        if not isinstance(fields, dict) or fields.keys() != _FIELDS:
            raise ValueError
        if any(not isinstance(field, str) for field in fields.values()):
            raise ValueError
        if not 1 <= len(fields["owner_decision"].strip()) <= 256:
            raise ValueError
        if not re.fullmatch(r"[0-9a-f]{40}", fields["release_sha"]):
            raise ValueError
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                            fields["expires_at"]):
            raise ValueError
        expires = datetime.strptime(fields["expires_at"], "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, RecursionError):
        raise ValueError("ORIGINAL_CAPTURE_AUTHORIZATION_FORMAT_INVALID") from None
    if fields["scope"] != CAPTURE_SCOPE:
        raise ValueError("ORIGINAL_CAPTURE_AUTHORIZATION_SCOPE_MISMATCH")
    expires = expires.replace(tzinfo=timezone.utc)
    capture_authorization_remaining(expires)
    if fields["release_sha"] != _capture_release_sha():
        raise ValueError("ORIGINAL_CAPTURE_AUTHORIZATION_RELEASE_MISMATCH")
    capture_authorization_remaining(expires)
    return expires
