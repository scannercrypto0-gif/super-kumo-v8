"""Provision disposable Ed25519 authorization for generated tests."""
import base64
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import subprocess

from tools.pit_oos_readiness.proof import openssl_path


def provision_generated_owner_cutoff(root, folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    git = Path(shutil.which("git")).resolve()
    openssl = Path(openssl_path()).resolve()
    release = subprocess.check_output([str(git), "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    private, public, message, signature, record = (
        folder / name for name in ("private.pem", "public.pem", "message", "signature", "record.json"))
    subprocess.run([str(openssl), "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True)
    try:
        subprocess.run([str(openssl), "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True)
        body = {"role": "owner", "payload": {"schema": "atlas.owner-holdout-cutoff.v1",
                "holdout_start_ms": 1795392000000, "release_sha": release}}
        message.write_bytes(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
        subprocess.run([str(openssl), "pkeyutl", "-sign", "-rawin", "-inkey", str(private),
                        "-in", str(message), "-out", str(signature)], check=True)
        body["signature"] = base64.b64encode(signature.read_bytes()).decode()
        record.write_text(json.dumps(body), encoding="ascii")
    finally:
        private.unlink(missing_ok=True)
    env = {"ATLAS_HOLDOUT_OWNER_PUBLIC_KEY": str(public), "ATLAS_HOLDOUT_OWNER_RECORD": str(record)}
    for name, path in (("GIT", git), ("OPENSSL", openssl)):
        if os.name == "posix" and path.stat().st_uid not in {0, os.geteuid()}:
            # The cloud sandbox may remap packaged tool ownership to nobody.
            copied = folder / name.lower()
            shutil.copyfile(path, copied)
            copied.chmod(0o700)
            path = copied
        env[f"ATLAS_HOLDOUT_{name}_EXE"] = str(path)
        with path.open("rb") as stream:
            env[f"ATLAS_HOLDOUT_{name}_SHA256"] = file_digest(stream, "sha256").hexdigest()
    return env
