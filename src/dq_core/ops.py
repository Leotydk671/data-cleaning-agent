from __future__ import annotations

import datetime as dt
import decimal
import re
import unicodedata
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from .contracts import OPS
from .dates import analyze_date_format
from .errors import fail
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
        return replacement if str(value) in sentinels else value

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
            if step["params"].get("unmapped", "keep") != "error" and observed - mapped:
                flags.append({"code": "category_unmapped", "message": "some categories have no explicit mapping", "evidence_id": candidates[0]["evidence_id"], "count": len(observed - mapped)})
        if kind == "missing_sentinel_analysis":
            expected = set(step["params"].get("sentinels", []))
            observed = set(payload.get("sentinels", {}))
            if not expected.issubset(observed):
                fail("evidence_mismatch", "missing sentinel evidence does not cover the declared sentinels")
    return flags


def run_plan(state: DataState, steps: list[dict[str, Any]], evidence: dict[str, dict[str, Any]], base_manifest_hash: str, base_version: str) -> tuple[DataState, list[dict[str, Any]], list[dict[str, Any]]]:
    frame = state.frame.copy(deep=True)
    schema = dict(state.schema)
    step_stats: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    for step in steps:
        spec = OPS[step["op"]]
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
        if op == "cast_type":
            cast_type(frame, schema, params, mask)
        elif op == "standardize_missing":
            standardize_missing(frame, schema, params, mask)
        elif op == "normalize_text":
            normalize_text(frame, schema, params, mask)
        elif op == "parse_datetime":
            parse_datetime(frame, schema, params, mask)
        elif op == "map_categories":
            map_categories(frame, schema, params, mask)
        elif op == "convert_unit":
            convert_unit(frame, schema, params, mask)
        elif op == "fill_constant":
            fill_constant(frame, schema, params, mask)
        elif op == "set_cell":
            set_cell(frame, schema, params, mask)
        elif op == "drop_duplicates":
            frame, schema = drop_duplicates(frame, schema, params, mask)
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
        step_stats.append({
            "step_id": step["step_id"],
            "op": op,
            "params": dict(params),
            "evidence_ids": list(step["evidence_ids"]),
            "scope_hit_count": hit,
            "scope_rid_digest": scope_rid_digest,
            "diff": summary,
        })
    literal_write_steps = [step["step_id"] for step in steps if step["op"] in {"set_cell", "fill_constant"}]
    if literal_write_steps:
        flags.append({
            "code": "literal_write_requires_approval",
            "message": "writing a literal value has no independent evidence and requires human review",
            "steps": literal_write_steps,
        })
    final = DataState(frame=frame.reset_index(drop=True), schema=schema)
    return final, step_stats, flags
