"""Column contracts, postconditions and residual audits.

A *contract* is the engine's own reading of what a column is, inferred from
the data at plan time and never from model prose.  It answers one question:
"after this operation, what must still be true of this column?"

Two different things are checked here, and they must not be confused:

* **postcondition** - the operation promised an effect (``extract_number``
  promises no extractable number is left behind).  If the promise is
  contradicted, the plan is rejected.  This is the "effect mismatch" case.
* **residual** - the column still contains cells the engine cannot safely
  read (``nan 单位`` in ``age``).  The operation may have done exactly what
  it declared and the column is still unusable.  Residuals are reported on
  the approval card and block export until a human waives them with a reason.

Nothing here decides that a value is *correct*.  A contract only describes
shape: parseability, dtype, domain membership, duplicate keys.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Mapping

import pandas as pd

from .cell_text import SENTINEL_TOKENS, classify_numeric_text, sentinel_key
from .errors import fail
from .util import safe_text, sha256_json

CONTRACT_VERSION = 1

# A column is read as numeric when at least this share of its non-null,
# non-sentinel cells carry exactly one numeric token.  Below the line it is
# treated as text/category and no numeric promise is made about it.
NUMERIC_INFER_SHARE = 0.9

# Category contracts only make domain membership meaningful when the domain is
# small enough to enumerate.  Above this the column is "text" and only
# residual-free facts such as duplicates apply.
MAX_CATEGORY_DOMAIN = 200

_INTEGER_TEXT = re.compile(r"^[+-]?\d+$")
_DECIMAL_TEXT = re.compile(r"^[+-]?\d+\.\d+$")


def _present_text(series: pd.Series) -> list[tuple[Any, str]]:
    """Non-null, non-blank cells as (index, stripped text), sentinels kept."""
    out: list[tuple[Any, str]] = []
    for index, value in series.items():
        if value is None or value is pd.NA:
            continue
        if isinstance(value, float) and math.isnan(value):
            continue
        text = str(value).strip()
        if text == "":
            continue
        out.append((index, text))
    return out


def _is_sentinel_text(text: str) -> bool:
    return text.casefold() in SENTINEL_TOKENS


def infer_contract(series: pd.Series, column: str) -> dict[str, Any]:
    """Infer a conservative shape contract for one column."""
    pairs = [(index, text) for index, text in _present_text(series) if not _is_sentinel_text(text)]
    total = len(pairs)
    kinds = [classify_numeric_text(text) for _, text in pairs]
    clean = sum(1 for kind in kinds if kind == "clean")
    extractable = sum(1 for kind in kinds if kind == "extractable")
    numeric_like = clean + extractable
    share = (numeric_like / total) if total else 0.0
    distinct_values = sorted({text for _, text in pairs})
    contract: dict[str, Any] = {
        "version": CONTRACT_VERSION,
        "column": column,
        "source_distinct": len(distinct_values),
        "source_rows": total,
    }
    if total >= 2 and share >= NUMERIC_INFER_SHARE:
        clean_values = [text for (_, text), kind in zip(pairs, kinds) if kind == "clean"]
        integers = sum(1 for text in clean_values if _INTEGER_TEXT.match(text))
        decimals = sum(1 for text in clean_values if _DECIMAL_TEXT.match(text))
        contract.update({
            "type": "numeric",
            "missing": "null_or_sentinel",
            "invariant": "every non-null, non-sentinel cell parses as a number",
            "format": {
                "integer_cells": integers,
                "decimal_cells": decimals,
                "format_mixed": bool(integers and decimals),
            },
        })
        return contract
    if 0 < len(distinct_values) <= MAX_CATEGORY_DOMAIN:
        contract.update({
            "type": "category",
            "missing": "null_or_sentinel",
            "invariant": "every non-null, non-sentinel cell stays inside the declared domain",
            "domain": distinct_values,
            "domain_sha256": sha256_json(distinct_values),
        })
        return contract
    contract.update({
        "type": "text",
        "missing": "null_or_sentinel",
        "invariant": "no shape invariant beyond null placement",
    })
    return contract


def infer_contracts(frame: pd.DataFrame, columns: Iterable[str]) -> dict[str, dict[str, Any]]:
    contracts: dict[str, dict[str, Any]] = {}
    for column in columns:
        if column in frame.columns and column != "_rid":
            contracts[column] = infer_contract(frame[column], column)
    return contracts


def audit_column(frame: pd.DataFrame, contract: Mapping[str, Any]) -> dict[str, Any]:
    """Measure one column against its contract.  Read-only."""
    column = str(contract.get("column"))
    if column not in frame.columns:
        return {
            "column": column,
            "type": contract.get("type"),
            "present": False,
            "residual_count": 0,
            "residual_kinds": {},
            "residual_samples": [],
            "violations": [{"code": "column_missing", "count": 1}],
        }
    pairs = _present_text(frame[column])
    sentinel_cells = [(index, text) for index, text in pairs if _is_sentinel_text(text)]
    data_pairs = [(index, text) for index, text in pairs if not _is_sentinel_text(text)]
    kinds = [classify_numeric_text(text) for _, text in data_pairs]
    total = len(data_pairs)
    clean = sum(1 for kind in kinds if kind == "clean")
    integer_cells = sum(1 for (_, text), kind in zip(data_pairs, kinds) if kind == "clean" and _INTEGER_TEXT.match(text))
    decimal_cells = sum(1 for (_, text), kind in zip(data_pairs, kinds) if kind == "clean" and _DECIMAL_TEXT.match(text))
    contract_type = contract.get("type")
    # A residual is a cell the engine cannot read *under the column's
    # contract*.  Text in a category column is the expected content, not a
    # residual; only a numeric contract can be violated by unreadable cells.
    residual_rows = (
        [(index, text, kind) for (index, text), kind in zip(data_pairs, kinds) if kind != "clean"]
        if contract_type == "numeric"
        else []
    )
    residual_kinds: dict[str, int] = {}
    for _, _, kind in residual_rows:
        residual_kinds[kind] = residual_kinds.get(kind, 0) + 1
    audit: dict[str, Any] = {
        "column": column,
        "type": contract.get("type"),
        "present": True,
        "rows": int(len(frame)),
        "non_null_cells": total,
        "sentinel_cells": len(sentinel_cells),
        "parse_rate": round((clean / total) if total else 1.0, 6),
        "residual_count": len(residual_rows),
        "residual_kinds": dict(sorted(residual_kinds.items())),
        "residual_samples": list(dict.fromkeys(safe_text(text, 60) for _, text, _ in residual_rows))[:3],
        "distinct": int(len({text for _, text in data_pairs})),
        "format_mixed": bool(integer_cells and decimal_cells),
        "violations": [],
    }
    if contract_type == "numeric" and residual_rows:
        audit["violations"].append({
            "code": "numeric_residual",
            "count": len(residual_rows),
            "samples": audit["residual_samples"],
        })
    if contract_type == "category":
        domain = contract.get("domain")
        if isinstance(domain, list):
            allowed = set(str(item) for item in domain)
            outside = sorted({text for _, text in data_pairs if text not in allowed})
            if outside:
                audit["violations"].append({
                    "code": "outside_domain",
                    "count": len(outside),
                    "samples": [safe_text(text, 60) for text in outside[:3]],
                })
                audit["outside_domain"] = len(outside)
    return audit


def audit_columns(frame: pd.DataFrame, contracts: Mapping[str, Mapping[str, Any]], columns: Iterable[str]) -> dict[str, Any]:
    columns = [column for column in dict.fromkeys(columns) if column in contracts]
    per_column = {column: audit_column(frame, contracts[column]) for column in columns}
    residuals = {column: row["residual_count"] for column, row in per_column.items() if row.get("residual_count")}
    violations = {column: row["violations"] for column, row in per_column.items() if row.get("violations")}
    return {
        "version": CONTRACT_VERSION,
        "columns": per_column,
        "residual_total": int(sum(residuals.values())),
        "residual_columns": dict(sorted(residuals.items())),
        "violation_total": int(sum(item["count"] for group in violations.values() for item in group)),
        "violations": violations,
        "contracts": {column: contracts[column] for column in columns},
    }


def sentinel_with_suffix(series: pd.Series) -> list[tuple[Any, str]]:
    """Cells shaped like ``<sentinel word> <short unit>`` (e.g. ``nan 单位``).

    The suffix must be short and must not contain ASCII letters.  That keeps
    ordinary prose such as ``none of these`` out of the finding while still
    catching the sentinel-plus-unit form that numeric columns hide.
    """
    found: list[tuple[Any, str]] = []
    for index, text in _present_text(series):
        parts = text.split(None, 1)
        if len(parts) != 2:
            continue
        head, tail = parts
        if head.casefold() not in SENTINEL_TOKENS:
            continue
        if len(tail) > 16 or any(char.isascii() and char.isalpha() for char in tail):
            continue
        found.append((index, text))
    return found


def _canonical_groups(series: pd.Series, mask: pd.Series) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for value in series[mask].tolist():
        if value is None or value is pd.NA:
            continue
        text = str(value).strip()
        if text == "" or _is_sentinel_text(text):
            continue
        key = re.sub(r"\s+", " ", text.casefold())
        groups.setdefault(key, []).append(text)
    return groups


def spelling_minority(series: pd.Series, mask: pd.Series | None = None) -> dict[str, Any]:
    """Count cells that do not use their group's majority spelling.

    This is the denominator for the amplification ratio: normalising every
    cell of every group rewrites far more cells than the ones that actually
    differ from the dominant spelling, and that hidden multiplier is what
    turned 15,825 minority cells into 311,548 rewrites in the shadow pilot.
    """
    if mask is None:
        mask = pd.Series(True, index=series.index)
    groups = _canonical_groups(series, mask)
    minority = 0
    raw_total = 0
    for values in groups.values():
        raw_total += len(values)
        counts: dict[str, int] = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
        minority += len(values) - max(counts.values())
    return {"cells": raw_total, "minority_cells": minority, "groups": len(groups)}


def amplification(before: pd.DataFrame, after: pd.DataFrame, column: str, changed_cells: int) -> dict[str, Any]:
    """How many cells were rewritten per minority-spelling cell that needed it."""
    mask = pd.Series(True, index=before.index)
    base = spelling_minority(before[column], mask)
    denominator = base["minority_cells"]
    ratio = round(changed_cells / denominator, 3) if denominator else (0.0 if not changed_cells else float(changed_cells))
    merged: list[dict[str, Any]] = []
    if column in after.columns:
        before_groups = _canonical_groups(before[column], mask)
        for key, values in before_groups.items():
            distinct = sorted(set(values))
            if len(distinct) <= 1:
                continue
            counts = {value: values.count(value) for value in distinct}
            merged.append({
                "key": safe_text(key, 60),
                "count": len(values),
                "from": [safe_text(value, 60) for value in distinct[:5]],
                "to": safe_text(max(counts, key=counts.get), 60),
            })
    merged.sort(key=lambda item: (-item["count"], item["key"]))
    return {
        "changed_cells": int(changed_cells),
        "minority_cells": int(denominator),
        "ratio": ratio,
        "merged_groups": merged[:10],
        "merged_group_count": len(merged),
    }


def duplicate_delta(before: pd.DataFrame, after: pd.DataFrame, keys: list[str], keep: str) -> dict[str, Any]:
    def stats(frame: pd.DataFrame) -> tuple[int, int]:
        usable = [column for column in keys if column in frame.columns]
        if not usable:
            return 0, 0
        counts = frame[usable].value_counts(dropna=False)
        groups = int((counts > 1).sum())
        rows = int(counts[counts > 1].sum())
        return groups, rows

    before_groups, before_rows = stats(before)
    after_groups, after_rows = stats(after)
    expected = before_rows - before_groups if keep == "first" else before_rows - before_groups
    return {
        "groups_before": before_groups,
        "duplicate_rows_before": before_rows,
        "rows_to_remove": expected,
        "groups_after": after_groups,
        "duplicate_rows_after": after_rows,
    }


def _int_text(value: Any) -> bool:
    return isinstance(value, str) and _INTEGER_TEXT.match(value) is not None


def evaluate_postcondition(
    step: Mapping[str, Any],
    before: pd.DataFrame,
    after: pd.DataFrame,
    mask: pd.Series | None = None,
) -> dict[str, Any]:
    """Check what the operation itself promised.  No semantic truth claims."""
    op = str(step.get("op"))
    params = step.get("params") if isinstance(step.get("params"), Mapping) else {}
    step_id = step.get("step_id")
    checks: list[dict[str, Any]] = []

    def add(code: str, ok: bool, **detail: Any) -> None:
        checks.append({"code": code, "ok": bool(ok), **detail})

    if op == "extract_number":
        for column in params.get("columns", []):
            if column not in after.columns:
                add("column_present", False, column=column)
                continue
            kinds = [classify_numeric_text(value) for _, value in _present_text(after[column])]
            left = sum(1 for kind in kinds if kind == "extractable")
            add("no_extractable_cell_left", left == 0, column=column, remaining=left)
    elif op == "standardize_missing":
        column = params.get("column")
        sentinels = [str(item).casefold() for item in params.get("sentinels", [])]
        if column in after.columns and sentinels:
            remaining = sum(
                1 for _, text in _present_text(after[column]) if text.casefold() in set(sentinels)
            )
            add("declared_sentinels_removed", remaining == 0, column=column, remaining=remaining)
    elif op == "normalize_text":
        from .ops import normalize_text  # local import: ops imports this module

        column = params.get("column")
        if column in after.columns:
            copy = after.copy(deep=True)
            # Only string cells are in scope for this operator; a numeric cell
            # in the same column is a separate finding, not an idempotency
            # failure.
            scope = copy[column].map(lambda value: isinstance(value, str))
            if mask is not None:
                scope = scope & mask.reindex(copy.index, fill_value=False)
            if bool(scope.any()):
                try:
                    normalize_text(copy, {}, dict(params), scope)
                    idempotent = bool(copy.loc[scope, column].equals(after.loc[scope, column]))
                except Exception:  # noqa: BLE001 - any failure is a non-idempotent result
                    idempotent = False
                add("idempotent", idempotent, column=column)
            else:
                add("idempotent", True, column=column, evaluated=False)
    elif op == "cast_type":
        column = params.get("column")
        target = params.get("to")
        if column in after.columns:
            dtype = str(after[column].dtype)
            ok = {
                "int64": "Int64" in dtype or dtype.startswith("int"),
                "decimal": dtype == "object",
                "string": dtype == "object",
            }.get(str(target), True)
            before_non_null = int(before[column].notna().sum()) if column in before.columns else 0
            after_non_null = int(after[column].notna().sum())
            add("dtype_matches", ok, column=column, dtype=dtype, target=target)
            add("no_rows_lost", len(before) == len(after) and after_non_null >= before_non_null, column=column,
                before_non_null=before_non_null, after_non_null=after_non_null)
    elif op == "drop_duplicates":
        keys = [str(item) for item in params.get("keys", [])]
        keep = str(params.get("keep", "first"))
        delta = duplicate_delta(before, after, keys, keep)
        add("removed_expected_rows", int(len(before) - len(after)) == int(delta["rows_to_remove"]),
            removed=int(len(before) - len(after)), expected=int(delta["rows_to_remove"]))
        add("no_duplicate_keys_left", int(delta["duplicate_rows_after"]) == 0,
            remaining=int(delta["duplicate_rows_after"]))
    elif op == "drop_rows":
        add("rows_removed_nonzero", len(after) < len(before), removed=int(len(before) - len(after)))
    elif op == "drop_column":
        column = params.get("column")
        add("column_absent", column not in after.columns, column=column)
    elif op in {"impute", "impute_knn"}:
        columns = params.get("columns") if isinstance(params.get("columns"), list) else [params.get("column")]
        allow_missing = params.get("on_all_missing") == "leave" or params.get("on_unfilled") == "keep"
        for column in [item for item in columns if item]:
            if column not in after.columns:
                add("column_present", False, column=column)
                continue
            blanks = sum(1 for _ in _present_text(after[column]))
            total = int(after[column].notna().sum())
            remaining = total - blanks
            add("no_missing_left", bool(allow_missing or remaining == 0), column=column, remaining=remaining)
    elif op == "parse_datetime":
        column = params.get("column")
        if column in after.columns:
            import datetime as _dt

            values = [value for value in after[column].tolist() if not (value is None or value is pd.NA)]
            parsed = all(isinstance(value, (_dt.datetime, pd.Timestamp)) for value in values)
            add("datetime_values", parsed, column=column, dtype=str(after[column].dtype))

    ok = all(check["ok"] for check in checks)
    return {
        "step_id": step_id,
        "op": op,
        "ok": ok,
        "checks": checks,
    }


def require_postconditions(results: list[dict[str, Any]]) -> None:
    failures = [result for result in results if not result["ok"]]
    if not failures:
        return
    fail(
        "postcondition_failed",
        "an operation did not produce the effect it declared",
        steps=[
            {
                "step_id": item["step_id"],
                "op": item["op"],
                "failed": [check for check in item["checks"] if not check["ok"]],
            }
            for item in failures
        ],
        guidance="fix the plan or split the step; a residual left in the column is a different, waivable finding",
    )