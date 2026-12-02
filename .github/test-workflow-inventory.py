"""Round-trip and rejection checks for the pinned workflow inventory."""
import csv
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copyfile

INVENTORY_DIR = Path(__file__).resolve().parent


class WorkflowInventoryTests(unittest.TestCase):
    def test_json_backslash_dot_round_trip(self):
        value = r"tools/atlas_017_discoverer_review\.py"
        payload = {"path": value}
        encoded = json.dumps(payload)
        self.assertIn(r"review\\.py", encoded)
        self.assertEqual(json.loads(encoded), payload)

    def assert_rejected(self, expected, mutate):
        with (INVENTORY_DIR / "workflow-inventory.tsv").open(
            encoding="utf-8", newline=""
        ) as stream:
            rows = list(csv.reader(stream, delimiter="\t"))
        mutate(rows)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            verifier = root / "verify-workflow-inventory.py"
            copyfile(INVENTORY_DIR / verifier.name, verifier)
            with (root / "workflow-inventory.tsv").open(
                "w", encoding="utf-8", newline=""
            ) as stream:
                csv.writer(stream, delimiter="\t").writerows(rows)
            result = subprocess.run(
                [sys.executable, str(verifier)],
                cwd=INVENTORY_DIR.parent,
                capture_output=True,
                text=True,
            )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(expected, result.stderr)

    def assert_bad_field(self, field, value, expected):
        def mutate(rows):
            rows[1][rows[0].index(field)] = value
        self.assert_rejected(expected, mutate)

    def test_duplicate_header(self):
        self.assert_rejected("Duplicate TSV column", lambda rows: rows[0].append(rows[0][0]))

    def test_missing_column(self):
        self.assert_rejected("Missing TSV columns", lambda rows: rows[0].pop())

    def test_short_row(self):
        self.assert_rejected("incorrect TSV field count", lambda rows: rows[1].pop())

    def test_duplicate_workflow(self):
        self.assert_rejected("Duplicate workflow", lambda rows: rows.append(rows[1][:]))

    def test_invalid_hash(self):
        self.assert_bad_field("git_blob_sha", "0", "invalid git_blob_sha")

    def test_invalid_status(self):
        self.assert_bad_field("exact_head_ci_status", "PASS", "invalid exact_head_ci_status")

    def test_invalid_json_escape(self):
        self.assert_bad_field("path_filters", r'{"a":"\q"}', "invalid JSON")

    def test_extraction_mismatch(self):
        self.assert_bad_field("pull_request_target", "YES", "extraction mismatch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
