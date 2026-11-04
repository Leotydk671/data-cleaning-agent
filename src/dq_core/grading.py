"""Cell-level grading for cleaning runs.

Three questions, three numbers: how much of the damage came back (recall),
how much of the untouched data got damaged (false change), and how many
rows survived (retention).

The target set (mask) normally comes from the pollution manifest. When the
dirty table arrives without one, `diff_mask` rebuilds it by comparing the
clean and dirty tables, and `mask_disagreement` reports how far the two
differ. The grader never reads the mask from the agent side.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .errors import fail

ROW_ID = "_rid"

ROLE_NUMERIC = "numeric"
ROLE_CATEGORICAL = "categorical"
ROLE_LABEL = "label"

NUMERIC_RTOL = 1e-9
NUMERIC_ATOL = 1e-12

_TYPE_ORDER = ("missing", "format")


@dataclass(frozen=True)
class Roles:
    """Column roles. Every graded column needs one; unlisted columns fail closed."""

    numeric: frozenset[str] = frozenset()
    categorical: frozenset[str] = frozenset()
    label: str | None = None
    protected: frozenset[str] = frozenset()

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "Roles":
        if not isinstance(value, Mapping):
            fail("invalid_roles", "roles must be a mapping")
        allowed = {"numeric", "categorical", "label", "protected"}
        unknown = set(value) - allowed
        if unknown:
            fail("invalid_roles", "roles contain unknown keys", keys=sorted(unknown))

        def names(key: str) -> frozenset[str]:
            raw = value.get(key) or []
            if isinstance(raw, str) or not isinstance(raw, Sequence):
                fail("invalid_roles", f"{key} must be a list of column names")
            items = list(raw)
            if any(not isinstance(item, str) for item in items):
                fail("invalid_roles", f"{key} must contain strings only")
            return frozenset(items)

        numeric = names("numeric")
        categorical = names("categorical")
        protected = names("protected")
        label = value.get("label")
        if label is not None and not isinstance(label, str):
            fail("invalid_roles", "label must be a column name")
        overlap = (numeric & categorical) | (numeric & protected)
        if overlap:
            fail("invalid_roles", "a column cannot hold two roles", columns=sorted(overlap))
        return cls(numeric=numeric, categorical=categorical, label=label, protected=protected)

    def role(self, column: str) -> str:
        if column == self.label:
            return ROLE_LABEL
        if column in self.numeric:
            return ROLE_NUMERIC
        if column in self.categorical or column in self.protected:
            return ROLE_CATEGORICAL
        fail("unknown_role", "column has no declared role", column=column)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return value is pd.NA


def _to_number(series: pd.Series, column: str) -> np.ndarray:
    numeric = pd.to_numeric(series, errors="coerce")
    return np.asarray(numeric, dtype="float64")


def _to_text(series: pd.Series) -> np.ndarray:
    return np.asarray(
        [None if _is_missing(value) else str(value) for value in series.tolist()],
        dtype=object,
    )


def _numeric_different(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    left_nan = np.isnan(left)
    right_nan = np.isnan(right)
    both_nan = left_nan & right_nan
    either_nan = left_nan ^ right_nan
    close = np.isclose(left, right, rtol=NUMERIC_RTOL, atol=NUMERIC_ATOL, equal_nan=False)
    return (~(both_nan | close)) | either_nan


def _text_different(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    result = np.zeros(len(left), dtype=bool)
    for index, (one, other) in enumerate(zip(left.tolist(), right.tolist())):
        if (one is None) != (other is None):
            result[index] = True
        elif one is not None and one != other:
            result[index] = True
    return result


def _column_different(left: pd.Series, right: pd.Series, role: str, column: str) -> np.ndarray:
    if role == ROLE_NUMERIC:
        return _numeric_different(_to_number(left, column), _to_number(right, column))
    return _text_different(_to_text(left), _to_text(right))


def business_columns(frame: pd.DataFrame) -> list[str]:
    return [column for column in frame.columns if column != ROW_ID]


def compare_cells(
    clean: pd.DataFrame,
    other: pd.DataFrame,
    roles: Roles,
    columns: Sequence[str] | None = None,
) -> np.ndarray:
    """Boolean matrix: True where `other` differs from `clean` on that cell."""

    if len(clean) != len(other):
        fail("row_count_mismatch", "tables are not aligned", clean_rows=len(clean), other_rows=len(other))
    chosen = list(columns) if columns else business_columns(clean)
    matrix = np.zeros((len(clean), len(chosen)), dtype=bool)
    for index, column in enumerate(chosen):
        if column not in other.columns:
            fail("missing_column", "table is missing a graded column", column=column)
        matrix[:, index] = _column_different(clean[column], other[column], roles.role(column), column)
    return matrix


@dataclass(frozen=True)
class Alignment:
    clean: pd.DataFrame
    other: pd.DataFrame
    removed_rids: tuple[int, ...] = ()
    extra_rids: tuple[int, ...] = ()
    duplicate_rids: int = 0
    by_rid: bool = False


def _require_unique_rid(frame: pd.DataFrame, where: str) -> None:
    if frame[ROW_ID].isna().any():
        fail("invalid_rid", "row identifier is null", where=where)
    if frame[ROW_ID].duplicated().any():
        fail("duplicate_rid", "row identifier is not unique", where=where)


def align(clean: pd.DataFrame, other: pd.DataFrame) -> Alignment:
    """Align on `_rid` when both sides have it; otherwise require equal length.

    Duplicate row identifiers on the graded side are reported, not silently
    merged: the first occurrence is kept and the rest are counted.
    """

    clean_has = ROW_ID in clean.columns
    other_has = ROW_ID in other.columns
    if clean_has != other_has:
        fail("rid_mismatch", "only one side has a row identifier")
    if not clean_has:
        if len(clean) != len(other):
            fail("row_count_mismatch", "tables have different row counts", clean_rows=len(clean), other_rows=len(other))
        return Alignment(clean.reset_index(drop=True), other.reset_index(drop=True))

    _require_unique_rid(clean, "clean")
    if other[ROW_ID].isna().any():
        fail("invalid_rid", "row identifier is null", where="other")
    duplicate_rids = int(other[ROW_ID].duplicated().sum())
    unique_other = other.drop_duplicates(subset=[ROW_ID], keep="first")
    clean_rids = set(clean[ROW_ID].tolist())
    other_rids = set(unique_other[ROW_ID].tolist())
    removed = tuple(sorted(clean_rids - other_rids))
    extra = tuple(sorted(other_rids - clean_rids))
    keep = [rid for rid in clean[ROW_ID].tolist() if rid in other_rids]
    clean_aligned = clean.set_index(ROW_ID).loc[keep].reset_index()
    other_aligned = unique_other.set_index(ROW_ID).loc[keep].reset_index()
    return Alignment(
        clean=clean_aligned,
        other=other_aligned,
        removed_rids=removed,
        extra_rids=extra,
        duplicate_rids=duplicate_rids,
        by_rid=True,
    )


class RepairPolicy:
    """Decides whether a damaged cell counts as repaired."""

    name = "exact"

    def repaired_mask(
        self,
        clean: pd.DataFrame,
        dirty: pd.DataFrame,
        result: pd.DataFrame,
        mask: np.ndarray,
        roles: Roles,
        columns: Sequence[str],
        present: np.ndarray,
    ) -> np.ndarray:
        raise NotImplementedError


@dataclass(frozen=True)
class ExactRepair(RepairPolicy):
    """A damaged cell is repaired when the result equals the clean value.

    Used for damage that is reversible by construction (`format`).
    """

    name: str = field(default="exact", init=False)

    def repaired_mask(self, clean, dirty, result, mask, roles, columns, present):
        changed = compare_cells(clean, result, roles, columns)
        return mask & present[:, None] & ~changed


@dataclass(frozen=True)
class StrategyRepair(RepairPolicy):
    """A damaged cell is repaired when the result matches a declared strategy.

    The reference value is computed by the grader from the dirty column's
    intact cells, so the strategy cannot be tuned to the answer key.
    """

    method: str = "median"
    name: str = field(default="strategy", init=False)

    def _reference(self, series: pd.Series, role: str) -> Any:
        if role == ROLE_NUMERIC:
            numbers = _to_number(series, "")
            numbers = numbers[~np.isnan(numbers)]
            if numbers.size == 0:
                return None
            return float(np.median(numbers))
        texts = [value for value in _to_text(series).tolist() if value is not None]
        if not texts:
            return None
        counts = pd.Series(texts).value_counts()
        return str(counts.index[0])

    def repaired_mask(self, clean, dirty, result, mask, roles, columns, present):
        repaired = np.zeros_like(mask)
        for index, column in enumerate(columns):
            role = roles.role(column)
            intact = dirty.loc[(~mask[:, index]) & present, column]
            reference = self._reference(intact, role)
            if reference is None:
                continue
            cell_ok = ~_column_different(result[column], pd.Series([reference] * len(result)), role, column)
            repaired[:, index] = mask[:, index] & present & cell_ok
        return repaired


def merge_type_masks(masks: Mapping[str, np.ndarray]) -> np.ndarray:
    """Combine per-pollution-type masks.

    P1a has no cell hit by two pollution types; overlapping masks fail closed
    instead of silently picking an order.
    """

    total: np.ndarray | None = None
    seen: np.ndarray | None = None
    for name in [*_TYPE_ORDER, *[key for key in masks if key not in _TYPE_ORDER]]:
        if name not in masks:
            continue
        current = np.asarray(masks[name], dtype=bool)
        if total is None:
            total = np.zeros_like(current)
            seen = np.zeros_like(current)
        if current.shape != total.shape:
            fail("mask_shape_mismatch", "pollution masks disagree on shape", pollution=name)
        if bool((current & seen).any()):
            fail("overlapping_type_masks", "a cell is claimed by two pollution types", pollution=name)
        total |= current
        seen |= current
    if total is None:
        fail("empty_mask_set", "no pollution masks were provided")
    return total


def diff_mask(clean: pd.DataFrame, dirty: pd.DataFrame, roles: Roles) -> np.ndarray:
    aligned = align(clean, dirty)
    return compare_cells(aligned.clean, aligned.other, roles)


def mask_disagreement(manifest_mask: np.ndarray, rebuilt: np.ndarray) -> dict[str, int]:
    """Where the manifest and the diff disagree. Diff-only cells are usually
    pollution that happened to leave the value unchanged."""

    if manifest_mask.shape != rebuilt.shape:
        fail("mask_shape_mismatch", "manifest mask has a different shape", manifest=list(manifest_mask.shape), diff=list(rebuilt.shape))
    return {
        "manifest_only": int((manifest_mask & ~rebuilt).sum()),
        "diff_only": int((~manifest_mask & rebuilt).sum()),
    }


def changed_outside(before: pd.DataFrame, after: pd.DataFrame, allowed: np.ndarray, roles: Roles) -> dict[str, Any]:
    """Cells that changed although the plan never claimed them (invariant A1)."""

    aligned = align(before, after)
    columns = business_columns(aligned.clean)
    changed = compare_cells(aligned.clean, aligned.other, roles, columns)
    if allowed.shape != changed.shape:
        fail("mask_shape_mismatch", "allowed-cell mask has a different shape", allowed=list(allowed.shape), changed=list(changed.shape))
    outside = changed & ~allowed
    rows, cols = np.where(outside)
    samples = [
        {
            "rid": int(aligned.clean.iloc[int(row)][ROW_ID]) if ROW_ID in aligned.clean.columns else int(row),
            "column": columns[int(col)],
        }
        for row, col in list(zip(rows, cols))[:10]
    ]
    return {"count": int(outside.sum()), "samples": samples}


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def score(
    clean: pd.DataFrame,
    dirty: pd.DataFrame,
    result: pd.DataFrame,
    roles: Roles,
    *,
    manifest_mask: np.ndarray | None = None,
    type_masks: Mapping[str, np.ndarray] | None = None,
    policy: RepairPolicy | None = None,
) -> dict[str, Any]:
    """Grade one cleaning result against the clean table."""

    policies = policy or ExactRepair()
    dirty_aligned = align(clean, dirty)
    columns = business_columns(dirty_aligned.clean)
    rebuilt = compare_cells(dirty_aligned.clean, dirty_aligned.other, roles, columns)

    if type_masks is not None:
        merged = merge_type_masks({name: np.asarray(value, dtype=bool) for name, value in type_masks.items()})
        if merged.shape != rebuilt.shape:
            fail("mask_shape_mismatch", "type masks disagree with the table shape")
        mask = merged
    elif manifest_mask is not None:
        mask = np.asarray(manifest_mask, dtype=bool)
        if mask.shape != rebuilt.shape:
            fail("mask_shape_mismatch", "manifest mask disagrees with the table shape")
    else:
        mask = rebuilt

    result_aligned = align(dirty_aligned.clean, result)
    present = np.ones(len(dirty_aligned.clean), dtype=bool)
    if result_aligned.by_rid:
        present = dirty_aligned.clean[ROW_ID].isin(result_aligned.clean[ROW_ID]).to_numpy()

    grader_clean = dirty_aligned.clean
    grader_dirty = dirty_aligned.other
    grader_result = result_aligned.other
    if len(grader_result) < len(grader_clean):
        filled = grader_clean.copy(deep=True)
        filled.loc[present, columns] = grader_result[columns].to_numpy()
        grader_result = filled

    changed = compare_cells(grader_clean, grader_result, roles, columns)
    moved_from_dirty = compare_cells(grader_dirty, grader_result, roles, columns)

    repaired = policies.repaired_mask(grader_clean, grader_dirty, grader_result, mask, roles, columns, present)
    damaged = (~mask) & changed & present[:, None]
    changed_in_mask = mask & changed & present[:, None]
    wrong_but_moved = changed_in_mask & moved_from_dirty

    label_columns = [index for index, column in enumerate(columns) if roles.role(column) == ROLE_LABEL]
    label_changes = int(sum(int(changed[:, index].sum()) for index in label_columns))

    mask_cells = int(mask.sum())
    repaired_cells = int(repaired.sum())
    damaged_cells = int(damaged.sum())
    changed_cells = int(changed.sum())
    moved_cells = int(wrong_but_moved.sum())
    tampered = int((changed_in_mask & ~repaired).sum())

    clean_rids = set(grader_clean[ROW_ID].tolist()) if ROW_ID in grader_clean.columns else set(range(len(grader_clean)))
    result_rids = set(result_aligned.clean[ROW_ID].tolist()) if result_aligned.by_rid else clean_rids
    kept = len(clean_rids & result_rids)

    report: dict[str, Any] = {
        "rows_clean": int(len(grader_clean)),
        "rows_result": int(len(result_aligned.clean)),
        "removed_rows": len(result_aligned.removed_rids),
        "extra_rows": len(result_aligned.extra_rids),
        "duplicate_rids": result_aligned.duplicate_rids,
        "cells_total": int(grader_clean.shape[0] * len(columns)),
        "mask_cells": mask_cells,
        "repaired_cells": repaired_cells,
        "damaged_cells": damaged_cells,
        "changed_cells": changed_cells,
        "wrong_but_moved_cells": moved_cells,
        "label_changes": label_changes,
        "recall": _rate(repaired_cells, mask_cells),
        "false_change": _rate(damaged_cells, int(((~mask) & present[:, None]).sum())),
        "wrong_but_moved_rate": _rate(moved_cells, mask_cells),
        "precision": _rate(repaired_cells, repaired_cells + tampered + damaged_cells),
        "retention": _rate(kept, len(clean_rids)),
        "policy": policies.name,
    }
    if manifest_mask is not None or type_masks is not None:
        report["mask_disagreement"] = mask_disagreement(mask, rebuilt)
    return report