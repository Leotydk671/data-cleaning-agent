#!/usr/bin/env python3
"""Fail closed when a repository tries to track oracle or oversized data."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

FORBIDDEN_PARTS = {
    "oracle",
    "gold",
    "answers",
    "expected",
    "private",
}
FORBIDDEN_SUFFIXES = {
    ".age",
    ".gpg",
    ".oracle",
}
DATA_SUFFIXES = {
    ".csv",
    ".parquet",
}
ALLOWED_DATA_PREFIX = "tests/fixtures/"
MAX_BYTES = 1_000_000


def git_lines(*args: str) -> list[str]:
    result = subprocess.run(
        ["git", *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line]


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [item for item in result.stdout.split("\0") if item]


def main() -> int:
    errors: list[str] = []

    for raw in tracked_files():
        path = Path(raw)
        parts = {part.lower() for part in path.parts}
        forbidden = sorted(parts & FORBIDDEN_PARTS)
        if forbidden:
            errors.append(f"forbidden path segment {forbidden}: {raw}")

        suffix = path.suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES:
            errors.append(f"forbidden encrypted/secret suffix {suffix}: {raw}")
        if suffix in DATA_SUFFIXES and not path.as_posix().startswith(ALLOWED_DATA_PREFIX):
            errors.append(f"tracked data file outside fixtures: {raw}")

        if path.is_file() and path.stat().st_size > MAX_BYTES:
            errors.append(f"file larger than {MAX_BYTES} bytes: {raw}")

    roots = git_lines("rev-list", "--max-parents=0", "HEAD")
    if len(roots) > 1:
        errors.append(
            "multiple root commits detected; oracle may have been merged into history: "
            + ", ".join(roots)
        )

    if errors:
        print("repository policy failed:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print("repository policy ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
