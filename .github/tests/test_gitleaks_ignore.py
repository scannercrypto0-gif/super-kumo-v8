"""Regression tests for the pinned historical Gitleaks ignore file."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path("docs/security/round-19-gitleaks-findings.json")
IGNORE = Path(".gitleaksignore")
VERIFIER = ROOT / "tools/security/verify_gitleaks_ignore.py"


@pytest.fixture
def checkout(tmp_path):
    (tmp_path / REPORT).parent.mkdir(parents=True)
    (tmp_path / REPORT).write_bytes((ROOT / REPORT).read_bytes())
    (tmp_path / IGNORE).write_bytes((ROOT / IGNORE).read_bytes())
    return tmp_path


def verify(checkout):
    return subprocess.run(
        [sys.executable, str(VERIFIER)], cwd=checkout, capture_output=True, text=True,
    )


def test_accepts_approved_bytes_and_report(checkout):
    result = verify(checkout)
    assert result.returncode == 0, result.stderr


def test_rejects_report_only_change(checkout):
    report_path = checkout / REPORT
    report = json.loads(report_path.read_bytes())
    report["findings"][0]["commit"] = "0" * 40
    report_path.write_text(json.dumps(report), encoding="utf-8")
    result = verify(checkout)
    assert result.returncode == 1
    assert "exactly the documented fingerprints" in result.stderr


@pytest.mark.parametrize("change", [
    "delete", "append", "replace_both", "reorder", "space", "no_final_newline",
])
def test_rejects_changes_to_pinned_bytes(checkout, change):
    path = checkout / IGNORE
    lines = path.read_bytes().splitlines(keepends=True)
    if change == "delete":
        del lines[0]
    elif change == "append":
        lines.append(b"0" * 40 + b":synthetic.txt:generic-api-key:1\n")
    elif change == "replace_both":
        lines[0] = b"0" * 40 + lines[0][40:]
        report_path = checkout / REPORT
        report = json.loads(report_path.read_bytes())
        report["findings"][0]["commit"] = "0" * 40
        report_path.write_text(json.dumps(report), encoding="utf-8")
        assert len(lines) == len(report["findings"]) == 18
    elif change == "reorder":
        lines[0], lines[1] = lines[1], lines[0]
    elif change == "space":
        lines[0] = lines[0].rstrip(b"\n") + b" \n"
    elif change == "no_final_newline":
        lines[-1] = lines[-1].rstrip(b"\n")
    path.write_bytes(b"".join(lines))
    result = verify(checkout)
    assert result.returncode == 1
    assert "SHA-256 differs from the workflow pin" in result.stderr


def test_new_synthetic_finding_fails_with_full_ignore(tmp_path):
    scanner = os.environ["GITLEAKS_BIN"]
    assert subprocess.check_output([scanner, "version"], text=True).strip() == "8.30.0"
    repo = tmp_path / "synthetic"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "--quiet")
    # The deterministic digest of this label is an inert fixture value.
    fake = hashlib.sha256(b"SYNTHETIC SCANNER TEST ONLY; NOT A CREDENTIAL").hexdigest()
    (repo / "synthetic.txt").write_text(f'api_key = "{fake}"\n', encoding="utf-8")
    git("add", "synthetic.txt")
    git("-c", "user.name=Synthetic fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Synthetic scanner fixture")
    (repo / IGNORE).write_bytes((ROOT / IGNORE).read_bytes())
    report = tmp_path / "redacted.json"
    scan = subprocess.run(
        [scanner, "git", "--redact=100", "--log-opts=--all --diff-merges=first-parent",
         "--report-format=json", f"--report-path={report}", "--exit-code=42", "."],
        cwd=repo, capture_output=True, text=True,
    )
    assert scan.returncode == 42, scan.stderr
    findings = json.loads(report.read_bytes())
    assert len(findings) == 1
    assert findings[0]["Fingerprint"].endswith(":synthetic.txt:generic-api-key:1")
