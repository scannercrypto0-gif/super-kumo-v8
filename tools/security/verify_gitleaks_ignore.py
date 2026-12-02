"""Verify the exact approved historical Gitleaks fingerprints."""
import hashlib
import json
import os
from pathlib import Path
import re

REPORT = Path("docs/security/round-19-gitleaks-findings.json")
IGNORE = Path(".gitleaksignore")
FINGERPRINT = re.compile(r"[0-9a-f]{40}:[A-Za-z0-9_./-]+:[a-z0-9-]+:[1-9][0-9]*")


def main():
    raw = IGNORE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != os.environ["HISTORICAL_GITLEAKS_IGNORE_SHA256"]:
        raise SystemExit(".gitleaksignore SHA-256 differs from the workflow pin")

    findings = json.loads(REPORT.read_text(encoding="utf-8"))["findings"]
    expected = {
        f"{finding['commit']}:{finding['file']}:{finding['rule']}:{finding['line']}"
        for finding in findings
    }
    if len(findings) != 18 or len(expected) != 18 or not all(map(FINGERPRINT.fullmatch, expected)):
        raise SystemExit("Expected exactly 18 unique documented Gitleaks fingerprints")

    actual = raw.decode("utf-8").split("\n")
    if actual[-1] != "" or len(actual) != 19 or set(actual[:-1]) != expected:
        raise SystemExit(".gitleaksignore must contain exactly the documented fingerprints")
    print("Verified 18 exact historical Gitleaks fingerprints and their SHA-256")


if __name__ == "__main__":
    main()
