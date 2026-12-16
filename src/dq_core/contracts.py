from __future__ import annotations

import decimal
import math
import re
from dataclasses import dataclass
from typing import Any

from .errors import fail


PROTOCOL_VERSION = "dq.worker.v1"
PLAN_VERSION = 1
ENGINE_VERSION = "0.1.0"
OPSET_VERSION = "ops.v1"

# The model-visible domain tools. `commit_plan` is deliberately absent: the
# host commits an approved proposal through HostControl, not through a model call.
MODEL_TOOLS = (
    "inspect",
    "profile",
    "detect",
    "propose_plan",
    "verify",
)
HOST_TOOLS = ("ask_user",)
FORBIDDEN_TOOLS = ("bash", "shell", "exec", "read", "write", "edit", "web", "network", "fetch")

GENERATED_EVIDENCE_KINDS = frozenset({
    "missing_sentinel_analysis",
    "missingness_analysis",
    "format_parse_analysis",
    "date_format_analysis",
    "category_distribution_analysis",
    "duplicate_key_analysis",
    "near_duplicate_analysis",
})

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_ .\-\u4e00-\u9fff]*$")
VERSION_ID = re.compile(r"^v_[0-9a-f]{12,64}$")
PROPOSAL_ID = re.compile(r"^prop_[0-9a-f]{12,64}$")
EVIDENCE_ID = re.compile(r"^ev_[0-9a-f]{12,64}$")


@dataclass(frozen=True)
class OpSpec:
    risk: str
    evidence_kinds: tuple[str, ...] = ()
    destructive: bool = False
    semantic: bool = False
    supported: bool = True
    replay_mode: str = "recompute"


OPS: dict[str, OpSpec] = {
    "cast_type": OpSpec("R1", semantic=True),
    "standardize_missing": OpSpec("R1", ("missing_sentinel_analysis",), semantic=True),
    "normalize_text": OpSpec("R1"),
    "parse_datetime": OpSpec("R1", ("date_format_analysis",), semantic=True),
    "map_categories": OpSpec("R2", ("category_distribution_analysis",), semantic=True),
    "canonicalize_categories": OpSpec("R2", ("category_distribution_analysis",), semantic=True),
    "convert_unit": OpSpec("R2", ("unit_analysis",), semantic=True),
    "fill_constant": OpSpec("R3"),
    "set_cell": OpSpec("R3"),
    "handle_outliers": OpSpec("R3", ("outlier_distribution_analysis",), semantic=True, supported=False),
    "drop_duplicates": OpSpec("R4", ("duplicate_key_analysis",), destructive=True),
    "drop_near_duplicates": OpSpec("R4", ("near_duplicate_analysis",), destructive=True),
    "drop_rows": OpSpec("R4", destructive=True),
    "drop_column": OpSpec("R5", destructive=True),
    "add_flag": OpSpec("R0"),
    "extract_number": OpSpec("R2", ("format_parse_analysis",), semantic=True),
    "impute": OpSpec("R3", ("missingness_analysis",), semantic=True),
    "impute_knn": OpSpec("R3", ("missingness_analysis",), semantic=True, replay_mode="patch"),
}

PARAM_KEYS: dict[str, set[str]] = {
    "cast_type": {"column", "to", "scale"},
    "standardize_missing": {"column", "sentinels", "replacement"},
    "normalize_text": {"column", "operations"},
    "parse_datetime": {"column", "format", "timezone"},
    "map_categories": {"column", "mapping", "unmapped"},
    "canonicalize_categories": {"column"},
    "convert_unit": {"column", "factor", "offset", "output_scale"},
    "handle_outliers": {"column", "method", "threshold", "action"},
    "drop_duplicates": {"keys", "keep"},
    "drop_near_duplicates": {"factor"},
    "drop_rows": set(),
    "drop_column": {"column"},
    "fill_constant": {"column", "value"},
    "set_cell": {"column", "value"},
    "add_flag": {"name", "conditions", "mode"},
    "extract_number": {"columns", "pattern", "on_unparsed"},
    "impute": {"columns", "method", "value", "fit_scope", "on_all_missing"},
    "impute_knn": {"column", "feature_columns", "n_neighbors", "standardize", "min_overlap", "fit_scope", "on_unfilled"},
}

FORBIDDEN_KEYS = {
    "row_start",
    "row_end",
    "row_index",
    "physical_row",
    "physical_rows",
    "line_number",
}


def require_exact_keys(value: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        fail("unknown_field", f"unknown field in {where}", fields=sorted(unknown))


def validate_identifier(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 or not IDENTIFIER.match(value):
        fail("invalid_identifier", f"invalid identifier in {where}", value=str(value)[:80])
    return value


def validate_columns(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 50:
        fail("invalid_params", f"{where} must be a non-empty list of at most 50 columns")
    names = [validate_identifier(item, where) for item in value]
    if len(set(names)) != len(names):
        fail("invalid_params", f"{where} contains duplicate columns")
    return names


def _json_scalar(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _scan_forbidden_keys(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_KEYS:
                fail("scope_not_stable", "physical row positions are not allowed", field=f"{path}.{key}")
            _scan_forbidden_keys(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _scan_forbidden_keys(child, f"{path}[{index}]")


def validate_scope(scope: Any) -> dict[str, Any]:
    if not isinstance(scope, dict):
        fail("invalid_scope", "scope must be an object")
    kind = scope.get("kind")
    if kind == "all":
        require_exact_keys(scope, {"kind"}, "scope")
        return {"kind": "all"}
    if kind == "rids":
        require_exact_keys(scope, {"kind", "rids"}, "scope")
        rids = scope.get("rids")
        if not isinstance(rids, list) or not rids or len(rids) > 200_000:
            fail("invalid_scope", "rids must be a non-empty list")
        if any(not isinstance(rid, int) or isinstance(rid, bool) or rid <= 0 for rid in rids):
            fail("invalid_scope", "every rid must be a positive integer")
        if len(set(rids)) != len(rids):
            fail("invalid_scope", "rids must be unique")
        return {"kind": "rids", "rids": sorted(rids)}
    if kind == "predicate":
        require_exact_keys(scope, {"kind", "conditions", "mode"}, "scope")
        mode = scope.get("mode", "all")
        if mode not in {"all", "any"}:
            fail("invalid_scope", "predicate mode must be all or any")
        conditions = scope.get("conditions")
        if not isinstance(conditions, list) or not conditions or len(conditions) > 20:
            fail("invalid_scope", "conditions must be a non-empty list")
        normalized = []
        for condition in conditions:
            if not isinstance(condition, dict):
                fail("invalid_scope", "condition must be an object")
            require_exact_keys(condition, {"column", "op", "value"}, "condition")
            column = validate_identifier(condition.get("column"), "condition.column")
            operator = condition.get("op")
            if operator not in {"equals", "not_equals", "is_null", "is_not_null", "in"}:
                fail("invalid_scope", "unsupported condition operator", operator=str(operator))
            if operator == "in":
                value = condition.get("value")
                if not isinstance(value, list) or not value or any(not isinstance(item, str) for item in value):
                    fail("invalid_scope", "in value must be a non-empty string list")
            elif operator in {"is_null", "is_not_null"}:
                if "value" in condition:
                    fail("invalid_scope", "is_null/is_not_null do not take value")
            elif not _json_scalar(condition.get("value")):
                fail("invalid_scope", "condition value must be a scalar")
            normalized.append({"column": column, "op": operator, "value": condition.get("value")})
        return {"kind": "predicate", "mode": mode, "conditions": normalized}
    fail("invalid_scope", "scope.kind must be all, rids, or predicate")


def validate_precondition(precondition: Any) -> dict[str, Any]:
    if not isinstance(precondition, dict):
        fail("invalid_precondition", "precondition must be an object")
    kind = precondition.get("kind")
    if kind == "column_exists":
        require_exact_keys(precondition, {"kind", "column"}, "precondition")
        return {"kind": kind, "column": validate_identifier(precondition.get("column"), "precondition.column")}
    if kind == "row_count_leq":
        require_exact_keys(precondition, {"kind", "value"}, "precondition")
        if not isinstance(precondition.get("value"), int) or isinstance(precondition.get("value"), bool) or precondition["value"] < 0:
            fail("invalid_precondition", "row_count_leq needs a non-negative integer")
        return {"kind": kind, "value": precondition["value"]}
    if kind == "unique":
        require_exact_keys(precondition, {"kind", "columns"}, "precondition")
        columns = precondition.get("columns")
        if not isinstance(columns, list) or not columns:
            fail("invalid_precondition", "unique needs columns")
        return {"kind": kind, "columns": [validate_identifier(item, "precondition.columns") for item in columns]}
    fail("invalid_precondition", "unsupported precondition")


def validate_params(op: str, params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        fail("invalid_params", "params must be an object")
    require_exact_keys(params, PARAM_KEYS[op], f"params for {op}")
    normalized = dict(params)
    if op in {"cast_type", "standardize_missing", "normalize_text", "parse_datetime", "map_categories", "canonicalize_categories", "convert_unit", "handle_outliers", "fill_constant", "set_cell", "drop_column", "impute_knn"}:
        normalized["column"] = validate_identifier(params.get("column"), "params.column")
    if op == "cast_type":
        if params.get("to") not in {"string", "int64", "decimal", "boolean", "datetime"}:
            fail("invalid_params", "unsupported cast target")
        if "scale" in params and (not isinstance(params["scale"], int) or isinstance(params["scale"], bool) or params["scale"] < 0 or params["scale"] > 12):
            fail("invalid_params", "scale must be an integer from 0 to 12")
    elif op == "standardize_missing":
        sentinels = params.get("sentinels")
        if not isinstance(sentinels, list) or not sentinels or any(not isinstance(item, str) for item in sentinels):
            fail("invalid_params", "sentinels must be a non-empty string list")
        if params.get("replacement") not in {None, "empty"} and not isinstance(params.get("replacement"), str):
            fail("invalid_params", "replacement must be null, 'empty', or a string")
    elif op == "normalize_text":
        operations = params.get("operations")
        if not isinstance(operations, list) or not operations or any(item not in {"strip", "nfkc", "casefold", "collapse_ws"} for item in operations):
            fail("invalid_params", "unsupported normalize_text operations")
    elif op == "parse_datetime":
        if not isinstance(params.get("format"), str) or not params["format"]:
            fail("invalid_params", "format is required")
        if not isinstance(params.get("timezone"), str) or not params["timezone"]:
            fail("invalid_params", "timezone is required")
    elif op == "map_categories":
        mapping = params.get("mapping")
        if not isinstance(mapping, dict) or not mapping or any(not isinstance(k, str) or not isinstance(v, str) for k, v in mapping.items()):
            fail("invalid_params", "mapping must be a non-empty string-to-string object")
        if params.get("unmapped", "keep") not in {"keep", "null", "error"}:
            fail("invalid_params", "unmapped must be keep, null, or error")
    elif op == "convert_unit":
        for field in ("factor", "offset"):
            if field in params and not isinstance(params[field], str):
                fail("invalid_params", f"{field} must be a decimal string")
        if "output_scale" in params and (not isinstance(params["output_scale"], int) or isinstance(params["output_scale"], bool) or params["output_scale"] < 0 or params["output_scale"] > 12):
            fail("invalid_params", "output_scale must be 0..12")
    elif op == "extract_number":
        normalized["columns"] = validate_columns(params.get("columns"), "params.columns")
        pattern = params.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or not pattern or len(pattern) > 200:
                fail("invalid_params", "pattern must be a short regular expression")
            try:
                compiled = re.compile(pattern)
            except re.error as error:
                fail("invalid_params", "pattern is not a valid regular expression", error=str(error))
            if compiled.groups > 1:
                fail("invalid_params", "pattern must have at most one capturing group")
        if params.get("on_unparsed", "keep") not in {"keep", "null", "error"}:
            fail("invalid_params", "on_unparsed must be keep, null, or error")
    elif op == "impute":
        normalized["columns"] = validate_columns(params.get("columns"), "params.columns")
        method = params.get("method")
        if method not in {"median", "mode", "constant"}:
            fail("invalid_params", "method must be median, mode, or constant")
        if method == "constant":
            if not _json_scalar(params.get("value")):
                fail("invalid_params", "constant imputation needs a scalar value")
        elif "value" in params:
            fail("invalid_params", "value is only allowed with method=constant")
        if params.get("fit_scope", "all") not in {"all"}:
            fail("unsupported_fit_scope", "only fit_scope=all is implemented")
        if params.get("on_all_missing", "error") not in {"error", "keep"}:
            fail("invalid_params", "on_all_missing must be error or keep")
    elif op == "impute_knn":
        column = normalized["column"]
        feature_columns = validate_columns(params.get("feature_columns"), "params.feature_columns")
        if column in feature_columns:
            fail("invalid_params", "the target column cannot also be a feature column", column=column)
        normalized["feature_columns"] = feature_columns
        n_neighbors = params.get("n_neighbors", 5)
        if not isinstance(n_neighbors, int) or isinstance(n_neighbors, bool) or not 1 <= n_neighbors <= 50:
            fail("invalid_params", "n_neighbors must be an integer from 1 to 50")
        if params.get("standardize") not in {"none", "zscore"}:
            fail("invalid_params", "standardize must be none or zscore")
        min_overlap = params.get("min_overlap", 1)
        if not isinstance(min_overlap, int) or isinstance(min_overlap, bool) or min_overlap < 1:
            fail("invalid_params", "min_overlap must be a positive integer")
        if params.get("fit_scope", "all") not in {"all"}:
            fail("unsupported_fit_scope", "only fit_scope=all is implemented")
        if params.get("on_unfilled", "skip") not in {"skip", "error"}:
            fail("invalid_params", "on_unfilled must be skip or error")
    elif op == "drop_duplicates":
        keys = params.get("keys")
        if not isinstance(keys, list) or not keys:
            fail("invalid_params", "keys must be a non-empty list")
        normalized["keys"] = [validate_identifier(item, "params.keys") for item in keys]
        if params.get("keep", "first") not in {"first", "last"}:
            fail("invalid_params", "keep must be first or last")
    elif op == "drop_near_duplicates":
        factor = params.get("factor")
        if not isinstance(factor, str):
            fail("invalid_params", "factor must be a decimal string")
        try:
            parsed = decimal.Decimal(factor)
        except decimal.InvalidOperation:
            fail("invalid_params", "factor must be a decimal string", value=factor[:40])
        if not parsed.is_finite() or parsed <= 1 or parsed > decimal.Decimal("1e12"):
            fail("invalid_params", "factor must be finite and greater than 1")
        normalized["factor"] = format(parsed.normalize(), "f")
    elif op == "fill_constant":
        if not _json_scalar(params.get("value")):
            fail("invalid_params", "fill value must be a scalar")
    elif op == "set_cell":
        if not _json_scalar(params.get("value")):
            fail("invalid_params", "set_cell value must be a scalar")
    elif op == "add_flag":
        validate_identifier(params.get("name"), "params.name")
        validate_scope({"kind": "predicate", "conditions": params.get("conditions"), "mode": params.get("mode", "all")})
    return normalized


def validate_plan(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        fail("invalid_plan", "plan must be an object")
    require_exact_keys(plan, {"plan_version", "base_version", "steps", "cannot_express", "uncertain"}, "plan")
    _scan_forbidden_keys(plan)
    if plan.get("plan_version") != PLAN_VERSION:
        fail("unsupported_plan_version", "plan_version is not supported")
    base_version = plan.get("base_version")
    if not isinstance(base_version, str) or not VERSION_ID.match(base_version):
        fail("invalid_base_version", "base_version is invalid")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps or len(steps) > 20:
        fail("invalid_plan", "steps must contain 1..20 operations")
    seen: set[str] = set()
    normalized_steps = []
    for step in steps:
        if not isinstance(step, dict):
            fail("invalid_step", "step must be an object")
        require_exact_keys(step, {"step_id", "op", "params", "scope", "evidence_ids", "preconditions"}, "step")
        step_id = validate_identifier(step.get("step_id"), "step_id")
        if step_id in seen:
            fail("invalid_step", "step_id must be unique")
        seen.add(step_id)
        op = step.get("op")
        if op not in OPS:
            fail("unknown_op", "operation is not in the fixed operator set", op=str(op))
        params = validate_params(op, step.get("params"))
        scope = validate_scope(step.get("scope"))
        evidence_ids = step.get("evidence_ids", [])
        if not isinstance(evidence_ids, list) or any(not isinstance(item, str) or not EVIDENCE_ID.match(item) for item in evidence_ids):
            fail("invalid_evidence", "evidence_ids must contain evidence identifiers")
        preconditions = step.get("preconditions", [])
        if not isinstance(preconditions, list) or len(preconditions) > 20:
            fail("invalid_precondition", "preconditions must be a list")
        normalized_steps.append({
            "step_id": step_id,
            "op": op,
            "params": params,
            "scope": scope,
            "evidence_ids": sorted(set(evidence_ids)),
            "preconditions": [validate_precondition(item) for item in preconditions],
        })
    cannot_express = plan.get("cannot_express")
    if cannot_express is not None:
        if not isinstance(cannot_express, dict):
            fail("invalid_plan", "cannot_express must be null or an object")
        require_exact_keys(cannot_express, {"reason", "detail"}, "cannot_express")
        if not isinstance(cannot_express.get("reason"), str) or not isinstance(cannot_express.get("detail"), str):
            fail("invalid_plan", "cannot_express reason and detail must be strings")
        if len(cannot_express["reason"]) > 500 or len(cannot_express["detail"]) > 4000:
            fail("invalid_plan", "cannot_express text is too long")
    uncertain = plan.get("uncertain")
    if uncertain is not None:
        if not isinstance(uncertain, list) or len(uncertain) > 50:
            fail("invalid_plan", "uncertain must be null or a list of at most 50 items")
        if any(not isinstance(item, str) or len(item) > 1000 for item in uncertain):
            fail("invalid_plan", "uncertain items must be strings of at most 1000 characters")
    return {
        "plan_version": PLAN_VERSION,
        "base_version": base_version,
        "steps": normalized_steps,
        "cannot_express": cannot_express,
        "uncertain": uncertain,
    }


def assert_model_tool_inventory(tool_names: list[str] | tuple[str, ...]) -> None:
    normalized = tuple(name.lower() for name in tool_names)
    expected = set(MODEL_TOOLS) | set(HOST_TOOLS)
    extra = set(normalized) - expected
    missing = expected - set(normalized)
    if extra or missing:
        fail("tool_inventory_violation", "model tool inventory must exactly equal the approved domain set", extra=sorted(extra), missing=sorted(missing))
    if any(name in FORBIDDEN_TOOLS for name in normalized):
        fail("tool_inventory_violation", "forbidden general-purpose tool is enabled")


def declared_without_evidence_generator() -> list[str]:
    """Return declared, otherwise supported operators whose evidence cannot be produced yet."""
    return sorted(
        op
        for op, spec in OPS.items()
        if spec.supported and any(kind not in GENERATED_EVIDENCE_KINDS for kind in spec.evidence_kinds)
    )
