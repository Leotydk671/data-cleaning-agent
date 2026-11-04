from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from dq_core.errors import DQError
from dq_core.grading import (
    ExactRepair,
    Roles,
    StrategyRepair,
    align,
    changed_outside,
    compare_cells,
    diff_mask,
    mask_disagreement,
    merge_type_masks,
    score,
)

ROLES = Roles.from_mapping({
    "numeric": ["age", "hours"],
    "categorical": ["status", "email"],
    "label": "income",
})


def table(rows: list[dict], rids: list[int] | None = None) -> pd.DataFrame:
    frame = pd.DataFrame(rows, dtype=object)
    if rids is not None:
        frame.insert(0, "_rid", pd.Series(rids, dtype="int64"))
    return frame


CLEAN = table(
    [
        {"age": "39", "hours": "40", "status": "active", "email": "a@x.com", "income": ">50K"},
        {"age": "50", "hours": "35", "status": "active", "email": "b@x.com", "income": "<=50K"},
        {"age": "28", "hours": "20", "status": "paused", "email": "c@x.com", "income": "<=50K"},
    ],
    rids=[1, 2, 3],
)

DIRTY = table(
    [
        {"age": "39.0", "hours": None, "status": "active", "email": "a@x.com", "income": ">50K"},
        {"age": "50", "hours": "35 单位", "status": "active ", "email": "b@x.com", "income": "<=50K"},
        {"age": "28", "hours": "20", "status": "paused", "email": "c@x.com", "income": "<=50K"},
    ],
    rids=[1, 2, 3],
)


def test_numeric_comparison_ignores_textual_formatting() -> None:
    changed = compare_cells(CLEAN, DIRTY, ROLES)
    assert changed[0, 0] is np.bool_(False)


def test_null_aware_comparison_treats_two_nulls_as_equal() -> None:
    left = table([{"age": None, "hours": "1", "status": "x", "email": "e", "income": "y"}], rids=[1])
    right = table([{"age": np.nan, "hours": "1", "status": "x", "email": "e", "income": "y"}], rids=[1])
    assert compare_cells(left, right, ROLES).sum() == 0


def test_diff_mask_finds_missing_and_format_damage() -> None:
    mask = diff_mask(CLEAN, DIRTY, ROLES)
    assert int(mask.sum()) == 3
    assert bool(mask[0, 1])  # missing hours
    assert bool(mask[1, 1])  # formatted hours
    assert bool(mask[1, 2])  # trailing space in status


def test_oracle_scores_perfect() -> None:
    report = score(CLEAN, DIRTY, CLEAN, ROLES)
    assert report["recall"] == 1.0
    assert report["false_change"] == 0.0
    assert report["retention"] == 1.0
    assert report["wrong_but_moved_rate"] == 0.0
    assert report["repaired_cells"] == 3


def test_do_nothing_scores_zero() -> None:
    report = score(CLEAN, DIRTY, DIRTY, ROLES)
    assert report["recall"] == 0.0
    assert report["false_change"] == 0.0
    assert report["retention"] == 1.0
    assert report["damaged_cells"] == 0


def test_untouched_clean_cell_change_is_damage() -> None:
    damaged = CLEAN.copy(deep=True)
    damaged.loc[2, "status"] = "ACTIVE"
    report = score(CLEAN, DIRTY, damaged, ROLES)
    assert report["damaged_cells"] == 1
    assert report["false_change"] == round(1 / 12, 6)
    assert report["recall"] == 1.0


def test_wrong_but_moved_is_counted_separately_not_as_damage() -> None:
    repaired = CLEAN.copy(deep=True)
    repaired.loc[0, "hours"] = "41"
    report = score(CLEAN, DIRTY, repaired, ROLES)
    assert report["damaged_cells"] == 0
    assert report["wrong_but_moved_cells"] == 1
    assert report["wrong_but_moved_rate"] == round(1 / 3, 6)
    assert report["recall"] == round(2 / 3, 6)


def test_removed_rows_hurt_retention_and_recall() -> None:
    dropped = CLEAN.loc[CLEAN["_rid"] != 3].copy()
    report = score(CLEAN, DIRTY, dropped, ROLES)
    assert report["removed_rows"] == 1
    assert report["retention"] == round(2 / 3, 6)
    assert report["damaged_cells"] == 0


def test_duplicate_rids_are_reported_not_merged_silently() -> None:
    doubled = pd.concat([CLEAN, CLEAN.loc[CLEAN["_rid"] == 1]], ignore_index=True)
    report = score(CLEAN, DIRTY, doubled, ROLES)
    assert report["duplicate_rids"] == 1
    assert report["retention"] == 1.0


def test_alignment_requires_a_row_identifier_on_both_sides() -> None:
    without_rid = CLEAN.drop(columns=["_rid"])
    with pytest.raises(DQError, match="rid_mismatch"):
        align(without_rid, DIRTY)


def test_manifest_disagreement_reports_both_directions() -> None:
    rebuilt = diff_mask(CLEAN, DIRTY, ROLES)
    manifest = rebuilt.copy()
    manifest[2, 0] = True
    manifest[0, 1] = False
    assert mask_disagreement(manifest, rebuilt) == {"manifest_only": 1, "diff_only": 1}


def test_overlapping_type_masks_fail_closed() -> None:
    missing = np.zeros((3, 5), dtype=bool)
    missing[0, 1] = True
    format_mask = np.zeros((3, 5), dtype=bool)
    format_mask[0, 1] = True
    with pytest.raises(DQError, match="overlapping_type_masks"):
        merge_type_masks({"missing": missing, "format": format_mask})


def test_type_masks_are_merged_in_declared_order() -> None:
    missing = np.zeros((3, 5), dtype=bool)
    missing[0, 1] = True
    format_mask = np.zeros((3, 5), dtype=bool)
    format_mask[1, 1] = True
    merged = merge_type_masks({"format": format_mask, "missing": missing})
    assert int(merged.sum()) == 2


def test_undeclared_column_fails_closed() -> None:
    extra = CLEAN.copy(deep=True)
    extra["new_column"] = "x"
    with pytest.raises(DQError, match="unknown_role"):
        compare_cells(extra, extra, ROLES)


def test_label_changes_are_counted() -> None:
    rewritten = CLEAN.copy(deep=True)
    rewritten.loc[0, "income"] = "<=50K"
    report = score(CLEAN, DIRTY, rewritten, ROLES)
    assert report["label_changes"] == 1
    assert report["damaged_cells"] == 1


def test_strategy_repair_accepts_the_declared_fill_even_if_not_the_original() -> None:
    filled = DIRTY.copy(deep=True)
    filled.loc[0, "hours"] = "20"  # median of the intact dirty cells, not of the clean column
    report = score(CLEAN, DIRTY, filled, ROLES, policy=StrategyRepair())
    assert report["policy"] == "strategy"
    assert report["repaired_cells"] >= 1


def test_exact_repair_is_the_default() -> None:
    report = score(CLEAN, DIRTY, CLEAN, ROLES)
    assert report["policy"] == "exact"
    assert isinstance(ExactRepair(), ExactRepair)


def test_changed_outside_scope_lists_intruding_cells() -> None:
    allowed = diff_mask(CLEAN, DIRTY, ROLES)
    result = CLEAN.copy(deep=True)
    result.loc[2, "email"] = "z@x.com"
    found = changed_outside(DIRTY, result, allowed, ROLES)
    assert found["count"] == 1
    assert found["samples"][0]["column"] == "email"
    assert found["samples"][0]["rid"] == 3


def test_tables_without_row_identifier_align_by_position() -> None:
    clean = CLEAN.drop(columns=["_rid"])
    dirty = DIRTY.drop(columns=["_rid"])
    report = score(clean, dirty, clean, ROLES)
    assert report["recall"] == 1.0
    assert report["retention"] == 1.0