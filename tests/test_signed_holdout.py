import base64
import json
from pathlib import Path

import pytest

from tools import atlas_holdout
from tools.pit_oos_readiness import proof


RELEASE = "1" * 40
RFC8032_PUBLIC_KEY = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
PEM = ("-----BEGIN PUBLIC KEY-----\n"
       + base64.b64encode(bytes.fromhex("302a300506032b6570032100") + RFC8032_PUBLIC_KEY).decode()
       + "\n-----END PUBLIC KEY-----\n")


@pytest.fixture
def provisioned(tmp_path, monkeypatch):
    key = tmp_path / "owner.pem"
    key.write_text(PEM, encoding="ascii")
    record = tmp_path / "holdout.json"
    body = {"role": "owner", "payload": {"schema": atlas_holdout.SCHEMA,
            "holdout_start_ms": atlas_holdout.HOLDOUT_START_MS, "release_sha": RELEASE},
            "signature": base64.b64encode(bytes(64)).decode()}
    record.write_text(json.dumps(body), encoding="ascii")
    monkeypatch.setenv("ATLAS_HOLDOUT_OWNER_PUBLIC_KEY", str(key))
    monkeypatch.setenv("ATLAS_HOLDOUT_OWNER_RECORD", str(record))
    monkeypatch.setattr(atlas_holdout, "_release_sha", lambda root: RELEASE)
    return record, body


def test_runtime_owner_record_required(monkeypatch):
    monkeypatch.delenv("ATLAS_HOLDOUT_OWNER_RECORD", raising=False)
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        atlas_holdout.required_holdout()
    from research_wp_r0.aql_warehouse_research_export_v1 import query_export

    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        query_export(Path("missing-export"), expected_sha256="0" * 64,
                     max_end_ms=atlas_holdout.HOLDOUT_START_MS)


def test_owner_record_checks_release_cutoff_and_delegates_signature(provisioned, monkeypatch):
    record, body = provisioned
    calls = []
    monkeypatch.setattr(proof, "verify_signature", lambda *args: calls.append(args))
    assert atlas_holdout.required_holdout() == 1795392000000
    assert calls == [("owner", body, PEM)]
    for mismatch in ({"holdout_start_ms": 1795392000001},
                     {"holdout_start_ms": 1795392000000.0}, {"release_sha": "2" * 40}):
        record.write_text(json.dumps({**body, "payload": {**body["payload"], **mismatch}}), encoding="ascii")
        with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
            atlas_holdout.required_holdout()
    assert len(calls) == 1


def test_invalid_signature_rejected_by_openssl(provisioned):
    try:
        proof.openssl_path()
    except ValueError:
        pytest.skip("OpenSSL unavailable")
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED") as rejected:
        atlas_holdout.required_holdout()
    assert str(rejected.value.__cause__) == "SIGNATURE_INVALID_OWNER"


def test_checkout_file_cannot_be_its_own_trust_root(provisioned, monkeypatch):
    monkeypatch.setenv("ATLAS_HOLDOUT_OWNER_PUBLIC_KEY", str(Path(atlas_holdout.__file__).resolve()))
    with pytest.raises(ValueError, match="HOLDOUT_OWNER_AUTHORITY_UNVERIFIED"):
        atlas_holdout.required_holdout()
