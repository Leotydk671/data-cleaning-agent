from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .contracts import OPS


VIEW_SCHEMA_VERSION = 1
TEXT_LIMIT = 200
LITERAL_WRITE_OPS = frozenset({"set_cell", "fill_constant"})

# Operations that can make two previously distinct raw values compare equal.
# `strip` is not here: trimming surrounding whitespace does not assert that
# two different values mean the same thing.
_MERGING_TEXT_OPS = {
    "casefold": "casefold 把大小写不同的取值视为同一个值",
    "nfkc": "nfkc 把全角或兼容字符统一为等价写法",
    "collapse_ws": "collapse_ws 把连续空白合并为一个空白",
}
_MAX_MAPPING_PAIRS = 3


@dataclass(frozen=True)
class ViewLimits:
    reasons: int = 20
    warnings: int = 20
    steps: int = 20
    changes: int = 7
    columns: int = 50
    by_column: int = 20
    assumptions: int = 5


_FLAG_MESSAGES = {
    "text_normalization_merges_values": "文本标准化把原本不同的写法合并成了同一个值，可能改变分组或统计语义。",
    "semantic_mapping_requires_approval": "类别映射会改变取值的语义，必须人工确认。",
    "missing_standardization_requires_approval": "缺失值标准化会改变哪些值被视为数据，必须人工确认。",
    "literal_write_requires_approval": "直接写入常量没有独立证据支撑，必须人工确认。",
    "date_format_uncertain": "日期格式仍有无法确定的解释，自动解析可能改变日期含义。",
    "date_order_ambiguous": "日期中的日和月顺序未消歧，解析结果可能整体颠倒。",
    "date_format_mixed": "部分日期只符合另一种日/月顺序，当前格式可能不适用于整列。",
    "date_values_unparsed": "部分日期无法按声明格式解析，转换可能留下空值或错误值。",
    "date_coverage_incomplete": "日期格式证据没有覆盖所有非空值。",
    "category_unmapped": "部分类别没有显式映射，处理方式可能不符合预期。",
    "outlier_candidate_overwrite": "该步骤覆盖了统计离群候选格；候选不等于异常，写入值是由用户选择的结构化决定授权的。",
    "column_contract_residual": "写入后的列仍存在引擎按列合同读不出来的单元格；这些残差必须显式豁免才能导出。",
    "change_amplification": "该步骤改写的单元格数远多于真正需要合并的异体写法；可能顺带改变了未打算改的值。",
}


def _text(value: Any, limit: int = TEXT_LIMIT) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    rendered = str(value)
    if len(rendered) <= limit:
        return rendered, False
    return rendered[:limit], True


def _string(value: Any, limit: int = TEXT_LIMIT) -> str:
    rendered, _ = _text(value, limit)
    return rendered or ""


def _commitment_for_step(step: Mapping[str, Any]) -> str | None:
    """Describe, from op and params alone, what this step asserts about values.

    The text is host-derived on purpose: whether the human sees it must not
    depend on the model remembering to write `uncertain`.
    """
    op = step.get("op")
    if not isinstance(op, str) or op not in OPS:
        return None
    params = step.get("params") if isinstance(step.get("params"), Mapping) else {}
    if op == "drop_near_duplicates":
        factor = _string(params.get("factor", ""), 40)
        return f"删除按 {factor} 倍缩放的近重复行：保留每组中先出现的那一行，不修改任何单元格的数值"
    if op == "drop_duplicates":
        keys = params.get("keys") if isinstance(params.get("keys"), list) else []
        shown = "、".join(_string(item, 40) for item in keys[:4])
        if len(keys) > 4:
            shown += f" 等 {len(keys)} 列"
        keep = "第一条" if params.get("keep", "first") == "first" else "最后一条"
        return f"按 {shown or '全部列'} 判重：保留每组{keep}，删除其余行；原表本来就存在的重复行也会被删除"
    column = params.get("column")
    columns = params.get("columns")
    if isinstance(columns, list) and columns:
        column = "、".join(str(item) for item in columns[:3])
        if len(columns) > 3:
            column += f" 等 {len(columns)} 列"
    if not isinstance(column, str) or not column:
        return None
    if op == "normalize_text":
        operations = params.get("operations") if isinstance(params.get("operations"), list) else []
        notes = [_MERGING_TEXT_OPS[item] for item in operations if item in _MERGING_TEXT_OPS]
        if not notes:
            return None
        return f"{column}：" + "；".join(notes)
    if not OPS[op].semantic:
        return None
    if op == "extract_number":
        on_unparsed = params.get("on_unparsed", "keep")
        text = f"{column}：只保留单元格里的数字，其余文字丢弃"
        if on_unparsed == "null":
            text += "；抽不出数字的置空"
        elif on_unparsed == "error":
            text += "；抽不出数字的将报错"
        else:
            text += "；抽不出数字的保持原样"
        return text
    if op == "impute_knn":
        features = params.get("feature_columns") if isinstance(params.get("feature_columns"), list) else []
        shown = "、".join(_string(item, 40) for item in features[:4])
        if len(features) > 4:
            shown += f" 等 {len(features)} 列"
        k = params.get("n_neighbors", 5)
        text = f"{column}：用 KNN（k={_string(k, 4)}，特征列 {shown or '无'}）填补空单元格"
        text += "；填入值由其他行的相似度估算，不是观测值"
        if params.get("standardize", "none") == "none":
            text += "；未做量纲标准化"
        else:
            text += "；按 donor 行做 z-score 标准化"
        text += "；拟合使用全表所有行"
        return text
    if op == "impute":
        method = params.get("method")
        if method == "median":
            text = f"{column}：用该列中位数填补空单元格"
        elif method == "mode":
            text = f"{column}：用该列众数填补空单元格"
        else:
            text = f"{column}：用 {_string(params.get('value'), 60)} 填补空单元格"
        text += "；补上的值不是原始值"
        if params.get("on_all_missing", "error") == "keep":
            text += "；整列为空时跳过"
        return text
    if op == "map_categories":
        mapping = params.get("mapping") if isinstance(params.get("mapping"), Mapping) else {}
        pairs = [f"{key}→{value}" for key, value in mapping.items()]
        shown = pairs[:_MAX_MAPPING_PAIRS]
        text = f"{column}：把 " + "、".join(shown)
        if len(pairs) > len(shown):
            text += f" 等 {len(pairs)} 组取值"
        text += " 映射为同一取值"
        unmapped = params.get("unmapped", "keep")
        if unmapped == "null":
            text += "；未列出的取值置空"
        elif unmapped == "error":
            text += "；未列出的取值将报错"
        else:
            text += "；未列出的取值保持不变"
        return text
    if op == "parse_datetime":
        return (
            f"{column}：按 {_string(params.get('format'), 60)} 解析日期，"
            f"时区 {_string(params.get('timezone'), 60)}"
        )
    if op == "cast_type":
        text = f"{column}：转换为 {_string(params.get('to'), 40)}"
        scale = params.get("scale")
        if isinstance(scale, int) and not isinstance(scale, bool):
            text += f"，保留 {scale} 位小数"
        return text
    if op == "standardize_missing":
        sentinels = params.get("sentinels") if isinstance(params.get("sentinels"), list) else []
        shown = "、".join(_string(item, 40) for item in sentinels[:4])
        text = f"{column}：把 {shown} 视为缺失值"
        if len(sentinels) > 4:
            text += " 等"
        replacement = params.get("replacement")
        if replacement is None or replacement == "empty":
            text += "并置空"
        else:
            text += f"并替换为 {_string(replacement, 60)}"
        return text
    if op == "convert_unit":
        return (
            f"{column}：按系数 {_string(params.get('factor', '1'), 40)}、"
            f"偏移 {_string(params.get('offset', '0'), 40)} 换算"
        )
    return None


def semantic_commitments(proposal: Mapping[str, Any]) -> list[str]:
    """Every host-derived commitment in a proposal, in step order."""
    plan = proposal.get("plan") if isinstance(proposal.get("plan"), Mapping) else {}
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    commitments: list[str] = []
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        text = _commitment_for_step(step)
        if text:
            commitments.append(text)
    commitments.extend(_backtest_notes(proposal))
    return commitments


def _backtest_notes(proposal: Mapping[str, Any]) -> list[str]:
    """Describe every KNN hold-out back-test without changing any gate."""
    details_by_step = proposal.get("step_details")
    if not isinstance(details_by_step, Mapping):
        return []
    notes: list[str] = []
    saw_backtest = False
    for details in details_by_step.values():
        if not isinstance(details, Mapping):
            continue
        holdout = details.get("holdout")
        if not isinstance(holdout, Mapping):
            continue
        saw_backtest = True
        column = _string(details.get("column"), 60)
        scale = details.get("output_scale")
        if isinstance(scale, int) and not isinstance(scale, bool):
            notes.append(f"{column} 的估算值按该列原有的 {scale} 位小数写回，多出的位数四舍五入")
        knn_stats = details.get("knn") if isinstance(details.get("knn"), Mapping) else {}
        unfilled = int(knn_stats.get("unfilled_no_overlap_count", 0) or 0) + int(knn_stats.get("unfilled_insufficient_donors_count", 0) or 0)
        if unfilled:
            notes.append(f"有 {unfilled} 个空格因为缺少可比较的邻居而没有填补，仍然保持缺失")
        skipped = holdout.get("skipped")
        if skipped:
            notes.append(f"留出回测（{column}）：未能进行，原因 {_string(skipped, 120)}")
            continue
        knn_mae = holdout.get("knn_mae")
        median_mae = holdout.get("median_mae")
        improvement = holdout.get("relative_improvement")
        if not isinstance(knn_mae, (int, float)) or not isinstance(median_mae, (int, float)):
            continue
        text = (
            f"留出回测（{column}）：随机留出 {int(holdout.get('holdout_count', 0))} 个已观测格并重新填补，"
            f"KNN 平均绝对误差 {knn_mae:.4g}，中位数基线 {median_mae:.4g}"
        )
        if isinstance(improvement, (int, float)):
            direction = "好" if improvement > 0 else "差"
            text += f"（KNN 比基线{direction} {abs(improvement) * 100:.1f}%）"
        notes.append(text)
    if saw_backtest:
        notes.append("留出回测是随机抽取的估计；如果缺失不是随机发生的，真实误差会更大")
    return notes


def _typed(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        text, truncated = _text(value)
        return {"type": "string", "text": text, "trunc": truncated}
    kind = value.get("type")
    if kind not in {"string", "number", "bool", "datetime", "null"}:
        kind = "string"
    if kind == "null":
        return {"type": "null", "text": None, "trunc": False}
    text, truncated = _text(value.get("text"))
    return {"type": kind, "text": text, "trunc": truncated or bool(value.get("trunc", False))}


def _step_summary(step: Mapping[str, Any]) -> str:
    op = str(step.get("op", "unknown"))
    params = step.get("params") if isinstance(step.get("params"), Mapping) else {}
    if op == "cast_type":
        return "转换为 " + _string(params.get("to"), 40)
    if op == "standardize_missing":
        return "标准化缺失值"
    if op == "normalize_text":
        operations = params.get("operations") if isinstance(params.get("operations"), list) else []
        labels = {
            "trim": "去首尾空格",
            "collapse_whitespace": "合并连续空白",
            "lower": "转小写",
            "upper": "转大写",
        }
        rendered = [labels.get(str(item), _string(item, 24)) for item in operations]
        return " + ".join(item for item in rendered if item) or "文本标准化"
    if op == "parse_datetime":
        return "按 " + _string(params.get("format"), 40) + " 解析日期"
    if op == "map_categories":
        mapping = params.get("mapping") if isinstance(params.get("mapping"), Mapping) else {}
        return f"映射 {len(mapping)} 个类别"
    if op == "convert_unit":
        return f"单位换算（乘以 {_string(params.get('factor'), 32)}）"
    if op == "fill_constant":
        return "填充常量"
    if op == "set_cell":
        return "写入指定值"
    if op == "drop_duplicates":
        return "按指定键去重"
    if op == "drop_near_duplicates":
        return f"删除 {_string(params.get('factor'), 32)} 倍缩放的近重复行"
    if op == "drop_rows":
        return "删除匹配行"
    if op == "drop_column":
        return "删除列"
    if op == "add_flag":
        return "新增标记列"
    return op


def _evidence_status(step: Mapping[str, Any]) -> tuple[str, list[str]]:
    """Classify a step without changing the fail-closed evidence checks.

    The card is an explanation layer. `run_plan` and `_evidence` remain the
    authority that rejects missing or forged evidence. These labels only make
    the existing contract visible to the human reviewer.
    """
    op = str(step.get("op", ""))
    spec = OPS.get(op)
    required = list(spec.evidence_kinds) if spec else []
    present = step.get("evidence_ids") if isinstance(step.get("evidence_ids"), list) else []
    if required:
        return ("required_present" if present else "required_missing"), required
    if op in LITERAL_WRITE_OPS:
        return "no_independent_evidence", []
    return "not_required", []


def evidence_status(step: Mapping[str, Any]) -> tuple[str, list[str]]:
    """Public wrapper used by reports and tests; the gate itself stays in run_plan."""
    return _evidence_status(step)


def _step_rows(proposal: Mapping[str, Any], limits: ViewLimits) -> tuple[list[dict[str, Any]], int]:
    entries: list[dict[str, Any]] = []
    source = proposal.get("step_summary")
    if not isinstance(source, list):
        return entries, 0
    for step in source[: limits.steps]:
        if not isinstance(step, Mapping):
            continue
        diff = step.get("diff") if isinstance(step.get("diff"), Mapping) else {}
        params = step.get("params") if isinstance(step.get("params"), Mapping) else {}
        evidence = step.get("evidence_ids") if isinstance(step.get("evidence_ids"), list) else []
        evidence_status, evidence_kinds = _evidence_status(step)
        entries.append({
            "step_id": _string(step.get("step_id"), 120),
            "column": _text(params.get("column"), 120)[0],
            "op": _string(step.get("op"), 80),
            "summary": _text(_step_summary(step), 160)[0],
            "changed_cells": int(diff.get("changed_cells", 0) or 0),
            "evidence_ids": [_string(item, 120) for item in evidence[:20]],
            "evidence_status": evidence_status,
            "evidence_kinds": evidence_kinds,
            "postcondition_ok": (
                step.get("postcondition", {}).get("ok")
                if isinstance(step.get("postcondition"), Mapping)
                else None
            ),
            "amplification": _amplification_row(step.get("amplification")),
            "duplicate_delta": _duplicate_row(step.get("duplicate_delta")),
        })
    return entries, max(0, len(source) - len(entries))


def _amplification_row(source: Any) -> dict[str, Any] | None:
    if not isinstance(source, Mapping):
        return None
    return {
        "changed_cells": int(source.get("changed_cells", 0) or 0),
        "minority_cells": int(source.get("minority_cells", 0) or 0),
        "ratio": float(source.get("ratio", 0.0) or 0.0),
        "merged_group_count": int(source.get("merged_group_count", 0) or 0),
        "merged_groups": [
            {
                "key": _string(item.get("key"), 60),
                "count": int(item.get("count", 0) or 0),
                "from": [_string(value, 60) for value in item.get("from", [])][:5],
                "to": _string(item.get("to"), 60),
            }
            for item in (source.get("merged_groups") or [])[:5]
            if isinstance(item, Mapping)
        ],
    }


def _duplicate_row(source: Any) -> dict[str, Any] | None:
    if not isinstance(source, Mapping):
        return None
    return {
        "groups_before": int(source.get("groups_before", 0) or 0),
        "duplicate_rows_before": int(source.get("duplicate_rows_before", 0) or 0),
        "rows_to_remove": int(source.get("rows_to_remove", 0) or 0),
        "groups_after": int(source.get("groups_after", 0) or 0),
        "duplicate_rows_after": int(source.get("duplicate_rows_after", 0) or 0),
    }


def _residual_rows(proposal: Mapping[str, Any], limit: int) -> tuple[list[dict[str, Any]], int]:
    audit = proposal.get("audit")
    if not isinstance(audit, Mapping):
        return [], 0
    columns = audit.get("columns")
    if not isinstance(columns, Mapping):
        return [], 0
    rows: list[dict[str, Any]] = []
    for column, entry in columns.items():
        if not isinstance(entry, Mapping) or not int(entry.get("residual_count", 0) or 0):
            continue
        rows.append({
            "column": _string(column, 120),
            "type": _string(entry.get("type"), 20),
            "residual_count": int(entry.get("residual_count", 0) or 0),
            "residual_kinds": {
                _string(key, 40): int(value)
                for key, value in (entry.get("residual_kinds") or {}).items()
            },
            "parse_rate": float(entry.get("parse_rate", 0.0) or 0.0),
            "samples": [_string(item, 60) for item in (entry.get("residual_samples") or [])[:3]],
        })
    rows.sort(key=lambda item: (-item["residual_count"], item["column"]))
    return rows[:limit], max(0, len(rows) - limit)


def _flag_rows(proposal: Mapping[str, Any], limit: int) -> tuple[list[dict[str, Any]], int]:
    source = proposal.get("flags")
    if not isinstance(source, list):
        return [], 0
    rows: list[dict[str, Any]] = []
    for flag in source[:limit]:
        if not isinstance(flag, Mapping):
            continue
        code = _string(flag.get("code"), 120)
        step_id = flag.get("step_id")
        rows.append({
            "code": code,
            "message": _text(_FLAG_MESSAGES.get(code, flag.get("message", code)), TEXT_LIMIT)[0],
            "step_id": _text(step_id, 120)[0] if step_id is not None else None,
        })
    return rows, max(0, len(source) - len(rows))


def _changes(proposal: Mapping[str, Any], limits: ViewLimits) -> tuple[dict[str, Any], int]:
    source = proposal.get("step_summary")
    candidates: list[list[dict[str, Any]]] = []
    total_events = 0
    if isinstance(source, list):
        for step in source:
            if not isinstance(step, Mapping):
                continue
            diff = step.get("diff") if isinstance(step.get("diff"), Mapping) else {}
            changed = int(diff.get("changed_cells", 0) or 0)
            total_events += changed
            sample = diff.get("sample_typed")
            if not isinstance(sample, list):
                sample = diff.get("sample") if isinstance(diff.get("sample"), list) else []
            queue: list[dict[str, Any]] = []
            for record in sample:
                if not isinstance(record, Mapping):
                    continue
                before = record.get("before_typed") if isinstance(record.get("before_typed"), Mapping) else record.get("before")
                after = record.get("after_typed") if isinstance(record.get("after_typed"), Mapping) else record.get("after")
                queue.append({
                    "step_id": _string(step.get("step_id"), 120),
                    "row_id": record.get("rid") if isinstance(record.get("rid"), int) else None,
                    "column": _text(record.get("column"), 120)[0],
                    "before": _typed(before),
                    "after": _typed(after),
                })
            if queue and changed:
                candidates.append(queue)

    shown: list[dict[str, Any]] = []
    if len(candidates) > limits.changes:
        for queue in candidates[: limits.changes]:
            shown.append(queue[0])
    else:
        index = 0
        while len(shown) < limits.changes:
            added = False
            for queue in candidates:
                if index < len(queue) and len(shown) < limits.changes:
                    shown.append(queue[index])
                    added = True
            if not added:
                break
            index += 1
    omitted = max(0, total_events - len(shown))
    return {"shown": shown, "omitted": omitted}, total_events


def _affected_columns(proposal: Mapping[str, Any], limits: ViewLimits) -> tuple[list[dict[str, Any]], int]:
    summary = proposal.get("diff_summary")
    inventory = summary.get("change_inventory") if isinstance(summary, Mapping) else None
    if not isinstance(inventory, list):
        return [], 0
    counts: dict[str, int] = {}
    for item in inventory:
        if not isinstance(item, Mapping):
            continue
        column = _text(item.get("column"), 120)[0]
        if column is None:
            continue
        counts[column] = counts.get(column, 0) + int(item.get("count", 0) or 0)
    ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    rows = [{"column": column, "count": count} for column, count in ordered[: limits.by_column]]
    return rows, max(0, len(ordered) - len(rows))


def _column_list(summary: Mapping[str, Any], key: str, limit: int) -> tuple[list[str], int]:
    value = summary.get(key)
    if not isinstance(value, list):
        return [], 0
    rendered = [_string(item, 120) for item in value[:limit]]
    return rendered, max(0, len(value) - len(rendered))


def _plan_notes(proposal: Mapping[str, Any], limits: ViewLimits) -> tuple[list[str], int, dict[str, str] | None]:
    """Surface the model's stated assumptions and unexpressible needs.

    These strings are not new checks: validate_plan already accepted them and
    `_needs_approval()` already treats any non-empty `uncertain` as requiring a
    human decision. The gap this closes is that the human could not see *what*
    they were approving.
    """
    plan = proposal.get("plan") if isinstance(proposal.get("plan"), Mapping) else {}
    raw = plan.get("uncertain")
    assumptions: list[str] = []
    if isinstance(raw, list):
        for item in raw[: limits.assumptions]:
            text, truncated = _text(item, 500)
            if text:
                assumptions.append(text + ("…" if truncated else ""))
    omitted = max(0, len(raw) - len(assumptions)) if isinstance(raw, list) else 0

    unexpressible = None
    cannot = plan.get("cannot_express")
    if isinstance(cannot, Mapping):
        reason, reason_truncated = _text(cannot.get("reason"), 300)
        detail, detail_truncated = _text(cannot.get("detail"), 1000)
        if reason:
            unexpressible = {
                "reason": reason + ("…" if reason_truncated else ""),
                "detail": (detail or "") + ("…" if detail_truncated else ""),
            }
    return assumptions, omitted, unexpressible


def build_approval_view(
    proposal: Mapping[str, Any],
    *,
    run_id: str,
    dataset_id: str,
    proposal_summary_sha256: str,
    limits: ViewLimits | None = None,
) -> dict[str, Any]:
    """Build the human-facing contract without recomputing risk or escaping text."""
    limits = limits or ViewLimits()
    summary = proposal.get("diff_summary") if isinstance(proposal.get("diff_summary"), Mapping) else {}
    impact_summary = proposal.get("impact") if isinstance(proposal.get("impact"), Mapping) else {}

    reasons, reasons_omitted = _flag_rows(proposal, limits.reasons)
    warnings, warnings_omitted = _flag_rows(proposal, limits.warnings)
    steps, steps_omitted = _step_rows(proposal, limits)
    changes, _ = _changes(proposal, limits)
    removed_columns, removed_omitted = _column_list(summary, "columns_removed", limits.columns)
    added_columns, added_omitted = _column_list(summary, "columns_added", limits.columns)
    by_column, by_column_omitted = _affected_columns(proposal, limits)
    residuals, residuals_omitted = _residual_rows(proposal, limits.columns)
    audit = proposal.get("audit") if isinstance(proposal.get("audit"), Mapping) else {}
    postconditions = []
    for item in proposal.get("step_summary") or []:
        if not isinstance(item, Mapping):
            continue
        postcondition = item.get("postcondition")
        if not isinstance(postcondition, Mapping):
            continue
        checks = postcondition.get("checks")
        postconditions.append({
            "step_id": _string(item.get("step_id"), 120),
            "op": _string(item.get("op"), 80),
            "ok": bool(postcondition.get("ok")),
            "failed": [
                {
                    "code": _string(check.get("code"), 60),
                    "column": _string(check.get("column"), 120) or None,
                    **{key: value for key, value in check.items() if key not in {"code", "ok", "column"}},
                }
                for check in (checks if isinstance(checks, list) else [])
                if isinstance(check, Mapping) and not check.get("ok")
            ],
        })
    assumptions, assumptions_omitted, unexpressible = _plan_notes(proposal, limits)
    commitments_all = semantic_commitments(proposal)
    commitments = [_string(item, TEXT_LIMIT) for item in commitments_all[: limits.assumptions]]
    commitments_omitted = max(0, len(commitments_all) - len(commitments))

    return {
        "schema_version": VIEW_SCHEMA_VERSION,
        "proposal_id": _string(proposal.get("proposal_id"), 120),
        "preview_hash": _string(proposal.get("preview_hash"), 64),
        "proposal_summary_sha256": _string(proposal_summary_sha256, 64),
        "target": {
            "kind": "workspace_dataset",
            "dataset_id": _string(dataset_id, 120),
            "base_version": _string(proposal.get("base_version"), 120),
            "writes_to": "workspace_head",
        },
        "risk": {
            "level": _string(proposal.get("risk"), 8),
            "reasons": reasons,
            "reasons_omitted": reasons_omitted,
        },
        "impact": {
            "rows_before": int(summary.get("rows_before", impact_summary.get("rows_before", 0)) or 0),
            "rows_after": int(summary.get("rows_after", impact_summary.get("rows_after", 0)) or 0),
            "columns_before": int(summary.get("columns_before", 0) or 0),
            "columns_after": int(summary.get("columns_after", 0) or 0),
            "cells_before": int(summary.get("cells_before", impact_summary.get("cells_before", 0)) or 0),
            "changed_cells": int(summary.get("changed_cells", impact_summary.get("changed_cells", 0)) or 0),
            "removed_rows": int(summary.get("rows_removed", impact_summary.get("removed_rows", 0)) or 0),
            "added_rows": int(summary.get("rows_added", 0) or 0),
            "removed_columns": removed_columns,
            "removed_columns_omitted": removed_omitted,
            "added_columns": added_columns,
            "added_columns_omitted": added_omitted,
            "changed_cells_by_column": by_column,
            "changed_cells_by_column_omitted": by_column_omitted,
        },
        "steps": steps,
        "steps_omitted": steps_omitted,
        "residuals": residuals,
        "residuals_omitted": residuals_omitted,
        "residual_total": int(audit.get("residual_total", 0) or 0),
        "postconditions": postconditions,
        "changes": changes,
        "warnings": warnings,
        "warnings_omitted": warnings_omitted,
        "assumptions": assumptions,
        "assumptions_omitted": assumptions_omitted,
        "semantic_commitments": commitments,
        "semantic_commitments_omitted": commitments_omitted,
        "unexpressible": unexpressible,
        "diff_ref": {
            "kind": "run_preview",
            "run_id": _string(run_id, 120),
        },
    }
