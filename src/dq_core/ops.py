from __future__ import annotations

import datetime as dt
import decimal
import re
import unicodedata
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import knn as knn_core
from .cell_text import classify_numeric_text, is_sentinel
from .column_contract import amplification, duplicate_delta, evaluate_postcondition
from .contracts import OPS
from .dates import analyze_date_format
from .errors import fail
from .near_duplicate import RATIO_RTOL, detect_near_duplicates
from .patch import PatchArtifact, PatchCapture, apply_step_patch
from .table import DataState, canonical_cell, diff_frames
from .util import sha256_json


@dataclass
class StepResult:
    state: DataState
    scope_hit_count: int
    scope_rid_digest: str
    diff_summary: dict[str, Any]


def _values(series: pd.Series) -> pd.Series:
    return series.map(lambda value: canonical_cell(value))


def evaluate_conditions(frame: pd.DataFrame, conditions: list[dict[str, Any]], mode: str = "all") -> pd.Series:
    masks: list[pd.Series] = []
    for condition in conditions:
        column = condition["column"]
        if column not in frame.columns:
            fail("missing_column", "scope refers to a missing column", column=column)
        series = frame[column]
        operator = condition["op"]
        value = condition.get("value")
        if operator == "is_null":
            mask = series.isna()
        elif operator == "is_not_null":
            mask = series.notna()
        elif operator == "equals":
            target = canonical_cell(value)
            mask = _values(series).eq(target)
        elif operator == "not_equals":
            target = canonical_cell(value)
            mask = _values(series).ne(target)
        elif operator == "in":
            targets = {canonical_cell(item) for item in value}
            mask = _values(series).isin(targets)
        else:
            fail("invalid_scope", "unsupported condition operator", operator=operator)
        masks.append(mask.fillna(False))
    if not masks:
        fail("invalid_scope", "predicate has no conditions")
    result = masks[0]
    for mask in masks[1:]:
        result = (result & mask) if mode == "all" else (result | mask)
    return result.astype(bool)


def scope_mask(frame: pd.DataFrame, scope: dict[str, Any]) -> pd.Series:
    kind = scope["kind"]
    if kind == "all":
        return pd.Series(True, index=frame.index)
    if kind == "rids":
        requested = set(scope["rids"])
        present = set(int(value) for value in frame["_rid"].tolist())
        missing = sorted(requested - present)
        if missing:
            fail("scope_drift", "requested _rid values are not present", missing=missing[:20])
        return frame["_rid"].isin(requested)
    if kind == "predicate":
        return evaluate_conditions(frame, scope["conditions"], scope.get("mode", "all"))
    fail("invalid_scope", "unknown scope")


def check_preconditions(frame: pd.DataFrame, preconditions: list[dict[str, Any]]) -> None:
    for precondition in preconditions:
        kind = precondition["kind"]
        if kind == "column_exists":
            if precondition["column"] not in frame.columns:
                fail("precondition_failed", "column does not exist", column=precondition["column"])
        elif kind == "row_count_leq":
            if len(frame) > precondition["value"]:
                fail("precondition_failed", "row count exceeds limit", actual=len(frame), limit=precondition["value"])
        elif kind == "unique":
            columns = precondition["columns"]
            missing = [column for column in columns if column not in frame.columns]
            if missing:
                fail("precondition_failed", "columns do not exist", columns=missing)
            if frame.duplicated(subset=columns).any():
                fail("precondition_failed", "columns are not unique", columns=columns)
        else:
            fail("invalid_precondition", "unsupported precondition")


def _require_column(frame: pd.DataFrame, column: str) -> None:
    if column not in frame.columns:
        fail("missing_column", "column does not exist", column=column)


def _set_column(frame: pd.DataFrame, column: str, values: pd.Series) -> None:
    frame[column] = values


def _typed_scalar(schema: dict[str, str], column: str, value: Any, op: str) -> Any:
    if value is None:
        return None
    logical = schema.get(column, "string")
    if logical == "string":
        if not isinstance(value, str):
            fail("type_mismatch", "string columns require a string value", op=op, column=column, value_type=type(value).__name__)
        return value
    if logical == "int64":
        if not isinstance(value, int) or isinstance(value, bool):
            fail("type_mismatch", "int64 columns require an integer value", op=op, column=column, value_type=type(value).__name__)
        return value
    if logical == "boolean":
        if not isinstance(value, bool):
            fail("type_mismatch", "boolean columns require a boolean value", op=op, column=column, value_type=type(value).__name__)
        return value
    if logical.startswith("decimal[") and logical.endswith("]"):
        try:
            number = decimal.Decimal(str(value))
        except decimal.InvalidOperation:
            fail("type_mismatch", "decimal columns require a finite decimal value", op=op, column=column)
        if not number.is_finite():
            fail("type_mismatch", "decimal columns require a finite decimal value", op=op, column=column)
        scale = int(logical[len("decimal["):-1])
        if number.as_tuple().exponent < -scale:
            fail("precision_loss", "value has more decimals than the column scale", op=op, column=column, scale=scale)
        return number.quantize(decimal.Decimal(1).scaleb(-scale))
    if logical.startswith("datetime"):
        if not isinstance(value, str):
            fail("type_mismatch", "datetime columns require an ISO datetime string", op=op, column=column)
        try:
            parsed = dt.datetime.fromisoformat(value)
        except ValueError:
            fail("type_mismatch", "datetime columns require an ISO datetime string", op=op, column=column, value=value[:80])
        if parsed.tzinfo is None:
            fail("timezone_required", "datetime values require an explicit offset", op=op, column=column)
        if logical.startswith("datetime[") and logical.endswith("]"):
            tz_name = logical[len("datetime["):-1]
            try:
                zone = ZoneInfo(tz_name)
            except Exception:
                fail("invalid_timezone", "column timezone is not available", column=column, timezone=tz_name)
            return parsed.astimezone(zone)
        return parsed
    fail("unsupported_column_type", "operation does not support this logical column type", op=op, column=column, logical_type=logical)


def cast_type(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    target = params["to"]
    _require_column(frame, column)
    values = frame.loc[mask, column]
    non_null = values[values.notna()]
    if target in {"int64", "decimal"} and non_null.map(lambda value: isinstance(value, str) and re.fullmatch(r"0\d+", value) is not None).any():
        fail("identifier_like_value", "numeric cast would remove leading zeros", column=column)
    if target == "string":
        converted = values.map(lambda value: None if pd.isna(value) else str(value))
        schema[column] = "string"
    elif target == "int64":
        def as_int(value: Any) -> int:
            if not isinstance(value, str) or not re.fullmatch(r"[+-]?\d+", value):
                fail("cast_failed", "value is not an integer", column=column, value=repr(value)[:80])
            return int(value)

        converted = values.map(as_int)
        if converted.isna().any() and values.notna().any():
            fail("cast_failed", "integer conversion produced nulls", column=column)
        converted = converted.astype("Int64")
        schema[column] = "int64"
    elif target == "decimal":
        scale = params.get("scale", 2)
        quantizer = decimal.Decimal(1).scaleb(-scale)

        def as_decimal(value: Any) -> decimal.Decimal:
            try:
                number = decimal.Decimal(str(value))
            except decimal.InvalidOperation:
                fail("cast_failed", "value is not a decimal", column=column, value=repr(value)[:80])
            if not number.is_finite():
                fail("cast_failed", "value is not a finite decimal", column=column, value=repr(value)[:80])
            if number.as_tuple().exponent < -scale:
                fail("precision_loss", "value has more decimals than the declared scale", column=column, value=str(value), scale=scale)
            try:
                return number.quantize(quantizer)
            except decimal.InvalidOperation:
                fail("cast_failed", "decimal cannot be represented at the declared scale", column=column, value=str(value), scale=scale)

        converted = values.map(lambda value: None if pd.isna(value) else as_decimal(value))
        schema[column] = f"decimal[{scale}]"
    elif target == "boolean":
        mapping = {"true": True, "false": False, "1": True, "0": False}

        def as_bool(value: Any) -> bool:
            key = str(value).strip().lower()
            if key not in mapping:
                fail("cast_failed", "value is not a strict boolean", column=column, value=repr(value)[:80])
            return mapping[key]

        converted = values.map(lambda value: None if pd.isna(value) else as_bool(value)).astype("boolean")
        schema[column] = "boolean"
    elif target == "datetime":
        def as_datetime(value: Any) -> dt.datetime:
            try:
                parsed = dt.datetime.fromisoformat(str(value))
            except ValueError:
                fail("cast_failed", "value is not an ISO datetime", column=column, value=str(value)[:80])
            if parsed.tzinfo is None:
                fail("timezone_required", "datetime cast requires an explicit offset", column=column, value=str(value)[:80])
            return parsed

        converted = values.map(lambda value: None if pd.isna(value) else as_datetime(value))
        schema[column] = "datetime"
    else:
        fail("invalid_params", "unsupported cast target")
    frame.loc[mask, column] = converted


def standardize_missing(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    sentinels = set(params["sentinels"])
    replacement = params.get("replacement")
    if replacement == "empty":
        replacement = ""
    if schema.get(column, "string") != "string" and replacement is not None:
        fail("type_mismatch", "non-string columns can only standardize missing values to null", column=column, logical_type=schema.get(column))

    def replace(value: Any) -> Any:
        if value is None or pd.isna(value):
            return value
        return replacement if str(value).strip() in sentinels else value

    frame.loc[mask, column] = frame.loc[mask, column].map(replace)
    if schema.get(column) == "string" and replacement is None:
        schema[column] = "string"


def normalize_text(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    operations = params["operations"]

    def normalize(value: Any) -> Any:
        if value is None or pd.isna(value):
            return value
        if not isinstance(value, str):
            fail("type_mismatch", "normalize_text requires string values", column=column)
        result = value
        if "nfkc" in operations:
            result = unicodedata.normalize("NFKC", result)
        if "strip" in operations:
            result = result.strip()
        if "casefold" in operations:
            result = result.casefold()
        if "collapse_ws" in operations:
            result = re.sub(r"\s+", " ", result)
        return result

    frame.loc[mask, column] = frame.loc[mask, column].map(normalize)
    schema[column] = "string"


NUMBER_IN_TEXT = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def _is_missing_cell(value: Any) -> bool:
    if value is None or value is pd.NA:
        return True
    return isinstance(value, float) and pd.isna(value)


def _number_text(value: float) -> str:
    """Shortest exact decimal text for a parsed number."""
    return format(decimal.Decimal(str(value)).normalize(), "f")


def extract_number(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    """Keep the number inside a text cell and drop everything around it."""
    pattern = re.compile(params["pattern"]) if params.get("pattern") else NUMBER_IN_TEXT
    on_unparsed = params.get("on_unparsed", "keep")
    for column in params["columns"]:
        _require_column(frame, column)

        def one(value: Any) -> Any:
            if _is_missing_cell(value):
                return value
            kind = classify_numeric_text(value)
            if kind in {"missing", "clean", "ambiguous", "date_like"}:
                return value
            if kind != "extractable":
                if on_unparsed == "null":
                    return None
                if on_unparsed == "error":
                    fail("unparsable_cell", "cell does not contain a number", column=column)
                return value
            match = pattern.search(str(value))
            if match is not None:
                raw = match.group(1) if match.re.groups and match.group(1) is not None else match.group(0)
                try:
                    return _number_text(float(raw))
                except ValueError:
                    pass
            if on_unparsed == "null":
                return None
            if on_unparsed == "error":
                fail("unparsable_cell", "cell does not contain a number", column=column)
            return value

        frame.loc[mask, column] = frame.loc[mask, column].map(one)


def canonicalize_categories(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> dict[str, Any]:
    """Rewrite minority spellings to their group's dominant spelling.

    This is *not* ``normalize_text(casefold)``.  Case-folded text is used only
    as a comparison key; the replacement value is an existing spelling taken
    from the same column.  Cells already using the dominant spelling are not
    rewritten, so the change count reflects the real number of variants.
    """
    from collections import Counter

    column = params["column"]
    _require_column(frame, column)
    series = frame.loc[mask, column]
    groups: dict[str, list[str]] = {}
    for value in series.tolist():
        if not isinstance(value, str):
            continue
        text = value
        if text.strip() == "":
            continue
        key = re.sub(r"\s+", " ", text.strip().casefold())
        groups.setdefault(key, []).append(text)
    mapping: dict[str, str] = {}
    details: list[dict[str, Any]] = []
    ties: list[dict[str, Any]] = []
    for key, values in groups.items():
        counts = Counter(values)
        if len(counts) <= 1:
            continue
        ordered = counts.most_common()
        if len(ordered) > 1 and ordered[0][1] == ordered[1][1]:
            ties.append({
                "key": key,
                "counts": {value: count for value, count in ordered[:5]},
            })
            continue
        target = ordered[0][0]
        for value, count in ordered:
            if value != target:
                mapping[value] = target
                details.append({"from": value, "to": target, "count": count, "key": key})
    if ties:
        fail(
            "ambiguous_majority",
            "no spelling has a strict majority; a human must choose the canonical form",
            column=column,
            tie_groups=ties[:5],
        )
    if not mapping:
        fail("no_effect", "no minority spelling exists in this scope", column=column)
    frame.loc[mask, column] = series.map(lambda value: mapping.get(value, value) if isinstance(value, str) else value)
    schema[column] = "string"
    details.sort(key=lambda item: (-item["count"], item["from"]))
    return {
        "column": column,
        "mapped_values": len(mapping),
        "groups": details[:20],
        "group_count": len(details),
        "tie_groups": [],
    }


def _blank_text(series: pd.Series) -> pd.Series:
    return series.map(lambda value: isinstance(value, str) and value.strip() == "")


def _numeric_share(series: pd.Series) -> float:
    if len(series) == 0:
        return 1.0
    parsed = pd.to_numeric(series, errors="coerce")
    return float(parsed.notna().mean())


def impute(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    """Fill the empty cells of a column with a reference derived from itself."""
    method = params["method"]
    on_all_missing = params.get("on_all_missing", "error")
    for column in params["columns"]:
        _require_column(frame, column)
        series = frame[column]
        missing = series.isna() | _blank_text(series)
        present = series[~missing]
        if method != "constant":
            present = present[~present.map(is_sentinel)]
        if len(present) == 0:
            if on_all_missing == "keep":
                continue
            fail("all_missing_column", "column has no value to derive a reference from", column=column)
        if method == "constant":
            reference = params["value"]
        elif method == "median":
            if _numeric_share(present) < 0.99:
                fail("type_mismatch", "median imputation needs a numeric column", column=column)
            reference = _number_text(float(pd.to_numeric(present, errors="coerce").median()))
        else:
            counts = present.astype(str).value_counts()
            tied = sorted(str(value) for value in counts[counts == counts.max()].index)
            reference = tied[0]
        target = mask & missing
        if not bool(target.any()):
            continue
        frame.loc[target, column] = reference

_STRICT_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _strict_text_number(value: Any) -> float | None:
    """Parse a cell as one number, or return None. Never guesses a prefix."""
    if value is None or value is pd.NA:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or is_sentinel(text) or not _STRICT_NUMBER.match(text):
            return None
    else:
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            return None
        text = str(value)
        if not _STRICT_NUMBER.match(text):
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _observed_scale(series: pd.Series) -> int:
    scale = 0
    for value in series.tolist():
        if not isinstance(value, str):
            continue
        text = value.strip()
        if "." not in text or "e" in text.lower():
            continue
        scale = max(scale, len(text.split(".", 1)[1]))
    return min(scale, 12)


def _render_imputed(value: float, logical: str, scale: int) -> Any:
    """Write an imputed number back in the column's own declared representation."""
    if logical == "string":
        quantized = decimal.Decimal(str(value)).quantize(
            decimal.Decimal(1).scaleb(-scale), rounding=decimal.ROUND_HALF_EVEN
        )
        return format(quantized, "f")
    if logical.startswith("decimal["):
        own_scale = int(logical[len("decimal["):-1])
        return decimal.Decimal(str(value)).quantize(
            decimal.Decimal(1).scaleb(-own_scale), rounding=decimal.ROUND_HALF_EVEN
        )
    if logical == "int64":
        if float(value) != float(int(value)):
            fail("knn_non_integral_result", "an integer column received a fractional estimate; cast the column to decimal first", value=float(value))
        return int(value)
    fail("unsupported_column_type", "impute_knn cannot write this column type", logical_type=logical)


def impute_knn(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series, *, seed_text: str) -> dict[str, Any]:
    """Fill missing cells of one column with a deterministic KNN estimate.

    Only cells that are already missing can change; every other cell and every
    other column is left untouched.
    """
    column = params["column"]
    _require_column(frame, column)
    feature_columns = list(params["feature_columns"])
    for name in feature_columns:
        _require_column(frame, name)
        if name == column:
            fail("invalid_params", "the target column cannot also be a feature column", column=column)

    logical = schema.get(column, "string")
    if logical != "string" and logical != "int64" and not logical.startswith("decimal["):
        fail("unsupported_column_type", "impute_knn supports string, int64 or decimal targets", column=column, logical_type=logical)

    n = len(frame)
    target = np.empty(n, dtype=np.float64)
    target_missing = 0
    target_sentinel = 0
    target_unparsable = 0
    raw_target = frame[column]
    for position, value in enumerate(raw_target.tolist()):
        if value is None or (not isinstance(value, str) and pd.isna(value)):
            target[position] = np.nan
            target_missing += 1
            continue
        if isinstance(value, str) and value.strip() == "":
            target[position] = np.nan
            target_missing += 1
            continue
        if isinstance(value, str) and is_sentinel(value.strip()):
            target[position] = np.nan
            target_sentinel += 1
            continue
        parsed = _strict_text_number(value)
        if parsed is None:
            target[position] = np.nan
            target_unparsable += 1
            continue
        target[position] = parsed

    features = np.empty((n, len(feature_columns)), dtype=np.float64)
    feature_sentinel = 0
    feature_unparsable = 0
    feature_missing = 0
    for index, name in enumerate(feature_columns):
        for position, value in enumerate(frame[name].tolist()):
            if value is None or (not isinstance(value, str) and pd.isna(value)):
                features[position, index] = np.nan
                feature_missing += 1
                continue
            if isinstance(value, str) and value.strip() == "":
                features[position, index] = np.nan
                feature_missing += 1
                continue
            if isinstance(value, str) and is_sentinel(value.strip()):
                features[position, index] = np.nan
                feature_sentinel += 1
                continue
            parsed = _strict_text_number(value)
            if parsed is None:
                features[position, index] = np.nan
                feature_unparsable += 1
                continue
            features[position, index] = parsed

    tie_ids = frame["_rid"].to_numpy(dtype=np.int64)
    fit_mask = np.ones(n, dtype=bool)
    apply_mask = mask.reindex(frame.index).fillna(False).to_numpy(dtype=bool)

    filled, stats = knn_core.impute(
        features,
        target,
        fit_mask,
        apply_mask,
        tie_ids,
        n_neighbors=int(params.get("n_neighbors", 5)),
        standardize=str(params.get("standardize", "none")),
        min_overlap=int(params.get("min_overlap", 1)),
    )

    unfilled = int(stats["unfilled_no_overlap_count"]) + int(stats["unfilled_insufficient_donors_count"])
    if unfilled and params.get("on_unfilled", "skip") == "error":
        fail("knn_unfilled_receivers", "some receivers could not get enough neighbours", unfilled=unfilled)

    scale = _observed_scale(raw_target)
    written = 0
    for position in np.flatnonzero(~np.isnan(filled)):
        frame.at[frame.index[position], column] = _render_imputed(float(filled[position]), logical, scale)
        written += 1

    holdout = knn_core.holdout_error(
        features,
        target,
        fit_mask,
        apply_mask,
        tie_ids,
        n_neighbors=int(params.get("n_neighbors", 5)),
        standardize=str(params.get("standardize", "none")),
        min_overlap=int(params.get("min_overlap", 1)),
        holdout_percent=5,
        seed_text=seed_text,
    )

    return {
        "column": column,
        "logical_type": logical,
        "output_scale": scale,
        "n_neighbors": int(params.get("n_neighbors", 5)),
        "standardize": str(params.get("standardize", "none")),
        "min_overlap": int(params.get("min_overlap", 1)),
        "fit_scope": "all",
        "fit_row_count": n,
        "feature_columns": feature_columns,
        "written_cells": written,
        "input_masking": {
            "target_missing": target_missing,
            "target_sentinel": target_sentinel,
            "target_unparsable": target_unparsable,
            "feature_missing": feature_missing,
            "feature_sentinel": feature_sentinel,
            "feature_unparsable": feature_unparsable,
        },
        "knn": stats,
        "holdout": holdout,
    }


def parse_datetime(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    try:
        timezone = ZoneInfo(params["timezone"])
    except Exception:
        fail("invalid_timezone", "timezone is not available", timezone=params["timezone"])
    date_format = params["format"]
    assessment = analyze_date_format(date_format)
    if assessment.blocking_issues:
        fail(
            "date_format_uncertain",
            "date format is not deterministic or not supported without human confirmation",
            column=column,
            format=date_format,
            issues=list(assessment.blocking_issues),
        )

    def parse(value: Any) -> Any:
        if value is None or pd.isna(value):
            return value
        if isinstance(value, dt.datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone)
        try:
            parsed = dt.datetime.strptime(str(value), date_format)
        except ValueError:
            fail("parse_failed", "value does not match the declared datetime format", column=column, value=str(value)[:80], format=date_format)
        return parsed.replace(tzinfo=timezone)

    frame.loc[mask, column] = frame.loc[mask, column].map(parse)
    schema[column] = f"datetime[{params['timezone']}]"


def map_categories(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    mapping = params["mapping"]
    unmapped = params.get("unmapped", "keep")
    protected = sorted({value for pair in mapping.items() for value in pair if is_sentinel(value)})
    if protected:
        fail("protected_sentinel", "map_categories may not rewrite a missing sentinel; use standardize_missing", column=column, values=protected[:20])

    def map_value(value: Any) -> Any:
        if value is None or pd.isna(value):
            return value
        key = str(value)
        if key in mapping:
            return mapping[key]
        if unmapped == "error":
            fail("unmapped_category", "category has no explicit mapping", column=column, value=key[:80])
        if unmapped == "null":
            return None
        return value

    frame.loc[mask, column] = frame.loc[mask, column].map(map_value)
    schema[column] = "string"


def convert_unit(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    try:
        factor = decimal.Decimal(params["factor"])
        offset = decimal.Decimal(params.get("offset", "0"))
    except decimal.InvalidOperation:
        fail("invalid_params", "factor and offset must be decimal strings", column=column)
    if not factor.is_finite() or not offset.is_finite() or factor == 0:
        fail("invalid_params", "factor must be finite and non-zero; offset must be finite", column=column)
    output_scale = params.get("output_scale", 6)
    quantizer = decimal.Decimal(1).scaleb(-output_scale)

    def convert(value: Any) -> Any:
        if value is None or pd.isna(value):
            return value
        try:
            number = decimal.Decimal(str(value))
        except decimal.InvalidOperation:
            fail("conversion_failed", "value is not numeric", column=column, value=repr(value)[:80])
        if not number.is_finite():
            fail("conversion_failed", "value is not a finite number", column=column, value=repr(value)[:80])
        result = number * factor + offset
        if not result.is_finite():
            fail("conversion_failed", "conversion produced a non-finite number", column=column, value=repr(value)[:80])
        try:
            return result.quantize(quantizer)
        except decimal.InvalidOperation:
            fail("conversion_failed", "conversion cannot be represented at the declared scale", column=column, value=repr(value)[:80])

    frame.loc[mask, column] = frame.loc[mask, column].map(convert)
    schema[column] = f"decimal[{output_scale}]"


def fill_constant(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    target = mask & frame[column].isna()
    value = _typed_scalar(schema, column, params.get("value"), "fill_constant")
    frame.loc[target, column] = value
    if schema.get(column) == "string" and value is not None:
        schema[column] = "string"


def set_cell(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> None:
    column = params["column"]
    _require_column(frame, column)
    value = _typed_scalar(schema, column, params.get("value"), "set_cell")
    frame.loc[mask, column] = value


def drop_duplicates(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> tuple[pd.DataFrame, dict[str, str]]:
    keys = params["keys"]
    for key in keys:
        _require_column(frame, key)
    scoped = frame.loc[mask]
    duplicated = scoped.duplicated(subset=keys, keep=params.get("keep", "first"))
    drop_index = scoped.index[duplicated]
    return frame.drop(index=drop_index).reset_index(drop=True), schema


def _verify_near_duplicate_evidence(frame: pd.DataFrame, step: dict[str, Any], evidence: dict[str, dict[str, Any]]) -> None:
    record = next((item for item in evidence.values() if item.get("kind") == "near_duplicate_analysis"), None)
    if record is None:
        fail("evidence_required", "near-duplicate removal needs near_duplicate_analysis evidence")
    payload = record.get("payload", {})
    declared = float(step["params"]["factor"])
    evidenced = payload.get("factor")
    if not isinstance(evidenced, (int, float)) or isinstance(evidenced, bool):
        fail("evidence_mismatch", "near-duplicate evidence has no factor")
    if abs(declared - float(evidenced)) > 1e-9 * max(1.0, abs(float(evidenced))):
        fail("evidence_mismatch", "declared factor does not match the evidence", declared=declared, evidenced=evidenced)
    expected = [tuple(int(value) for value in pair) for pair in payload.get("pairs", [])]
    present = {int(value) for value in frame["_rid"].tolist()}
    live = [pair for pair in expected if pair[0] in present and pair[1] in present]
    if len(live) != len(expected):
        fail("evidence_stale", "a base or copy row disappeared since detection", missing=len(expected) - len(live))
    scan = detect_near_duplicates(frame)
    if scan.pairs != live:
        fail("evidence_stale", "near-duplicate structure changed since detection")


def drop_near_duplicates(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> tuple[pd.DataFrame, dict[str, str]]:
    if not bool(mask.all()):
        fail("invalid_scope", "near-duplicate removal only supports scope=all")
    scan = detect_near_duplicates(frame)
    if scan.factor is None or not scan.pairs:
        fail("scope_anomaly", "no near-duplicate rows match the declared structure")
    factor = float(params["factor"])
    if abs(scan.factor - factor) > RATIO_RTOL * max(1.0, factor):
        fail("evidence_mismatch", "near-duplicate factor changed", expected=factor, actual=scan.factor)
    suspects = set(scan.suspect_rids)
    return frame.loc[~frame["_rid"].isin(suspects)].reset_index(drop=True), schema


def drop_rows(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> tuple[pd.DataFrame, dict[str, str]]:
    return frame.loc[~mask].reset_index(drop=True), schema


def drop_column(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> tuple[pd.DataFrame, dict[str, str]]:
    if not bool(mask.all()):
        fail("invalid_scope", "drop_column only supports scope=all")
    column = params["column"]
    _require_column(frame, column)
    next_schema = dict(schema)
    next_schema.pop(column, None)
    return frame.drop(columns=[column]), next_schema


def add_flag(frame: pd.DataFrame, schema: dict[str, str], params: dict[str, Any], mask: pd.Series) -> tuple[pd.DataFrame, dict[str, str]]:
    if not bool(mask.all()):
        fail("invalid_scope", "add_flag only supports scope=all")
    name = params["name"]
    if name in frame.columns or name == "_rid":
        fail("column_conflict", "flag column already exists", column=name)
    flag = evaluate_conditions(frame, params["conditions"], params.get("mode", "all"))
    next_frame = frame.copy(deep=True)
    next_frame[name] = flag.astype(bool)
    next_schema = dict(schema)
    next_schema[name] = "boolean"
    return next_frame, next_schema


def _changed_by_column(before: pd.DataFrame, after: pd.DataFrame, columns: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for column in columns:
        left = before[column]
        right = after[column]
        different = ~(left.eq(right) | (left.isna() & right.isna()))
        result[column] = int(different.sum())
    return result


def _evidence_problem_limits(step: dict[str, Any], evidence: dict[str, dict[str, Any]]) -> dict[str, int]:
    kind = "format_parse_analysis" if step["op"] == "extract_number" else "missingness_analysis"
    for evidence_id in step["evidence_ids"]:
        record = evidence.get(evidence_id)
        if not record or record.get("kind") != kind:
            continue
        stats_by_column = record.get("payload", {}).get("columns", {})
        limits: dict[str, int] = {}
        declared = step["params"].get("columns")
        if not isinstance(declared, list):
            declared = [step["params"].get("column")]
        for column in declared:
            stats = stats_by_column.get(column)
            if not isinstance(stats, dict):
                continue
            if step["op"] == "extract_number":
                limits[column] = int(stats.get("extractable", 0))
            else:
                limits[column] = int(stats.get("null_count", 0)) + int(stats.get("empty_count", 0))
        return limits
    return {}


def validate_step_evidence(step: dict[str, Any], evidence: dict[str, dict[str, Any]], base_version: str, base_manifest_hash: str) -> list[dict[str, Any]]:
    spec = OPS[step["op"]]
    records = []
    for evidence_id in step["evidence_ids"]:
        record = evidence.get(evidence_id)
        if record is None:
            fail("evidence_not_found", "evidence id does not exist", evidence_id=evidence_id)
        if record.get("base_version") != base_version or record.get("base_manifest_sha256") != base_manifest_hash:
            fail("evidence_stale", "evidence belongs to another base version", evidence_id=evidence_id)
        records.append(record)
    flags: list[dict[str, Any]] = []
    for kind in spec.evidence_kinds:
        candidates = [record for record in records if record.get("kind") == kind]
        if not candidates:
            fail("evidence_required", "operation requires evidence", op=step["op"], kind=kind)
        payload = candidates[0].get("payload", {})
        column = step["params"].get("column")
        targets = list(step["params"].get("columns", [])) if "columns" in step["params"] else ([column] if column else [])
        if kind == "format_parse_analysis":
            stats_by_column = payload.get("columns", {})
            for target in targets:
                stats = stats_by_column.get(target)
                if not isinstance(stats, dict):
                    fail("evidence_mismatch", "format evidence does not cover a target column", column=target)
                if step["op"] == "extract_number" and int(stats.get("extractable", 0)) <= 0:
                    fail("evidence_mismatch", "format evidence has no extractable cells for a target column", column=target)
        if kind == "missingness_analysis":
            stats_by_column = payload.get("columns", {})
            for target in targets:
                stats = stats_by_column.get(target)
                if not isinstance(stats, dict):
                    fail("evidence_mismatch", "missingness evidence does not cover a target column", column=target)
                if step["op"] == "impute" and int(stats.get("null_count", 0)) + int(stats.get("empty_count", 0)) <= 0:
                    fail("evidence_mismatch", "missingness evidence has no missing cells for a target column", column=target)
        if kind == "duplicate_key_analysis" and list(payload.get("keys", [])) != list(step["params"].get("keys", [])):
            fail("evidence_mismatch", "duplicate evidence is for different keys")
        if kind == "date_format_analysis":
            if payload.get("column") != column or payload.get("format") != step["params"].get("format"):
                fail("evidence_mismatch", "date evidence does not match column/format")
            if payload.get("format_uncertain"):
                flags.append({
                    "code": "date_format_uncertain",
                    "message": "date format has unresolved interpretation risks and requires human review",
                    "evidence_id": candidates[0]["evidence_id"],
                    "issues": list(payload.get("format_issues", [])),
                })
            if payload.get("ambiguous_ratio", 0) > 0 and not payload.get("counterexamples_checked"):
                flags.append({"code": "date_order_ambiguous", "message": "date order has not been disambiguated", "evidence_id": candidates[0]["evidence_id"]})
            if payload.get("alternative_only_count", 0) > 0:
                flags.append({"code": "date_format_mixed", "message": "some values only match the alternative day/month order", "evidence_id": candidates[0]["evidence_id"], "count": int(payload.get("alternative_only_count", 0))})
            if payload.get("unparsed_count", 0) > 0:
                flags.append({"code": "date_values_unparsed", "message": "some values do not parse with the declared format", "evidence_id": candidates[0]["evidence_id"], "count": int(payload.get("unparsed_count", 0))})
            if payload.get("coverage", 0) < 1.0:
                flags.append({"code": "date_coverage_incomplete", "message": "date format evidence does not cover every non-null value", "evidence_id": candidates[0]["evidence_id"], "coverage": payload.get("coverage")})
        if kind in {"category_distribution_analysis", "unit_analysis", "missing_sentinel_analysis", "outlier_distribution_analysis"} and payload.get("column") != column:
            fail("evidence_mismatch", "evidence is for a different column")
        if kind == "category_distribution_analysis":
            observed = set(payload.get("values", {}))
            mapped = set(step["params"].get("mapping", {}))
            unknown = mapped - observed
            if unknown:
                fail("evidence_mismatch", "mapping contains values absent from the category evidence", values=sorted(unknown)[:20])
            if step["params"].get("unmapped", "keep") != "error" and observed - mapped:
                flags.append({"code": "category_unmapped", "message": "some categories have no explicit mapping", "evidence_id": candidates[0]["evidence_id"], "count": len(observed - mapped)})
        if kind == "missing_sentinel_analysis":
            expected = {str(item).strip() for item in step["params"].get("sentinels", [])}
            observed = {str(item).strip() for item in payload.get("sentinels", {})}
            if not expected.issubset(observed):
                fail("evidence_mismatch", "missing sentinel evidence does not cover the declared sentinels")
    return flags


def _replay_steps(steps: list[dict[str, Any]], artifact: PatchArtifact) -> dict[int, tuple[dict[str, Any], list[dict[str, Any]]]]:
    header_steps = artifact.header.get("steps")
    if not isinstance(header_steps, list) or len(header_steps) != len(steps):
        fail(
            "patch_plan_mismatch",
            "the approved patch does not describe every plan step",
            plan_steps=len(steps),
            patch_steps=len(header_steps) if isinstance(header_steps, list) else None,
        )
    rows_by_step: dict[int, list[dict[str, Any]]] = {}
    for row in artifact.table.to_pylist():
        step_idx = row.get("step_idx")
        if not isinstance(step_idx, int) or isinstance(step_idx, bool) or not 0 <= step_idx < len(steps):
            fail("patch_plan_mismatch", "a patch row references an unknown step", step_idx=step_idx)
        rows_by_step.setdefault(step_idx, []).append(row)
    resolved: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for step_idx, (step, meta) in enumerate(zip(steps, header_steps)):
        if not isinstance(meta, dict):
            fail("patch_plan_mismatch", "a patch step record is not an object", step_idx=step_idx)
        if (
            meta.get("step_idx") != step_idx
            or meta.get("step_id") != step["step_id"]
            or meta.get("op") != step["op"]
            or meta.get("step_hash") != sha256_json(step)
        ):
            fail("patch_plan_mismatch", "the approved patch step does not match the plan step", step_idx=step_idx, step_id=step["step_id"])
        replay_mode = meta.get("replay_mode")
        if replay_mode not in {"recompute", "patch"}:
            fail("patch_plan_mismatch", "a patch step has an unknown replay mode", step_idx=step_idx, replay_mode=replay_mode)
        declared_mode = OPS[step["op"]].replay_mode
        if declared_mode != replay_mode:
            fail(
                "replay_mode_drift",
                "the operator replay mode changed after the proposal was approved",
                step_idx=step_idx,
                op=step["op"],
                approved=replay_mode,
                current=declared_mode,
            )
        rows = rows_by_step.get(step_idx, [])
        if meta.get("cell_count") != len(rows):
            fail(
                "patch_plan_mismatch",
                "the patch row count differs from the approved step metadata",
                step_idx=step_idx,
                patched=len(rows),
                expected=meta.get("cell_count"),
            )
        if replay_mode == "patch" and not rows:
            fail("patch_step_missing", "a patch-replayed step has no cells", step_idx=step_idx, step_id=step["step_id"])
        resolved[step_idx] = (meta, rows)
    extra = set(rows_by_step) - set(range(len(steps)))
    if extra:
        fail("patch_plan_mismatch", "the patch contains rows for unknown steps", step_indices=sorted(extra))
    return resolved


def written_columns(step: dict[str, Any]) -> set[str]:
    """Columns a step declares it will write. Read-only steps return an empty set."""
    if step["op"] == "add_flag":
        return set()
    params = step["params"]
    names: set[str] = set()
    column = params.get("column")
    if isinstance(column, str):
        names.add(column)
    columns = params.get("columns")
    if isinstance(columns, list):
        names.update(str(item) for item in columns)
    return names


def run_plan(state: DataState, steps: list[dict[str, Any]], evidence: dict[str, dict[str, Any]], base_manifest_hash: str, base_version: str, patch_capture: PatchCapture | None = None, replay_patch: PatchArtifact | None = None) -> tuple[DataState, list[dict[str, Any]], list[dict[str, Any]]]:
    replay = _replay_steps(steps, replay_patch) if replay_patch is not None else None
    frame = state.frame.copy(deep=True)
    schema = dict(state.schema)
    step_stats: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    for step_idx, step in enumerate(steps):
        spec = OPS[step["op"]]
        replay_meta, replay_rows = replay[step_idx] if replay is not None else (None, [])
        replay_mode = str(replay_meta["replay_mode"]) if replay_meta is not None else spec.replay_mode
        if not spec.supported:
            fail("op_unavailable", "operation is not implemented in this safety core", op=step["op"])
        if step["op"] in {"cast_type", "parse_datetime", "convert_unit"} and step["scope"]["kind"] != "all":
            fail("column_type_scope_required", "type-changing operations must cover the whole column", op=step["op"], step_id=step["step_id"])
        flags.extend(validate_step_evidence(step, evidence, base_version, base_manifest_hash))
        check_preconditions(frame, step["preconditions"])
        mask = scope_mask(frame, step["scope"])
        hit = int(mask.sum())
        if hit == 0:
            fail("scope_anomaly", "scope matched zero rows", step_id=step["step_id"])
        scope_rid_digest = sha256_json(sorted(int(value) for value in frame.loc[mask, "_rid"].tolist()))
        before = frame.copy(deep=True)
        op = step["op"]
        params = step["params"]
        ambiguous_counts: dict[str, int] = {}
        op_stats: dict[str, Any] = {}
        if replay_mode != "patch":
            if op == "drop_near_duplicates":
                _verify_near_duplicate_evidence(frame, step, evidence)
            if op == "extract_number":
                for column in params["columns"]:
                    kinds = frame.loc[mask, column].map(classify_numeric_text)
                    count = int(kinds.isin(["ambiguous", "date_like"]).sum())
                    if count:
                        ambiguous_counts[column] = count
        if replay_meta is not None and replay_mode == "patch":
            frame = apply_step_patch(
                frame,
                step,
                replay_rows,
                step_idx,
                expected_cell_count=int(replay_meta["cell_count"]),
            )
        elif op == "cast_type":
            cast_type(frame, schema, params, mask)
        elif op == "standardize_missing":
            standardize_missing(frame, schema, params, mask)
        elif op == "normalize_text":
            normalize_text(frame, schema, params, mask)
        elif op == "extract_number":
            extract_number(frame, schema, params, mask)
        elif op == "impute":
            impute(frame, schema, params, mask)
        elif op == "impute_knn":
            op_stats = impute_knn(
                frame, schema, params, mask,
                seed_text=(
                    f"impute_knn:{params['column']}:{params.get('n_neighbors', 5)}:"
                    f"{params.get('standardize', 'none')}:{params.get('min_overlap', 1)}"
                ),
            )
        elif op == "parse_datetime":
            parse_datetime(frame, schema, params, mask)
        elif op == "map_categories":
            map_categories(frame, schema, params, mask)
        elif op == "canonicalize_categories":
            op_stats = canonicalize_categories(frame, schema, params, mask)
        elif op == "convert_unit":
            convert_unit(frame, schema, params, mask)
        elif op == "fill_constant":
            fill_constant(frame, schema, params, mask)
        elif op == "set_cell":
            set_cell(frame, schema, params, mask)
        elif op == "drop_duplicates":
            frame, schema = drop_duplicates(frame, schema, params, mask)
        elif op == "drop_near_duplicates":
            frame, schema = drop_near_duplicates(frame, schema, params, mask)
        elif op == "drop_rows":
            frame, schema = drop_rows(frame, schema, params, mask)
        elif op == "drop_column":
            frame, schema = drop_column(frame, schema, params, mask)
        elif op == "add_flag":
            frame, schema = add_flag(frame, schema, params, mask)
        else:
            fail("op_unavailable", "operation is not implemented", op=op)
        if "_rid" not in frame.columns or frame["_rid"].isna().any() or frame["_rid"].duplicated().any():
            fail("invalid_rid", "operation violated stable row identity")
        if not set(frame["_rid"].tolist()).issubset(set(before["_rid"].tolist())):
            fail("row_identity_violation", "operation introduced new rows")
        diff_table, summary = diff_frames(before, frame)
        if op == "extract_number" and ambiguous_counts:
            flags.append({
                "code": "ambiguous_numeric_text_skipped",
                "message": "ambiguous numeric text was left untouched and needs a human decision",
                "step_id": step["step_id"],
                "counts": ambiguous_counts,
            })
        if op in {"extract_number", "impute", "impute_knn"}:
            limits = _evidence_problem_limits(step, evidence)
            target_columns = params.get("columns") if isinstance(params.get("columns"), list) else [params["column"]]
            for column, changed_count in _changed_by_column(before, frame, target_columns).items():
                limit = limits.get(column)
                if limit is None:
                    fail("evidence_mismatch", "no problem count is available for a target column", column=column)
                if changed_count > limit:
                    fail("evidence_scope_exceeded", "operation changed more cells than the evidence reported", column=column, changed=changed_count, allowed=limit)
        if summary["rows_removed"] == 0 and summary["changed_cells"] == 0 and not summary["columns_added"] and not summary["columns_removed"]:
            fail("no_effect", "operation made no change", step_id=step["step_id"])
        if summary["changed_cells"]:
            if op == "map_categories":
                flags.append({
                    "code": "semantic_mapping_requires_approval",
                    "message": "category mappings change value semantics and require human review",
                    "step_id": step["step_id"],
                    "changed_cells": summary["changed_cells"],
                })
            elif op == "standardize_missing":
                flags.append({
                    "code": "missing_standardization_requires_approval",
                    "message": "missing-value standardization changes which values are treated as data and requires human review",
                    "step_id": step["step_id"],
                    "changed_cells": summary["changed_cells"],
                })
            elif op == "normalize_text":
                column = params["column"]
                before_values = before.loc[mask, column].dropna().astype(str)
                after_values = frame.loc[mask, column].dropna().astype(str)
                if after_values.nunique() < before_values.nunique():
                    flags.append({
                        "code": "text_normalization_merges_values",
                        "message": "text normalization merges distinct source values and requires human review",
                        "step_id": step["step_id"],
                        "before_distinct": int(before_values.nunique()),
                        "after_distinct": int(after_values.nunique()),
                    })
        merges_categories = op == "canonicalize_categories" or (
            op == "normalize_text" and "casefold" in (params.get("operations") or [])
        )
        if merges_categories and summary["changed_cells"]:
            amp = amplification(before, frame, params["column"], int(summary["changed_cells"]))
            entry_extra = {"amplification": amp}
            if amp["ratio"] > 1.5:
                flags.append({
                    "code": "change_amplification",
                    "message": "this step rewrote more cells than the variants it was meant to merge",
                    "step_id": step["step_id"],
                    "column": params["column"],
                    "ratio": amp["ratio"],
                    "changed_cells": amp["changed_cells"],
                    "minority_cells": amp["minority_cells"],
                    "waiver_required": amp["ratio"] > 3,
                })
        elif op == "drop_duplicates":
            entry_extra = {"duplicate_delta": duplicate_delta(before, frame, [str(item) for item in params.get("keys", [])], str(params.get("keep", "first")))}
        else:
            entry_extra = {}
        postcondition = evaluate_postcondition(step, before, frame, mask)
        if not postcondition["ok"]:
            fail(
                "postcondition_failed",
                "an operation did not produce the effect it declared",
                step_id=step["step_id"],
                op=op,
                failed=[check for check in postcondition["checks"] if not check["ok"]],
                guidance="fix the plan or split the step; a residual left in the column is a different, waivable finding",
            )
        entry = {
            "step_id": step["step_id"],
            "op": op,
            "replay_mode": replay_mode,
            "postcondition": postcondition,
            **entry_extra,
            "params": dict(params),
            "evidence_ids": list(step["evidence_ids"]),
            "scope_hit_count": hit,
            "scope_rid_digest": scope_rid_digest,
            "diff": summary,
        }
        if op_stats:
            entry["details"] = op_stats
        if op == "impute_knn" and summary["changed_cells"]:
            flags.append({
                "code": "model_based_imputation",
                "message": "KNN fills cells with values estimated from other rows and requires human review",
                "step_id": step["step_id"],
                "column": params["column"],
                "changed_cells": summary["changed_cells"],
                "fit_scope": "all",
                "n_neighbors": params.get("n_neighbors", 5),
            })
        step_stats.append(entry)
        if patch_capture is not None:
            patch_capture.add(step_idx, step, before, frame, replay_mode=replay_mode)
    literal_write_steps = [step["step_id"] for step in steps if step["op"] in {"set_cell", "fill_constant"}]
    if literal_write_steps:
        flags.append({
            "code": "literal_write_requires_approval",
            "message": "writing a literal value has no independent evidence and requires human review",
            "steps": literal_write_steps,
        })
    final = DataState(frame=frame.reset_index(drop=True), schema=schema)
    return final, step_stats, flags
