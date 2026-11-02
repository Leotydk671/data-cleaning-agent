from __future__ import annotations

import datetime as dt
import decimal
import io
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .errors import fail
from .util import canonical_json, safe_text, sha256_bytes


RESERVED_COLUMNS = {"_rid"}


def _validate_header_name(name: str) -> None:
    if len(name) > 256:
        fail("invalid_header", "column name is too long", column=name[:80])
    for character in name:
        if unicodedata.category(character) in {"Cc", "Cf", "Cs"}:
            fail("invalid_header", "column name contains a control or format character", column=repr(name)[:120])
        if unicodedata.bidirectional(character) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}:
            fail("invalid_header", "column name contains a bidirectional control character", column=repr(name)[:120])


@dataclass
class DataState:
    frame: pd.DataFrame
    schema: dict[str, str]

    @property
    def row_count(self) -> int:
        return int(len(self.frame))

    @property
    def columns(self) -> list[str]:
        return [str(column) for column in self.frame.columns]


def _to_arrow(frame: pd.DataFrame) -> pa.Table:
    if "_rid" not in frame.columns:
        fail("missing_rid", "table has no stable _rid column")
    if frame["_rid"].isna().any() or frame["_rid"].duplicated().any():
        fail("invalid_rid", "_rid must be present and unique")
    ordered = frame.sort_values("_rid").reset_index(drop=True)
    try:
        table = pa.Table.from_pandas(ordered, preserve_index=False, safe=True)
    except pa.ArrowException as error:
        fail("mixed_or_unsupported_column_type", "table contains values that cannot be stored in one column type", error=str(error))
    return table.replace_schema_metadata(None)


def table_hash(frame: pd.DataFrame) -> str:
    table = _to_arrow(frame)
    digest = __import__("hashlib").sha256()
    digest.update(canonical_json(str(table.schema)).encode("utf-8"))
    for batch in table.to_batches(max_chunksize=5000):
        digest.update(canonical_json(batch.to_pylist()).encode("utf-8"))
    return digest.hexdigest()


def write_parquet(frame: pd.DataFrame, path: Path) -> None:
    table = _to_arrow(frame)
    pq.write_table(table, path, compression="zstd")


def read_parquet(path: Path) -> pd.DataFrame:
    table = pq.read_table(path)
    return table.to_pandas()


def from_csv(path: Path) -> DataState:
    import csv

    rows: list[dict[str, str]] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            try:
                header = next(reader)
            except StopIteration:
                fail("empty_csv", "CSV has no header")
            for row_number, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    fail("malformed_csv_row", "CSV row has a different number of fields", row_number=row_number, expected=len(header), actual=len(row))
                rows.append(dict(zip(header, row, strict=True)))
    except UnicodeDecodeError as error:
        fail("unsupported_encoding", "CSV must be UTF-8", error=str(error))
    if not header or any(not name for name in header):
        fail("invalid_header", "CSV header contains an empty column")
    for name in header:
        _validate_header_name(name)
    if len(set(header)) != len(header):
        fail("invalid_header", "CSV header contains duplicate columns")
    reserved = RESERVED_COLUMNS.intersection(header)
    if reserved:
        fail("reserved_column", "input uses a reserved internal column", columns=sorted(reserved))

    if not rows:
        fail("empty_csv", "CSV has no data rows")
    frame = pd.DataFrame(rows, columns=header, dtype=object)
    frame.insert(0, "_rid", pd.Series(range(1, len(frame) + 1), dtype="int64"))
    return DataState(frame=frame, schema={name: "string" for name in header})


def canonical_cell(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, decimal.Decimal):
        return format(value, "f")
    if isinstance(value, (dt.datetime, dt.date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def display_cell(value: Any) -> str:
    if value is None or pd.isna(value):
        return "<null>"
    if value == "":
        return "<empty>"
    return safe_text(canonical_cell(value), limit=120)


def typed_cell(value: Any, limit: int = 200) -> dict[str, Any]:
    """Describe one cell without terminal escaping; the UI owns presentation."""
    if value is None or pd.isna(value):
        return {"type": "null", "text": None, "trunc": False}
    if isinstance(value, bool):
        return {"type": "bool", "text": "true" if value else "false", "trunc": False}
    if isinstance(value, (int, float, decimal.Decimal)) and not isinstance(value, bool):
        rendered = canonical_cell(value) or ""
        return {"type": "number", "text": rendered, "trunc": False}
    if isinstance(value, (dt.datetime, dt.date, pd.Timestamp)):
        rendered = canonical_cell(value) or ""
        return {"type": "datetime", "text": rendered, "trunc": False}
    rendered = str(value)
    truncated = len(rendered) > limit
    if truncated:
        rendered = rendered[:limit]
    return {"type": "string", "text": rendered, "trunc": truncated}


def diff_frames(before: pd.DataFrame, after: pd.DataFrame, max_records: int = 20_000) -> tuple[pa.Table, dict[str, Any]]:
    before_index = before.set_index("_rid", drop=False)
    after_index = after.set_index("_rid", drop=False)
    before_rids = set(before_index.index.tolist())
    after_rids = set(after_index.index.tolist())
    removed = sorted(before_rids - after_rids)
    added = sorted(after_rids - before_rids)
    common = sorted(before_rids & after_rids)
    before_columns = [column for column in before.columns if column != "_rid"]
    after_columns = [column for column in after.columns if column != "_rid"]
    removed_columns = sorted(set(before_columns) - set(after_columns))
    added_columns = sorted(set(after_columns) - set(before_columns))

    records: list[dict[str, Any]] = []
    typed_sample: list[dict[str, Any]] = []

    def remember_typed(kind: str, rid: Any, column: Any, before_value: Any, after_value: Any) -> None:
        if len(typed_sample) >= 7:
            return
        typed_sample.append({
            "kind": kind,
            "rid": int(rid) if isinstance(rid, int) else None,
            "column": column,
            "before_typed": typed_cell(before_value),
            "after_typed": typed_cell(after_value),
        })

    for rid in removed[:max_records]:
        records.append({"kind": "row_removed", "rid": rid, "column": None, "before": "<row>", "after": None})
        remember_typed("row_removed", rid, None, "<row>", None)
    for rid in added[:max_records]:
        records.append({"kind": "row_added", "rid": rid, "column": None, "before": None, "after": "<row>"})
        remember_typed("row_added", rid, None, None, "<row>")
    for column in removed_columns:
        records.append({"kind": "column_removed", "rid": None, "column": column, "before": "<column>", "after": None})
        remember_typed("column_removed", None, column, "<column>", None)
    for column in added_columns:
        records.append({"kind": "column_added", "rid": None, "column": column, "before": None, "after": "<column>"})
        remember_typed("column_added", None, column, None, "<column>")

    changed_cells = 0
    change_inventory: Counter[tuple[str, str, str]] = Counter()
    truncated = len(records) >= max_records
    if common:
        left = before_index.loc[common]
        right = after_index.loc[common]
        for column in sorted(set(before_columns) & set(after_columns)):
            left_series = left[column]
            right_series = right[column]
            different = ~(left_series.eq(right_series) | (left_series.isna() & right_series.isna()))
            for rid in left_series.index[different]:
                raw_before = left_series.loc[rid]
                raw_after = right_series.loc[rid]
                before_value = display_cell(raw_before)
                after_value = display_cell(raw_after)
                change_inventory[(column, before_value, after_value)] += 1
                changed_cells += 1
                remember_typed("cell_changed", int(rid), column, raw_before, raw_after)
                if len(records) < max_records:
                    records.append({
                        "kind": "cell_changed",
                        "rid": int(rid),
                        "column": column,
                        "before": before_value,
                        "after": after_value,
                    })
                else:
                    truncated = True

    inventory_limit = 500
    inventory_items = sorted(change_inventory.items(), key=lambda item: (-item[1], item[0]))
    inventory_truncated = len(inventory_items) > inventory_limit

    diff_table = pa.Table.from_pylist(records, schema=pa.schema([
        ("kind", pa.string()),
        ("rid", pa.int64()),
        ("column", pa.string()),
        ("before", pa.string()),
        ("after", pa.string()),
    ]))
    summary = {
        "rows_before": int(len(before)),
        "rows_after": int(len(after)),
        "cells_before": int(len(before) * len(before_columns)),
        "cells_after": int(len(after) * len(after_columns)),
        "columns_before": len(before_columns),
        "columns_after": len(after_columns),
        "rows_removed": len(removed),
        "rows_added": len(added),
        "columns_removed": removed_columns,
        "columns_added": added_columns,
        "changed_cells": changed_cells,
        "truncated": truncated,
        "sample": records[:40],
        "sample_typed": typed_sample,
        "change_inventory": [
            {"column": column, "before": before_value, "after": after_value, "count": count}
            for (column, before_value, after_value), count in inventory_items[:inventory_limit]
        ],
        "change_inventory_pairs": len(change_inventory),
        "change_inventory_total": sum(change_inventory.values()),
        "change_inventory_truncated": inventory_truncated,
    }
    return diff_table, summary


def write_diff(path: Path, diff_table: pa.Table) -> str:
    pq.write_table(diff_table, path, compression="zstd")
    from .util import sha256_file

    return sha256_file(path)
