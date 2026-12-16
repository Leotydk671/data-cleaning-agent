#!/usr/bin/env python3
"""Fail closed when a repository tries to track oracle or oversized data."""

from __future__ import annotations

import json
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
COURSE_DATA_MANIFEST = Path("course-submission/tracked-data.json")
COURSE_DATA_MAX_BYTES = 6_000_000
COURSE_DATA_PREFIXES = ("evaluation-data/data/", "course-submission/")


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

    course_data = (
        json.loads(COURSE_DATA_MANIFEST.read_text(encoding="utf-8"))
        if COURSE_DATA_MANIFEST.is_file()
        else {}
    )
    for raw in tracked_files():
        path = Path(raw)
        parts = {part.lower() for part in path.parts}
        forbidden = sorted(parts & FORBIDDEN_PARTS)
        if forbidden:
            errors.append(f"forbidden path segment {forbidden}: {raw}")

        suffix = path.suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES:
            errors.append(f"forbidden encrypted/secret suffix {suffix}: {raw}")
        path_key = path.as_posix()
        size_limit = MAX_BYTES
        if path_key in course_data and path_key.startswith(COURSE_DATA_PREFIXES):
            declared_size = course_data[path_key]
            if type(declared_size) is not int or not 0 < declared_size <= COURSE_DATA_MAX_BYTES:
                errors.append(f"invalid course data size limit: {raw}")
            else:
                size_limit = declared_size
        elif suffix in DATA_SUFFIXES and not path_key.startswith(ALLOWED_DATA_PREFIX):
            errors.append(f"tracked data file outside fixtures or the course manifest: {raw}")
        if path.is_file() and path.stat().st_size > size_limit:
            errors.append(f"file larger than {size_limit} bytes: {raw}")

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
