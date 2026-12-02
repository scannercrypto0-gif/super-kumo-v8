"""Report static checkout findings. Run with python -B tools/check_repository.py."""

import argparse
import ast
import json
import re
from pathlib import Path

# Keep expressions with their path prefix/suffix so neither is checked alone.
TOKEN = re.compile(r"""(?:\$\{\{.*?\}\}|\$\{[^}]+\}|[^\s'",;|&(){}=])+""")
DISCOVERY = (
    re.compile(r"""\bunittest\s+discover\s+.*?-s\s+(['"]?)([\w./-]+)\1\s+-p\s+['"]?([^\s'"]+)"""),
    re.compile(r"""\.discover\(\s*(['"])([\w./-]+)\1\s*,\s*pattern\s*=\s*['"]([^'"]+)"""),
)
PATH_ROOTS = ("tests/", ".github/tests/", "tools/")


def workflow_references(line):
    if line.lstrip().startswith("#"):
        return
    discovery = {match.start(3): match[2] for pattern in DISCOVERY
                 for match in pattern.finditer(line)}
    for match in TOKEN.finditer(line):
        token = match.group()
        if token.startswith("#"):
            break
        if "${{" in token:
            yield "unchecked", token
            continue
        path = token.lstrip("!").removeprefix("./")
        if path.startswith(("/", "~")) or "://" in path or re.match(r"^[A-Za-z]:", path):
            continue
        if match.start() in discovery:
            path = f"{discovery[match.start()]}/{path}"
        is_glob = any(char in path for char in "*?[")
        if not (path.startswith(PATH_ROOTS) or path.endswith((".py", ".sh"))
                or (is_glob and "/" in path)):
            continue
        if is_glob or "$" in path or ".." in Path(path).parts:
            yield "unchecked", token
        else:
            yield "path", path


def module_exists(root, name):
    parts = name.split(".")
    parent = root / "src"
    for part in parts[:-1]:
        parent /= part
        if not parent.is_dir():
            return False
    return (parent / parts[-1]).is_dir() or (parent / (parts[-1] + ".py")).is_file()


def aql_imports(tree, relative):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                if relative.parts[:2] != ("src", "aql"):
                    continue
                package = relative.parts[1:-1]
                if node.level > len(package):
                    yield node.lineno, "." * node.level + module
                    continue
                base = ".".join(package[:len(package) - node.level + 1])
                module = f"{base}.{module}" if module else base
            # The source module is required. Imported members can be attributes,
            # re-exports or child modules, so an absent child file is ambiguous.
            names = [module]
        else:
            continue
        for name in names:
            if name == "aql" or name.startswith("aql."):
                yield node.lineno, name


def inspect(root):
    findings = []
    unchecked = []
    for workflow in sorted((root / ".github/workflows").glob("*.yml")):
        file = workflow.relative_to(root).as_posix()
        try:
            lines = workflow.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            findings.append(dict(kind="read_error", file=file, line=None))
            continue
        for line, source in enumerate(lines, 1):
            for kind, path in workflow_references(source):
                entry = dict(file=file, line=line, path=path)
                if kind == "unchecked":
                    unchecked.append(entry)
                elif not (root / path).exists():
                    findings.append(dict(kind="missing_path", **entry))

    for directory in ("src", "tests", "tools", ".github"):
        for source in sorted((root / directory).rglob("*.py")):
            relative = source.relative_to(root)
            file = relative.as_posix()
            try:
                tree = ast.parse(source.read_bytes(), filename=file)
            except SyntaxError as exc:
                findings.append(dict(kind="syntax_error", file=file, line=exc.lineno))
                continue
            except (OSError, UnicodeError):
                findings.append(dict(kind="read_error", file=file, line=None))
                continue
            for line, name in aql_imports(tree, relative):
                if not module_exists(root, name):
                    findings.append(dict(kind="unresolved_import", file=file, line=line, module=name))
    findings.sort(key=lambda entry: (entry["file"], entry["line"] or 0))
    return dict(findings=findings, unchecked=unchecked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    report = inspect(parser.parse_args().root)
    print(json.dumps(report, indent=2))
    return int(bool(report["findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
