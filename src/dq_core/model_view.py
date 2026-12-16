from __future__ import annotations

import re
from typing import Any, Mapping


MODEL_VIEW_SCHEMA_VERSION = 1
SUMMARY_LIMIT = 200
CODE_LIMIT = 12
RISK_LEVELS = {"R0", "R1", "R2", "R3", "R4", "R5"}
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _optional_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _count(value: Any) -> int:
    parsed = _optional_int(value)
    return parsed if parsed is not None else 0


def _list_len(value: Any) -> int | None:
    return len(value) if isinstance(value, list) else None


def _codes(rows: Any) -> list[str]:
    if not isinstance(rows, list):
        return []
    seen: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        code = row.get("code")
        if isinstance(code, str) and CODE_PATTERN.fullmatch(code) and code not in seen:
            seen.append(code)
    return seen


def build_model_view(proposal: Mapping[str, Any], view: Mapping[str, Any]) -> dict[str, Any]:
    """Build the terse, whitelisted observation the model receives."""
    risk = view.get("risk") if isinstance(view.get("risk"), Mapping) else {}
    impact = view.get("impact") if isinstance(view.get("impact"), Mapping) else {}
    target = view.get("target") if isinstance(view.get("target"), Mapping) else {}
    steps = view.get("steps")
    steps_shown = len(steps) if isinstance(steps, list) else None
    steps_omitted = _optional_int(view.get("steps_omitted"))
    steps_total = steps_shown + steps_omitted if steps_shown is not None and steps_omitted is not None else None
    risk_codes = _codes(risk.get("reasons"))
    warnings = view.get("warnings")
    flag_codes = _codes(warnings)
    flag_count = _list_len(warnings)
    if flag_count is not None:
        flag_count += _count(view.get("warnings_omitted"))
    change_cells = _optional_int(impact.get("changed_cells"))
    cells_before = _optional_int(impact.get("cells_before"))
    rows_before = _optional_int(impact.get("rows_before"))
    rows_after = _optional_int(impact.get("rows_after"))
    columns_before = _optional_int(impact.get("columns_before"))
    columns_after = _optional_int(impact.get("columns_after"))
    removed_rows = _optional_int(impact.get("removed_rows"))
    added_rows = _optional_int(impact.get("added_rows"))
    removed_column_count = _list_len(impact.get("removed_columns"))
    added_column_count = _list_len(impact.get("added_columns"))
    raw_level = risk.get("level")
    level = raw_level if isinstance(raw_level, str) and raw_level in RISK_LEVELS else "UNKNOWN"

    parts = [level]
    if removed_column_count is None:
        parts.append("删列计数不可用")
    elif removed_column_count:
        parts.append(f"删除 {removed_column_count} 列")
    if removed_rows is None:
        parts.append("删行计数不可用")
    elif removed_rows:
        parts.append(f"删除 {removed_rows} 行")
    if added_column_count is None:
        parts.append("增列计数不可用")
    elif added_column_count:
        parts.append(f"新增 {added_column_count} 列")
    if added_rows is None:
        parts.append("增行计数不可用")
    elif added_rows:
        parts.append(f"新增 {added_rows} 行")
    if change_cells is None or cells_before is None:
        parts.append("修改计数不可用")
    else:
        parts.append(f"修改 {change_cells}/{cells_before} 个单元格")
    parts.append(f"{steps_total} 步" if steps_total is not None else "步数不可用")
    residuals = view.get("residuals") if isinstance(view.get("residuals"), list) else []
    residual_total = _count(view.get("residual_total"))
    if residual_total:
        parts.append(f"{residual_total} 个残差格")
    if flag_count is None:
        parts.append("标记计数不可用")
    elif flag_count:
        parts.append(f"{flag_count} 个标记")
    summary = " · ".join(parts)[:SUMMARY_LIMIT]
    card_sha256 = view.get("proposal_summary_sha256")
    card_sha12 = card_sha256[:12] if isinstance(card_sha256, str) and len(card_sha256) >= 12 else ""

    return {
        "schema_version": MODEL_VIEW_SCHEMA_VERSION,
        "proposal_id": view.get("proposal_id"),
        "needs_approval": bool(proposal.get("needs_approval")),
        "risk": {
            "level": level,
            "reason_codes": risk_codes[:CODE_LIMIT],
            "reasons_omitted": max(0, len(risk_codes) - CODE_LIMIT) + _count(risk.get("reasons_omitted")),
        },
        "summary": summary,
        "card_sha12": card_sha12,
        "target": {
            "dataset_id": target.get("dataset_id"),
            "base_version": target.get("base_version"),
        },
        "impact": {
            "rows_before": rows_before,
            "rows_after": rows_after,
            "columns_before": columns_before,
            "columns_after": columns_after,
            "cells_before": cells_before,
            "changed_cells": change_cells,
            "removed_rows": removed_rows,
            "added_rows": added_rows,
            "removed_column_count": removed_column_count,
            "added_column_count": added_column_count,
        },
        "residuals": {
            "total": residual_total,
            "columns": [
                {
                    "column": row.get("column"),
                    "count": _count(row.get("residual_count")),
                    "parse_rate": row.get("parse_rate"),
                    "samples": row.get("samples", [])[:3],
                }
                for row in residuals[:5]
                if isinstance(row, Mapping)
            ],
        },
        "flag_codes": flag_codes[:CODE_LIMIT],
        "flag_count": flag_count,
        "flags_omitted": max(0, len(flag_codes) - CODE_LIMIT) + _count(view.get("warnings_omitted")),
        "steps_total": steps_total,
    }
