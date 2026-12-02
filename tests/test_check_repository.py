import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).resolve().parents[1] / "tools/check_repository.py"


class RepositoryCheckerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, content=""):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def check(self, expected_exit):
        before = {path: path.read_bytes() if path.is_file() else None
                  for path in self.root.rglob("*")}
        result = subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--root", str(self.root)],
            cwd=self.root, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, expected_exit, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(before, {path: path.read_bytes() if path.is_file() else None
                                  for path in self.root.rglob("*")})
        return json.loads(result.stdout)

    def test_workflow_paths_and_unchecked_references(self):
        workflow = ".github/workflows/fixture.yml"
        self.write(workflow, """steps:
  - run: python tests/test_ok.py tests/test_missing.py
  - run: bash ./tools/missing.sh
  - run: python .github/tests/test_ok.py
  - run: python tests/test_*.py
  - run: python tests/${{ matrix.module }}.py
  - run: python -m unittest discover -s tests -p test_ok.py
  # - run: python tests/commented_out.py
""")
        self.write("tests/test_ok.py")
        self.write(".github/tests/test_ok.py")
        report = self.check(1)
        self.assertEqual(report["findings"], [
            dict(kind="missing_path", file=workflow, line=2, path="tests/test_missing.py"),
            dict(kind="missing_path", file=workflow, line=3, path="tools/missing.sh"),
        ])
        self.assertEqual(report["unchecked"], [
            dict(file=workflow, line=5, path="tests/test_*.py"),
            dict(file=workflow, line=6, path="tests/${{ matrix.module }}.py"),
        ])

    def test_nested_imports_and_schema_string(self):
        self.write("src/aql/core/__init__.py", "EXPORTED = 1\n")
        self.write("src/aql/core/working.py")
        self.write("tools/client.py", """def load():
    import aql.core.working
    from aql.core import working, EXPORTED
    try:
        if True:
            import aql.core.missing
    except ImportError:
        from aql.missing import fallback

schema = "aql.core.source-view.v1"
""")
        self.assertEqual(self.check(1)["findings"], [
            dict(kind="unresolved_import", file="tools/client.py", line=6,
                 module="aql.core.missing"),
            dict(kind="unresolved_import", file="tools/client.py", line=8, module="aql.missing"),
        ])

    def test_syntax_error_is_reported_and_scan_continues(self):
        self.write(".github/broken.py", "def broken(:\n")
        self.write(".github/later.py", "import aql.missing\n")
        self.assertEqual(self.check(1)["findings"], [
            dict(kind="syntax_error", file=".github/broken.py", line=1),
            dict(kind="unresolved_import", file=".github/later.py", line=1, module="aql.missing"),
        ])

    def test_clean_with_relative_import_and_unchecked_glob(self):
        self.write("src/aql/package/runner.py", "from ..core import working\n")
        self.write("src/aql/core/working.py")
        workflow = ".github/workflows/fixture.yml"
        self.write(workflow, "paths: ['src/**']\n")
        self.assertEqual(self.check(0), dict(findings=[], unchecked=[
            dict(file=workflow, line=1, path="src/**"),
        ]))
