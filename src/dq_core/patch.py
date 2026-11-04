from __future__ import annotations

import datetime as dt
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .errors import fail
from .table import _to_arrow, canonical_cell
from .util import canonical_json, sha256_json


PATCH_SCHEMA_VERSION = 1
CANON_VERSION = "dq.cell.v1"
PATCH_FILE = "patch.parquet"
_HEADER_KEY = b"dq_patch_header"
_SHA_KEY = b"dq_patch_sha256"

NON_CELL_OPS = frozenset({
    "cast_type",
    "parse_datetime",
    "add_flag",
    "drop_duplicates",
    "drop_near_duplicates",
    "drop_rows",
    "drop_column",
})

ROW_SCHEMA = pa.schema([
    ("seq", pa.int64()),
    ("step_idx", pa.int32()),
    ("step_id", pa.string()),
    ("op", pa.string()),
    ("rid", pa.int64()),
    ("column", pa.string()),
    ("dtype", pa.string()),
    ("before_hash", pa.string()),
    ("after_is_null", pa.bool_()),
    ("after_repr", pa.string()),
    ("after_hash", pa.string()),
])


@dataclass(frozen=True)
class PatchArtifact:
    table: pa.Table
    header: dict[str, Any]
    sha256: str
    cell_count: int

    def with_metadata(self) -> pa.Table:
        metadata = {
            _HEADER_KEY: canonical_json(self.header).encode("utf-8"),
            _SHA_KEY: self.sha256.encode("ascii"),
        }
        return self.table.replace_schema_metadata(metadata)


def _dtypes(frame: pd.DataFrame) -> dict[str, str]:
    table = _to_arrow(frame)
    return {name: str(table.schema.field(name).type) for name in table.column_names}


def _same_cell(left: Any, right: Any) -> bool:
    left_null = canonical_cell(left) is None
    right_null = canonical_cell(right) is None
    if left_null or right_null:
        return left_null and right_null
    try:
        return bool(left == right)
    except (TypeError, ValueError):
        return False


def _cell_repr(value: Any, dtype: str) -> str | None:
    if canonical_cell(value) is None:
        return None
    if dtype in {"float", "double"}:
        return repr(float(value))
    if dtype.startswith("int") or dtype.startswith("uint"):
        return str(int(value))
    if dtype == "bool":
        return "true" if bool(value) else "false"
    if dtype.startswith("timestamp"):
        return pd.Timestamp(value).isoformat()
    if dtype.startswith("date") and hasattr(value, "isoformat"):
        return value.isoformat()
    if dtype.startswith("time") and hasattr(value, "isoformat"):
        return value.isoformat()
    return canonical_cell(value)


def cell_hash(value: Any, dtype: str) -> str:
    return sha256_json({
        "canon_version": CANON_VERSION,
        "dtype": dtype,
        "is_null": canonical_cell(value) is None,
        "repr": _cell_repr(value, dtype),
    })


def _column_value(index: pd.DataFrame, rid: int, column: str) -> Any:
    return index.at[rid, column]


def _step_columns(step: dict[str, Any]) -> list[str]:
    params = step.get("params") or {}
    if isinstance(params.get("columns"), list):
        return [str(column) for column in params["columns"]]
    if isinstance(params.get("column"), str):
        return [str(params["column"])]
    return []


class PatchCapture:
    """Collect per-step cell changes produced by the host, not by the model."""

    def __init__(self, plan_hash: str):
        self.plan_hash = plan_hash
        self.steps: list[dict[str, Any]] = []
        self.rows: list[dict[str, Any]] = []
        self._seq = 0

    def add(self, step_idx: int, step: dict[str, Any], before: pd.DataFrame, after: pd.DataFrame, replay_mode: str = "recompute") -> None:
        before_index = before.set_index("_rid", drop=False)
        after_index = after.set_index("_rid", drop=False)
        before_rids = set(before_index.index.tolist())
        after_rids = set(after_index.index.tolist())
        before_columns = [str(column) for column in before.columns if column != "_rid"]
        after_columns = [str(column) for column in after.columns if column != "_rid"]
        removed_rows = len(before_rids - after_rids)
        added_rows = len(after_rids - before_rids)
        removed_columns = sorted(set(before_columns) - set(after_columns))
        added_columns = sorted(set(after_columns) - set(before_columns))
        skipped: list[dict[str, Any]] = []
        step_rows: list[dict[str, Any]] = []

        cell_only = not (removed_rows or added_rows or removed_columns or added_columns)
        if cell_only:
            before_types = _dtypes(before)
            after_types = _dtypes(after)
            common_columns = sorted(set(before_columns) & set(after_columns))
            for column in common_columns:
                if before_types.get(column) != after_types.get(column):
                    skipped.append({
                        "column": column,
                        "reason": "dtype_changed",
                        "before": before_types.get(column),
                        "after": after_types.get(column),
                    })
                    continue
                dtype = before_types[column]
                for rid in sorted(before_rids & after_rids):
                    left = _column_value(before_index, rid, column)
                    right = _column_value(after_index, rid, column)
                    if _same_cell(left, right):
                        continue
                    before_hash = cell_hash(left, dtype)
                    after_hash = cell_hash(right, dtype)
                    if before_hash == after_hash:
                        fail("patch_ambiguous_value", "two different values produced the same canonical hash", column=column, rid=int(rid))
                    step_rows.append({
                        "seq": self._seq,
                        "step_idx": int(step_idx),
                        "step_id": str(step["step_id"]),
                        "op": str(step["op"]),
                        "rid": int(rid),
                        "column": column,
                        "dtype": dtype,
                        "before_hash": before_hash,
                        "after_is_null": canonical_cell(right) is None,
                        "after_repr": _cell_repr(right, dtype),
                        "after_hash": after_hash,
                    })
                    self._seq += 1

        if replay_mode == "patch":
            if not cell_only or skipped:
                fail(
                    "patch_mode_requires_cell_only",
                    "a patch-replayed step must keep the row set, column set and dtypes unchanged",
                    step_id=step["step_id"],
                    op=step["op"],
                    removed_rows=removed_rows,
                    added_rows=added_rows,
                    removed_columns=removed_columns,
                    added_columns=added_columns,
                    skipped_columns=skipped,
                )
            if not step_rows:
                fail("patch_mode_requires_changes", "a patch-replayed step must write at least one cell", step_id=step["step_id"])

        self.steps.append({
            "step_idx": int(step_idx),
            "step_id": str(step["step_id"]),
            "op": str(step["op"]),
            "step_hash": sha256_json(step),
            "replay_mode": replay_mode,
            "cell_count": len(step_rows),
            "rows_removed": removed_rows,
            "rows_added": added_rows,
            "columns_removed": removed_columns,
            "columns_added": added_columns,
            "skipped_columns": skipped,
        })
        self.rows.extend(step_rows)

    def finalize(self, base_version: str, base_data_sha256: str, result_data_sha256: str) -> PatchArtifact:
        header = {
            "patch_schema_version": PATCH_SCHEMA_VERSION,
            "canon_version": CANON_VERSION,
            "base_version": base_version,
            "base_data_sha256": base_data_sha256,
            "plan_hash": self.plan_hash,
            "result_data_sha256": result_data_sha256,
            "cell_count": len(self.rows),
            "steps": list(self.steps),
        }
        rows = list(self.rows)
        table = pa.Table.from_pylist(rows, schema=ROW_SCHEMA)
        sha256 = patch_logical_sha256(header, rows)
        return PatchArtifact(table=table, header=header, sha256=sha256, cell_count=len(rows))


def patch_logical_sha256(header: dict[str, Any], rows: Iterable[dict[str, Any]]) -> str:
    return sha256_json({"header": header, "rows": list(rows)})


def write_patch(path: Path, artifact: PatchArtifact) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        pq.write_table(artifact.with_metadata(), temp, compression="zstd")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def read_patch(path: Path) -> PatchArtifact:
    try:
        table = pq.read_table(path)
    except (OSError, pa.ArrowException, ValueError) as error:
        fail("patch_unreadable", "patch file cannot be read", path=str(path), error=str(error)[:200])
    return _artifact_from_table(table, source=str(path))


def read_patch_bytes(payload: bytes) -> PatchArtifact:
    try:
        table = pq.read_table(pa.BufferReader(payload))
    except (pa.ArrowException, ValueError) as error:
        fail("patch_unreadable", "patch bytes cannot be read", error=str(error)[:200])
    return _artifact_from_table(table, source="<bytes>")


def _artifact_from_table(table: pa.Table, source: str) -> PatchArtifact:
    metadata = table.schema.metadata or {}
    raw_header = metadata.get(_HEADER_KEY)
    raw_sha = metadata.get(_SHA_KEY)
    if not raw_header or not raw_sha:
        fail("patch_unreadable", "patch file has no dq patch metadata", source=source)
    try:
        header = json.loads(raw_header.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        fail("patch_unreadable", "patch header is not valid JSON", source=source, error=str(error)[:200])
    if not isinstance(header, dict):
        fail("patch_unreadable", "patch header must be an object", source=source)
    rows = table.to_pylist()
    expected = patch_logical_sha256(header, rows)
    try:
        recorded = raw_sha.decode("ascii")
    except UnicodeDecodeError:
        fail("patch_unreadable", "patch hash metadata is not ASCII", source=source)
    if recorded != expected:
        fail("patch_hash_mismatch", "patch content does not match its logical hash", source=source)
    if header.get("cell_count") != len(rows):
        fail("patch_hash_mismatch", "patch header cell count differs from the file", source=source)
    return PatchArtifact(table=table, header=header, sha256=expected, cell_count=len(rows))


def _decode_after(row: dict[str, Any]) -> Any:
    dtype = str(row["dtype"])
    if row["after_is_null"]:
        if dtype in {"float", "double"}:
            return float("nan")
        if dtype.startswith("timestamp") or dtype.startswith("date") or dtype.startswith("time"):
            return pd.NaT
        return None
    text = row["after_repr"]
    if text is None:
        fail("patch_corrupt", "a non-null patch row has no value", column=row.get("column"), rid=row.get("rid"))
    if dtype.startswith("int") or dtype.startswith("uint"):
        return int(text)
    if dtype in {"float", "double"}:
        return float(text)
    if dtype == "bool":
        return text == "true"
    if dtype.startswith("timestamp"):
        return pd.Timestamp(text)
    if dtype.startswith("date"):
        return dt.date.fromisoformat(text)
    if dtype.startswith("time"):
        return dt.time.fromisoformat(text)
    return str(text)


def _changed_cell_count(before: pd.DataFrame, after: pd.DataFrame, columns: list[str]) -> int:
    before_index = before.set_index("_rid", drop=False)
    after_index = after.set_index("_rid", drop=False)
    before_rids = set(before_index.index.tolist())
    after_rids = set(after_index.index.tolist())
    if before_rids != after_rids:
        fail("patch_step_not_cell_only", "patch application changed the row set")
    changed = 0
    for column in columns:
        for rid in before_rids:
            left = _column_value(before_index, rid, column)
            right = _column_value(after_index, rid, column)
            if not _same_cell(left, right):
                changed += 1
    return changed


def apply_step_patch(frame: pd.DataFrame, step: dict[str, Any], rows: list[dict[str, Any]], step_idx: int, expected_cell_count: int | None = None) -> pd.DataFrame:
    if step["op"] in NON_CELL_OPS:
        fail("patch_step_not_cell_only", "this operation cannot be replayed from a cell patch", op=step["op"], step_id=step["step_id"])
    if not rows:
        fail("patch_step_missing", "a patch-replayed step has no cells", step_id=step["step_id"])
    if expected_cell_count is not None and int(expected_cell_count) != len(rows):
        fail("patch_incomplete", "the patch has fewer or more cells than the step metadata", step_id=step["step_id"], patched=len(rows), expected=int(expected_cell_count))
    from .ops import scope_mask

    before = frame.copy(deep=True)
    mask = scope_mask(frame, step["scope"])
    allowed_rids = {int(value) for value in frame.loc[mask, "_rid"].tolist()}
    allowed_columns = set(_step_columns(step))
    if not allowed_columns:
        fail("patch_step_not_cell_only", "this operation has no cell target columns", op=step["op"], step_id=step["step_id"])

    dtypes = _dtypes(frame)
    seen: set[tuple[int, str]] = set()
    for row in rows:
        if int(row["step_idx"]) != int(step_idx) or row["step_id"] != step["step_id"] or row["op"] != step["op"]:
            fail("patch_step_mismatch", "patch row does not belong to this plan step", step_id=step["step_id"])
        rid = int(row["rid"])
        column = str(row["column"])
        key = (rid, column)
        if key in seen:
            fail("patch_duplicate_cell", "the same cell appears twice in one step", rid=rid, column=column)
        seen.add(key)
        if rid not in allowed_rids:
            fail("patch_outside_target", "patch row is outside the frozen step scope", rid=rid, column=column)
        if column not in allowed_columns:
            fail("patch_outside_target", "patch row is outside the step column target", rid=rid, column=column)
        dtype = str(row["dtype"])
        if dtypes.get(column) != dtype:
            fail("patch_dtype_mismatch", "patch dtype differs from the current table", column=column, expected=dtype, actual=dtypes.get(column))
        positions = frame.index[frame["_rid"] == rid]
        if len(positions) != 1:
            fail("patch_missing_rid", "patch row references a missing or duplicate row", rid=rid)
        current = frame.at[positions[0], column]
        if cell_hash(current, dtype) != row["before_hash"]:
            fail("patch_before_mismatch", "the current cell does not match the approved before value", rid=rid, column=column)
        after_value = _decode_after(row)
        if cell_hash(after_value, dtype) != row["after_hash"]:
            fail("patch_after_mismatch", "the decoded after value does not match the approved hash", rid=rid, column=column)
        if row["before_hash"] == row["after_hash"]:
            fail("patch_no_effect", "a patch row must change the cell", rid=rid, column=column)
        frame.at[positions[0], column] = after_value

    for column in sorted({str(row["column"]) for row in rows}):
        if _dtypes(frame).get(column) != dtypes.get(column):
            fail("patch_dtype_changed", "applying the patch changed the column dtype", column=column)

    changed = _changed_cell_count(before, frame, sorted(allowed_columns))
    if changed != len(rows):
        fail("patch_incomplete", "the patch does not describe every changed cell in the step", step_id=step["step_id"], changed=changed, patched=len(rows))
    return frame