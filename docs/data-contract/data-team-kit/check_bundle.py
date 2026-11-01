#!/usr/bin/env python3
"""Validate a public data bundle without importing the agent code."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

REQUIRED_MANIFEST_KEYS = {
    "schema_version",
    "dataset_id",
    "data_version",
    "created_at",
    "format",
    "task",
    "files",
    "columns",
}
ALLOWED_FORMATS = {"csv", "parquet"}
ALLOWED_TASKS = {
    "unspecified",
    "whole_table_cleaning",
    "rule_generalization",
    "classification",
    "clustering",
}
ALLOWED_SPLITS = {"train", "validation", "test", "none", ""}
FORBIDDEN_COLUMN_PARTS = {
    "oracle",
    "gold",
    "answer",
    "answers",
    "expected",
    "noise_log",
    "canary",
    "seed",
}
WARN_COLUMN_PARTS = {"clean", "original", "ground_truth"}
FORBIDDEN_NAME_PARTS = {
    "oracle",
    "gold",
    "answer",
    "answers",
    "expected",
    "noise_log",
    "canary",
    "seed",
    "private",
    "clean",
    "original",
    "ground_truth",
}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def normalized(value: str) -> str:
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def check_header(header: list[str], errors: list[str], warnings: list[str]) -> None:
    if not header:
        errors.append("CSV has an empty header")
        return
    seen: set[str] = set()
    for index, name in enumerate(header, start=1):
        key = normalized(name)
        if not key:
            errors.append(f"CSV column {index} has an empty name")
            continue
        if key in seen:
            errors.append(f"duplicate CSV column name: {name!r}")
        seen.add(key)
        if any(char in name for char in "\r\n\t"):
            errors.append(f"CSV column {index} contains whitespace control characters: {name!r}")
        if any(token in key for token in FORBIDDEN_COLUMN_PARTS):
            errors.append(f"forbidden answer-like column in public bundle: {name!r}")
        if any(token in key for token in WARN_COLUMN_PARTS):
            warnings.append(f"suspicious answer-like column in public bundle: {name!r}")


def check_csv(
    path: Path,
    primary_key: str | None,
    split_column: str | None,
    manifest_columns: set[str],
    errors: list[str],
    warnings: list[str],
) -> int:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            try:
                header = next(reader)
            except StopIteration:
                errors.append(f"CSV is empty: {path}")
                return 0
            check_header(header, errors, warnings)
            header_norm = [normalized(name) for name in header]
            header_set = set(header_norm)
            missing = sorted(manifest_columns - header_set)
            extra = sorted(header_set - manifest_columns)
            if missing:
                errors.append(f"manifest columns missing from CSV: {missing}")
            if extra:
                warnings.append(f"CSV columns not declared in manifest: {extra}")

            rid_index = header_norm.index("_rid") if "_rid" in header_norm else None
            primary_norm = normalized(primary_key) if primary_key else None
            split_norm = normalized(split_column) if split_column else None
            split_index = header_norm.index(split_norm) if split_norm and split_norm in header_norm else None
            if primary_norm and primary_norm not in header_norm:
                errors.append(f"primary_key {primary_key!r} is not a CSV column")
            if split_norm and split_index is None:
                errors.append(f"split_column {split_column!r} is not a CSV column")

            row_count = 0
            rids: set[str] = set()
            duplicate_reports = 0
            for line_number, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    errors.append(
                        f"CSV row {line_number} has {len(row)} fields; expected {len(header)}"
                    )
                    if len(errors) > 50:
                        break
                    continue
                row_count += 1
                if rid_index is not None:
                    rid = row[rid_index].strip()
                    if not rid:
                        errors.append(f"CSV row {line_number} has empty _rid")
                    elif rid in rids:
                        duplicate_reports += 1
                        if duplicate_reports <= 10:
                            errors.append(f"duplicate _rid {rid!r} at CSV row {line_number}")
                    else:
                        rids.add(rid)
                if split_index is not None:
                    value = row[split_index].strip().lower()
                    if value not in ALLOWED_SPLITS:
                        errors.append(
                            f"CSV row {line_number} has invalid _split value {value!r}"
                        )
                if len(errors) > 100:
                    break
    except UnicodeDecodeError as exc:
        errors.append(f"CSV is not valid UTF-8: {path}: {exc}")
        return 0
    except OSError as exc:
        errors.append(f"cannot read CSV {path}: {exc}")
        return 0

    if duplicate_reports > 10:
        errors.append(f"{duplicate_reports} duplicate _rid values found; only first 10 shown")
    if row_count == 0:
        errors.append(f"CSV has a header but no data rows: {path}")
    return row_count


def check_parquet(
    path: Path,
    primary_key: str | None,
    split_column: str | None,
    manifest_columns: set[str],
    errors: list[str],
    warnings: list[str],
) -> int:
    try:
        import pyarrow.parquet as pq  # type: ignore
    except ImportError:
        warnings.append("pyarrow is not installed; parquet content checks skipped")
        return 0

    try:
        table = pq.read_table(path)
    except Exception as exc:  # pragma: no cover - depends on external file
        errors.append(f"cannot read parquet {path}: {exc}")
        return 0

    names = [str(name) for name in table.column_names]
    check_header(names, errors, warnings)
    names_norm = [normalized(name) for name in names]
    name_set = set(names_norm)
    missing = sorted(manifest_columns - name_set)
    extra = sorted(name_set - manifest_columns)
    if missing:
        errors.append(f"manifest columns missing from parquet: {missing}")
    if extra:
        warnings.append(f"parquet columns not declared in manifest: {extra}")

    primary_norm = normalized(primary_key) if primary_key else None
    split_norm = normalized(split_column) if split_column else None
    if primary_norm and primary_norm not in names_norm:
        errors.append(f"primary_key {primary_key!r} is not a parquet column")
    if split_norm and split_norm not in names_norm:
        errors.append(f"split_column {split_column!r} is not a parquet column")

    if "_rid" in names_norm:
        values = table.column("_rid").to_pylist()
        seen: set[str] = set()
        duplicates = 0
        for value in values:
            rid = str(value).strip() if value is not None else ""
            if not rid:
                errors.append("parquet contains an empty _rid")
                continue
            if rid in seen:
                duplicates += 1
                if duplicates <= 10:
                    errors.append(f"duplicate _rid in parquet: {rid!r}")
            else:
                seen.add(rid)
        if duplicates > 10:
            errors.append(f"{duplicates} duplicate _rid values in parquet; only first 10 shown")

    if split_column and split_column in names_norm:
        values = table.column(split_column).to_pylist()
        for value in values:
            text = "" if value is None else str(value).strip().lower()
            if text not in ALLOWED_SPLITS:
                errors.append(f"invalid {split_column} value in parquet: {text!r}")
                break

    if table.num_rows == 0:
        errors.append(f"parquet has no rows: {path}")
    return int(table.num_rows)


def check_manifest(manifest: dict[str, Any], root: Path, max_bytes: int) -> tuple[list[str], list[str], int, int]:
    errors: list[str] = []
    warnings: list[str] = []
    missing = sorted(REQUIRED_MANIFEST_KEYS - set(manifest))
    if missing:
        errors.append(f"manifest missing required keys: {missing}")

    for key in manifest:
        if any(token in normalized(str(key)) for token in FORBIDDEN_COLUMN_PARTS):
            errors.append(f"manifest key looks like an answer field: {key!r}")

    for candidate in sorted(root.rglob("*")):
        if candidate.is_symlink():
            errors.append(f"bundle contains a symlink: {candidate.relative_to(root).as_posix()}")
            continue
        if not candidate.is_file():
            continue
        relative_name = candidate.relative_to(root).as_posix()
        if any(token in normalized(relative_name) for token in FORBIDDEN_NAME_PARTS):
            errors.append(f"forbidden file or directory in public bundle: {relative_name!r}")

    for key in ("dataset_id", "data_version", "created_at", "task"):
        value = manifest.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"manifest {key!r} must be a non-empty string")
    for key in ("dataset_id", "data_version"):
        value = manifest.get(key)
        if isinstance(value, str) and value and not SAFE_ID.match(value):
            warnings.append(f"{key} {value!r} is not lowercase ASCII; prefer dq-001/v0.1.0 style")

    fmt = manifest.get("format")
    if fmt not in ALLOWED_FORMATS:
        errors.append(f"manifest format must be one of {sorted(ALLOWED_FORMATS)}")
    task = manifest.get("task")
    if task not in ALLOWED_TASKS:
        warnings.append(f"unknown task value {task!r}; use 'unspecified' until task definition is fixed")

    primary_key = manifest.get("primary_key")
    if primary_key is not None and not isinstance(primary_key, str):
        errors.append("primary_key must be a string or null")
    split_column = manifest.get("split_column")
    if split_column is not None and not isinstance(split_column, str):
        errors.append("split_column must be a string or null")

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        errors.append("manifest files must be a non-empty list")
        files = []

    columns = manifest.get("columns")
    manifest_columns: set[str] = set()
    if not isinstance(columns, list) or not columns:
        errors.append("manifest columns must be a non-empty list")
    else:
        for index, column in enumerate(columns, start=1):
            if not isinstance(column, dict) or not isinstance(column.get("name"), str):
                errors.append(f"manifest columns[{index}] must have a string name")
                continue
            key = normalized(column["name"])
            if key in manifest_columns:
                errors.append(f"duplicate manifest column name: {column['name']!r}")
            manifest_columns.add(key)

    data_files = 0
    data_suffixes: set[str] = set()
    total_rows = 0
    total_bytes = 0
    listed_paths: set[str] = set()
    for item in files:
        if not isinstance(item, dict):
            errors.append("manifest files entries must be objects")
            continue
        relative = item.get("path")
        if not isinstance(relative, str) or not relative:
            errors.append("manifest file entry missing path")
            continue
        rel_path = Path(relative)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            errors.append(f"unsafe manifest path: {relative!r}")
            continue
        if relative in listed_paths:
            errors.append(f"duplicate manifest path: {relative!r}")
            continue
        listed_paths.add(relative)
        target = (root / rel_path).resolve()
        if not is_within(root.resolve(), target):
            errors.append(f"manifest path escapes bundle: {relative!r}")
            continue
        if target.is_symlink():
            errors.append(f"manifest path is a symlink: {relative!r}")
            continue
        if not target.is_file():
            errors.append(f"manifest file missing: {relative!r}")
            continue
        size = target.stat().st_size
        total_bytes += size
        if size > max_bytes:
            errors.append(f"file exceeds {max_bytes // (1024 * 1024)} MB: {relative!r}")
        expected_bytes = item.get("bytes")
        if not isinstance(expected_bytes, int) or expected_bytes != size:
            errors.append(f"byte count mismatch for {relative!r}: manifest={expected_bytes}, actual={size}")
        expected_hash = item.get("sha256")
        if not isinstance(expected_hash, str) or not HEX64.match(expected_hash.lower()):
            errors.append(f"invalid sha256 for {relative!r}")
        elif sha256_file(target) != expected_hash.lower():
            errors.append(f"sha256 mismatch for {relative!r}")
        suffix = target.suffix.lower()
        if suffix in {".csv", ".parquet"}:
            data_files += 1
            data_suffixes.add(suffix)
            if suffix == ".csv":
                total_rows += check_csv(
                    target,
                    str(primary_key) if primary_key else None,
                    str(split_column) if split_column else None,
                    manifest_columns,
                    errors,
                    warnings,
                )
            else:
                total_rows += check_parquet(
                    target,
                    str(primary_key) if primary_key else None,
                    str(split_column) if split_column else None,
                    manifest_columns,
                    errors,
                    warnings,
                )
        elif relative != "task.md":
            warnings.append(f"non-data file listed in manifest: {relative!r}")

        name_key = normalized(relative)
        if any(token in name_key for token in FORBIDDEN_NAME_PARTS):
            errors.append(f"forbidden name in public bundle: {relative!r}")

    if data_files == 0:
        errors.append("public bundle has no CSV or parquet data file")
    if data_suffixes and len(data_suffixes) > 1:
        errors.append(f"public bundle mixes data formats: {sorted(data_suffixes)}")
    if data_suffixes and fmt in ALLOWED_FORMATS:
        expected_suffix = "." + str(fmt)
        if data_suffixes != {expected_suffix}:
            errors.append(
                f"manifest format {fmt!r} does not match data file suffix {sorted(data_suffixes)}"
            )
    if not (root / "task.md").is_file():
        errors.append("public bundle is missing task.md")

    return errors, warnings, total_rows, total_bytes


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a public data bundle.")
    parser.add_argument("--bundle", required=True, type=Path, help="public bundle directory")
    parser.add_argument("--max-file-mb", type=int, default=50, help="maximum file size in MB")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args()

    root = args.bundle.resolve()
    errors: list[str] = []
    warnings: list[str] = []
    rows = 0
    total_bytes = 0
    manifest_path = root / "manifest.public.json"
    if not root.is_dir():
        errors.append(f"bundle directory not found: {root}")
    elif not manifest_path.is_file():
        errors.append(f"manifest not found: {manifest_path}")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"cannot read manifest: {exc}")
            manifest = None
        if isinstance(manifest, dict):
            manifest_errors, warnings, rows, total_bytes = check_manifest(
                manifest, root, args.max_file_mb * 1024 * 1024
            )
            errors.extend(manifest_errors)
        elif manifest is not None:
            errors.append("manifest root must be a JSON object")

    if args.json:
        print(
            json.dumps(
                {
                    "ok": not errors,
                    "bundle": str(root),
                    "rows": rows,
                    "bytes": total_bytes,
                    "errors": errors,
                    "warnings": warnings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for warning in warnings:
            print(f"WARN: {warning}", file=sys.stderr)
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        if errors:
            print("PUBLIC BUNDLE FAILED", file=sys.stderr)
        else:
            print("PUBLIC BUNDLE OK")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())