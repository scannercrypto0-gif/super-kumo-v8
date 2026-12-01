"""Verify the committed inventory against the pinned Git tree."""
import csv
import hashlib
import subprocess
from pathlib import Path

BASELINE = "8418969e707891792018c3c1862653b9e5a6007c"


def git(*args):
    return subprocess.check_output(["git", *args])


def main():
    expected = {}
    for line in git("ls-tree", "-r", BASELINE, ".github/workflows").decode().splitlines():
        metadata, path = line.split("\t", 1)
        if Path(path).suffix in {".yml", ".yaml"}:
            expected[path] = metadata.split()[2]
    with Path(__file__).with_name("workflow-inventory.tsv").open(
        encoding="utf-8", newline=""
    ) as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    actual = {}
    for row in rows:
        path = row["workflow"]
        if path in actual:
            raise ValueError(f"Duplicate workflow: {path}")
        if row["baseline"] != BASELINE:
            raise ValueError(f"Unexpected baseline for {path}")
        actual[path] = row["git_blob_sha"]
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    wrong = sorted(path for path in expected.keys() & actual.keys() if expected[path] != actual[path])
    if missing or extra or wrong or len(rows) != 59:
        raise ValueError(f"{len(rows)} rows; missing={missing}, extra={extra}, wrong blobs={wrong}")
    for row in rows:
        digest = hashlib.sha256(git("cat-file", "blob", row["git_blob_sha"])).hexdigest()
        if digest != row["content_sha256"]:
            raise ValueError(f"Incorrect content hash: {row['workflow']}")
    print(f"{len(rows)}/{len(expected)} unique paths match Git blobs and SHA-256; no extra or missing rows")


if __name__ == "__main__":
    main()
