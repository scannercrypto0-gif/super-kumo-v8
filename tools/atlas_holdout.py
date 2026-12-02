"""Owner-signed historical cutoff for the running Atlas checkout."""

import base64
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory

HOLDOUT_START_MS = 1795392000000
SCHEMA = "atlas.owner-holdout-cutoff.v1"


def _protected_path(value, root, *, single_link=True):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("HOLDOUT_EXTERNAL_PATH_REQUIRED")
    path = path.resolve(strict=True)
    if path.is_relative_to(root) or not path.is_file() or (single_link and path.stat().st_nlink != 1):
        raise ValueError("HOLDOUT_EXTERNAL_PATH_REQUIRED")
    if os.name == "posix":
        for component in (path, *path.parents):
            info = component.stat()
            sticky_directory = component.is_dir() and info.st_mode & stat.S_ISVTX
            owned = component not in {path, path.parent} or info.st_uid in {0, os.geteuid()}
            if not owned or (info.st_mode & 0o022 and not sticky_directory):
                raise ValueError("HOLDOUT_EXTERNAL_PATH_PERMISSIONS")
    return path


def _read_external(value, root, limit):
    path = _protected_path(value, root)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("HOLDOUT_AUTHORITY_FILE_SIZE")
    return raw


def file_sha256(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pinned_executable(name, root):
    path = _protected_path(os.environ[f"ATLAS_HOLDOUT_{name}_EXE"], root, single_link=False)
    digest = file_sha256(path)
    if digest != os.environ[f"ATLAS_HOLDOUT_{name}_SHA256"]:
        raise ValueError("HOLDOUT_TOOL_PIN")
    return str(path), digest


def _release_sha(root, git_executable):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    common = [git_executable, "--no-optional-locks", "-C", str(root)]

    def git(*args):
        return subprocess.run([*common, *args], env=env, check=True, capture_output=True,
                              timeout=8, text=True).stdout.strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("HOLDOUT_RELEASE_CHECKOUT")
    release = git("rev-parse", "--verify", "HEAD")
    # Dependency checkouts have their own provenance gates. The cache is data-only.
    generated = {".integration", ".integration/", "tools/pit_oos_readiness/.native/",
                 ".pytest_cache/"}
    changes = git("status", "--porcelain", "--untracked-files=normal", "--ignored=matching")
    if any(line[:3] not in {"?? ", "!! "} or line[3:] not in generated
           for line in changes.splitlines()):
        raise ValueError("HOLDOUT_RELEASE_DIRTY")
    if any(not line.startswith("H ") for line in git("ls-files", "-v").splitlines()):
        raise ValueError("HOLDOUT_RELEASE_INDEX_FLAGS")
    return release


def verify_owner_cutoff(record, public_key, release_sha, openssl_executable):
    expected = {"schema": SCHEMA, "holdout_start_ms": HOLDOUT_START_MS, "release_sha": release_sha}
    if (type(release_sha) is not str or len(release_sha) != 40
            or any(c not in "0123456789abcdef" for c in release_sha)
            or type(record) is not dict or type(record.get("payload")) is not dict
            or type(record["payload"].get("holdout_start_ms")) is not int
            or record["payload"] != expected):
        raise ValueError("HOLDOUT_OWNER_RECORD_SCOPE")
    if set(record) != {"role", "payload", "signature"} or record["role"] != "owner":
        raise ValueError("HOLDOUT_OWNER_RECORD_SCOPE")
    lines = public_key.strip().splitlines()
    if len(lines) != 3 or lines[0] != "-----BEGIN PUBLIC KEY-----" or lines[2] != "-----END PUBLIC KEY-----":
        raise ValueError("HOLDOUT_PUBLIC_KEY_FORMAT")
    key_der = base64.b64decode(lines[1], validate=True)
    signature = base64.b64decode(record["signature"], validate=True)
    if (len(key_der) != 44 or not key_der.startswith(bytes.fromhex("302a300506032b6570032100"))
            or len(signature) != 64):
        raise ValueError("HOLDOUT_ED25519_REQUIRED")
    message = json.dumps({"role": "owner", "payload": expected}, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    with TemporaryDirectory(prefix="atlas-holdout-verification-") as directory:
        folder = Path(directory)
        key, payload, sig = (folder / name for name in ("key.pem", "message", "signature"))
        key.write_bytes(public_key.encode("ascii"))
        payload.write_bytes(message)
        sig.write_bytes(signature)
        result = subprocess.run([openssl_executable, "pkeyutl", "-verify", "-pubin", "-rawin",
                                 "-inkey", str(key), "-in", str(payload), "-sigfile", str(sig)],
                                capture_output=True, timeout=10, check=False)
    if result.returncode != 0:
        raise ValueError("SIGNATURE_INVALID_OWNER")
    return HOLDOUT_START_MS


def required_holdout():
    """Verify the externally provisioned cutoff before an Atlas Holdout gate."""
    return _verify_runtime_cutoff()


def _verify_runtime_cutoff():
    root = Path(__file__).resolve().parents[1]
    try:
        key_path = os.environ["ATLAS_HOLDOUT_OWNER_PUBLIC_KEY"]
        record_path = os.environ["ATLAS_HOLDOUT_OWNER_RECORD"]
        git, _ = _pinned_executable("GIT", root)
        openssl, openssl_pin = _pinned_executable("OPENSSL", root)
        key = _read_external(key_path, root, 256).decode("ascii")
        raw = _read_external(record_path, root, 4096)
        return _verified_signature(raw, key, _release_sha(root, git), openssl, openssl_pin)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError("HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") from exc


@lru_cache(maxsize=4)
def _verified_signature(raw, key, release_sha, openssl, openssl_pin):
    # The checkout, external files and executable digests are checked before every lookup.
    return verify_owner_cutoff(json.loads(raw), key, release_sha, openssl)
