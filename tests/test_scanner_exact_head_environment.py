"""Missing external Scanner code is optional only by explicit local request."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TARGET = Path(__file__).with_name("test_g1_g2_scanner_exact_head.py")
PROBE = """
import json, runpy, sys, unittest
try:
    runpy.run_path(sys.argv[1], run_name='scanner_collection_probe')
except (RuntimeError, unittest.SkipTest) as exc:
    print(json.dumps(dict(type=type(exc).__name__, reason=str(exc))))
    raise SystemExit(5 if isinstance(exc, unittest.SkipTest) else 2)
else:
    print(json.dumps(dict(type='LOADED')))
"""


class ScannerEnvironmentPolicy(unittest.TestCase):
    def probe(self, **values):
        env = dict(os.environ)
        for key in ("CI", "GITHUB_ACTIONS", "AQL_REQUIRE_PINNED_SCANNER",
                    "AQL_PINNED_SCANNER_ROOT", "AQL_OPTIONAL_SCANNER_EXACT_HEAD"):
            env.pop(key, None)
        env.update(values)
        result = subprocess.run([sys.executable, "-B", "-c", PROBE, str(TARGET)],
                                env=env, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def assert_required(self, **values):
        code, result = self.probe(**values)
        self.assertEqual(code, 2)
        self.assertEqual(result, dict(type="RuntimeError",
                         reason="PINNED_SCANNER_SOURCE_REQUIRED_NO_SYNTHETIC_FALLBACK"))

    def test_missing_dependency_fails_by_default(self):
        self.assert_required()

    def test_explicit_local_optional_dependency_has_named_skip(self):
        code, result = self.probe(AQL_OPTIONAL_SCANNER_EXACT_HEAD="1")
        self.assertEqual(code, 5)
        self.assertEqual(result, dict(type="SkipTest",
                                     reason="OPTIONAL_SCANNER_EXACT_HEAD_NOT_CONFIGURED"))

    def test_optional_value_must_be_explicit_one(self):
        for value in ("", "true", "yes", "0"):
            with self.subTest(value=value):
                self.assert_required(AQL_OPTIONAL_SCANNER_EXACT_HEAD=value)

    def test_ci_and_required_jobs_cannot_opt_out(self):
        for key in ("CI", "GITHUB_ACTIONS", "AQL_REQUIRE_PINNED_SCANNER"):
            with self.subTest(required_key=key):
                self.assert_required(**{key: "true", "AQL_OPTIONAL_SCANNER_EXACT_HEAD": "1"})

    def test_configured_broken_dependency_is_never_optional(self):
        with tempfile.TemporaryDirectory() as root:
            self.assert_required(AQL_PINNED_SCANNER_ROOT=root,
                                 AQL_OPTIONAL_SCANNER_EXACT_HEAD="1")


if __name__ == "__main__":
    unittest.main()
