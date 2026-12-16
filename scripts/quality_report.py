"""Build an offline data quality report from a CSV or saved dq workspace."""

from __future__ import annotations

import argparse
import base64
import json
from html import escape
from pathlib import Path
from string import Template

import numpy as np
import pandas as pd

from a2_report import build_report, read_events
from dq_core.cell_text import SENTINEL_TOKENS
from dq_core.column_contract import infer_contracts, sentinel_with_suffix
from dq_core.near_duplicate import detect_near_duplicates
from dq_core.outliers import detect_outlier_candidates
from dq_core.table import display_cell, from_csv
from dq_core.util import atomic_write_json, sha256_file
from dq_core.workspace import Workspace
from quality_report_figures import save_figures


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def inspect_table(state, numeric_columns):
    frame = state.frame.drop(columns="_rid")
    fields = {}
    distributions = {}
    numeric_frame = state.frame[["_rid", *[name for name in numeric_columns if name in frame]]].copy()
    for name, column in frame.items():
        text = column.astype("string")
        stripped = text.str.strip()
        missing = stripped.isna() | stripped.eq("").fillna(False)
        sentinels = stripped.str.casefold().isin(SENTINEL_TOKENS)
        present = ~(missing | sentinels)
        field = {
            "storage_type": state.schema.get(name),
            "blank": int(missing.sum()),
            "sentinel": int(sentinels.sum()),
            "suffixed_sentinel": len(sentinel_with_suffix(column)),
            "whitespace": int((text != stripped).sum()),
            "distinct_nonmissing": int(text[present].nunique()),
            "missing_rate": ratio(int((missing | sentinels).sum()), len(frame)),
        }
        if name in numeric_columns:
            numeric = pd.to_numeric(stripped.where(present), errors="coerce").astype("float64")
            numeric = numeric.where(np.isfinite(numeric))
            numeric_frame[name] = numeric
            valid = numeric.dropna().to_numpy()
            bad = present & numeric.isna()
            distributions[name] = valid
            field.update({
                "parseable": int(len(valid)),
                "unparseable": int(bad.sum()),
                "parse_rate": ratio(len(valid), int(present.sum())),
                "unparseable_samples": stripped[bad].drop_duplicates().str.slice(0, 80).head(3).tolist(),
                "numeric_summary": dict(zip(
                    ["min", "q1", "median", "q3", "max", "mean", "std"],
                    [*np.quantile(valid, [0, .25, .5, .75, 1]).tolist(), float(valid.mean()), float(valid.std())],
                )) if len(valid) else None,
            })
        else:
            counts = text[present].value_counts()
            field["top_values"] = [
                {"value": value[:80], "count": int(count)} for value, count in counts.head(5).items()
            ]
            field["rare_values"] = int((counts <= 5).sum())
        fields[name] = field

    duplicate_rows = int(frame.duplicated().sum()) if len(frame.columns) else 0
    duplicate_groups = int(frame[frame.duplicated(keep=False)].drop_duplicates().shape[0]) if duplicate_rows else 0
    near = detect_near_duplicates(state.frame)
    mad = detect_outlier_candidates(numeric_frame)
    for item in mad["columns"]:
        fields[item["column"]]["mad"] = {
            key: item[key] for key in ("status", "candidate_count", "examples") if key in item
        }
        fields[item["column"]]["mad"]["reason"] = item.get("reason")
    blank = sum(field["blank"] for field in fields.values())
    sentinels = sum(field["sentinel"] for field in fields.values())
    parseable = sum(field.get("parseable", 0) for field in fields.values())
    unparseable = sum(field.get("unparseable", 0) for field in fields.values())
    return {
        "rows": len(frame),
        "columns": len(frame.columns),
        "blank": blank,
        "sentinel": sentinels,
        "missing_rate": ratio(blank + sentinels, frame.size),
        "suffixed_sentinel": sum(field["suffixed_sentinel"] for field in fields.values()),
        "duplicate_rows": duplicate_rows,
        "duplicate_groups": duplicate_groups,
        "duplicate_rate": ratio(duplicate_rows, len(frame)),
        "scaled_pairs": near.group_count,
        "scaled_factor": near.factor,
        "scaled_examples": near.examples,
        "parseable": parseable,
        "unparseable": unparseable,
        "parse_rate": ratio(parseable, parseable + unparseable),
        "mad_summary": mad["summary"],
        "fields": fields,
    }, distributions


def compare_cells(before, after):
    left, right = (state.frame.set_index("_rid") for state in (before, after))
    rows, columns = left.index.intersection(right.index), left.columns.intersection(right.columns)
    changed = {}
    examples = []
    for name in columns:
        a, b = left.loc[rows, name], right.loc[rows, name]
        different = ~(a.eq(b).fillna(False) | (a.isna() & b.isna()))
        changed[name] = int(different.sum())
        if changed[name]:
            rid = different[different].index[0]
            examples.append({
                "row": int(rid), "column": name, "before": display_cell(a.at[rid]), "after": display_cell(b.at[rid]),
            })
    return {
        "retained_rows": len(rows),
        "row_retention": ratio(len(rows), len(left)),
        "removed_rows": len(left) - len(rows),
        "added_rows": len(right) - len(rows),
        "removed_columns": left.columns.difference(right.columns).tolist(),
        "added_columns": right.columns.difference(left.columns).tolist(),
        "changed_cells": sum(changed.values()),
        "changed_by_column": changed,
        "examples": examples,
    }


def histogram(before, after, column):
    if column is None:
        return None
    first = before.get(column, np.array([]))
    second = after.get(column, np.array([]))
    combined = np.concatenate([first, second])
    if not len(combined):
        return None
    bins = np.histogram_bin_edges(combined, bins=24)
    return {
        "column": column,
        "edges": bins.tolist(),
        "before": np.histogram(first, bins)[0].tolist(),
        "after": np.histogram(second, bins)[0].tolist(),
    }


def event_payload(event):
    result = event.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except json.JSONDecodeError:
            return {}  # Saved CLI logs may truncate large tool payloads.
    return result if isinstance(result, dict) else {}


def audit_summary(workspace, audit, before_version, after_version):
    events = read_events(audit)
    start = next(event for event in events if event["type"] == "session.start")
    if start.get("head") != before_version:
        raise ValueError("The audit starts from a different version than --before.")
    commits = [event for event in events if event["type"] == "approval.commit"]
    if not commits or event_payload(commits[-1]).get("version") != after_version:
        raise ValueError("The final audited commit differs from the comparison version.")
    summary = build_report(workspace, audit)
    trace = []
    for event in events:
        kind = event["type"]
        if kind == "approval.commit":
            result = event_payload(event)
            impact = result.get("impact", {})
            label = f"批准并提交 · 改写 {impact.get('changed_cells', '—')} 格，删除 {impact.get('removed_rows', '—')} 行"
        elif kind == "approval.decision" and event.get("decision") == "rejected":
            label = "操作者拒绝提案"
        elif kind == "tool.end" and event.get("isError"):
            result = event_payload(event)
            code = result.get("details", {}).get("error", {}).get("code", "tool_error")
            label = f"{event['tool']} 返回 {code}"
        elif kind == "tool.end" and event.get("tool") in {"detect", "verify"}:
            label = {"detect": "模型调用检测并取得结果", "verify": "模型调用版本断言验证"}[event["tool"]]
        else:
            continue
        trace.append({"sequence": event["sequence"], "event": label})
    return {
        "name": audit.name, "sha256": sha256_file(audit), "model": summary["model"],
        "tools": summary["tools"]["calls"], "responses": summary["usage"]["responses"],
        "total_tokens": summary["usage"]["total_tokens"], "wall_ms": summary["timing"]["turn_wall_ms"],
        "trace": trace,
    }


def count(value):
    return "—" if value is None else f"{value:,}"


def pct(value):
    return "—" if value is None else f"{value:.2%}"


def table(headers, rows):
    head = "".join(f"<th scope='col'>{escape(str(name))}</th>" for name in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in row) + "</tr>" for row in rows
    )
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def follow_up(stage):
    actions = []
    if stage["unparseable"]:
        actions.append(f"先核对 {count(stage['unparseable'])} 个数值解析失败格。分清可提取的单位文本和带后缀缺失标记，前者可以提取数值，后者按字段规则统一。")
    if stage["duplicate_rows"] or stage["scaled_pairs"]:
        actions.append(f"复核 {count(stage['duplicate_groups'])} 个完全重复组和 {count(stage['scaled_pairs'])} 对放大候选。确认业务主键与记录来源，再决定保留哪些行。")
    if stage["missing_rate"]:
        actions.append("按字段定义空值处置。先测缺失集中在哪些列，再决定保留、填补或排除。")
    if stage["mad_summary"]["candidate_count"]:
        actions.append("结合业务范围检查 MAD 标出的候选，优先检查参与下游分析的字段。")
    if not actions:
        return "可根据分析用途补充业务主键、取值范围和需要保留的字段。"
    return "<ol>" + "".join(f"<li>{escape(action)}</li>" for action in actions) + "</ol>"


def render_html(data, figures, output):
    before, after, delta, audit = (data[key] for key in ("before", "after", "delta", "audit"))
    cards = [("输入记录", count(before["rows"])), ("输入字段", count(before["columns"])),
             ("输入空白单元格", count(before["blank"]))]
    if delta:
        cards += [("同一行列内净改写", count(delta["changed_cells"]))]
    overview = "".join(
        f"<div><span>{label}</span><strong>{value}</strong></div>" for label, value in cards
    )
    labels = [
        ("记录数", "rows", count), ("空白单元格", "blank", count),
        ("独立缺失标记", "sentinel", count), ("缺失率", "missing_rate", pct),
        ("完全重复的冗余行", "duplicate_rows", count), ("完全重复率", "duplicate_rate", pct),
        ("可配对放大副本", "scaled_pairs", count), ("数值解析失败格", "unparseable", count),
        ("数值解析率", "parse_rate", pct), ("带后缀的缺失标记候选", "suffixed_sentinel", count),
    ]
    if data["numeric_columns"]:
        labels.append(("MAD 统计候选格", "mad_summary", lambda value: count(value["candidate_count"])))
    rows = [[label, fmt(before[key]), *([fmt(after[key])] if after else [])] for label, key, fmt in labels]
    summary = table(["质量指标", "输入", *(["候选版"] if after else [])], rows)
    if delta:
        summary += f"<p>保留输入行 {pct(delta['row_retention'])}，移除 {delta['removed_rows']} 行，新增 {delta['added_rows']} 行。</p>"
    chart_html = ""
    for file, title, caption in figures:
        embedded = base64.b64encode(file.read_bytes()).decode("ascii")
        chart_html += (
            f"<figure><img src='data:image/png;base64,{embedded}' alt='{escape(title)}'>"
            f"<figcaption>{escape(caption)}</figcaption></figure>"
        )
    field_rows = []
    for column, field in before["fields"].items():
        new = after["fields"].get(column) if after else None
        parse = pct(field.get("parse_rate"))
        samples = "；".join(field.get("unparseable_samples", []))
        if "top_values" in field:
            samples = "；".join(f"{item['value']} × {count(item['count'])}" for item in field["top_values"][:3])
        field_rows.append([column, "数值" if column in data["numeric_columns"] else "类别 / 文本",
                           pct(field["missing_rate"]), parse,
                           *([pct(new["missing_rate"]) if new else "—", pct(new.get("parse_rate")) if new else "—"] if after else []),
                           samples or "—"])
    fields = table(["字段", "分析角色", "输入缺失率", "输入解析率",
                    *(["候选缺失率", "候选解析率"] if after else []), "输入失败样例 / 高频值"], field_rows)
    if delta and delta["examples"]:
        examples = table(["内部行号", "字段", "输入", "候选版"], [
            [row["row"], row["column"], row["before"], row["after"]] for row in delta["examples"]
        ])
        fields += f"<details><summary>查看逐格变化样例</summary>{examples}</details>"
    if after:
        residuals = [[column, count(field["unparseable"]), "；".join(field["unparseable_samples"])]
                     for column, field in after["fields"].items() if field.get("unparseable")]
        if residuals:
            fields += "<details open><summary>候选版仍无法解析的数值示例</summary>" + table(["字段", "计数", "示例"], residuals) + "</details>"
    if audit:
        elapsed = "—" if audit["wall_ms"] is None else f"{audit['wall_ms'] / 1000:.1f} 秒"
        audit_html = (
            "<section><h2>真实模型运行记录</h2>"
            f"<p>{escape(audit['model'] or '模型未知')} · 工具 {audit['tools']} 次 · 模型响应 {audit['responses']} 次"
            f" · {count(audit['total_tokens'])} token · 墙钟 {elapsed}。历史金额待查票据。</p>"
            + table(["日志序号", "观察到的事件"], [[event["sequence"], event["event"]] for event in audit["trace"]])
            + "</section>"
        )
    else:
        audit_html = ""
    template = Template(Path(__file__).with_name("quality_report.html").read_text(encoding="utf-8"))
    html = template.substitute(
        title=escape(data["title"]), context=escape(data["context"]), cards=overview,
        summary=summary, figures=chart_html, fields=fields, follow_up=follow_up(after or before), audit=audit_html,
        source=escape(data["source"]["name"]), sha=escape(data["source"]["sha256"]),
        versions=escape(" → ".join(version for version in data["versions"] if version) or "CSV 单次体检"),
        numeric=escape("、".join(data["numeric_columns"]) or "无"),
    )
    (output / "report.html").write_text(html, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", type=Path)
    source.add_argument("--workspace", type=Path)
    parser.add_argument("--before")
    parser.add_argument("--after")
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--numeric", nargs="*", help="Numeric fields, fixed across the comparisons")
    parser.add_argument("--distribution", help="Numeric column to plot")
    parser.add_argument("--title", default="数据质量分析报告")
    parser.add_argument("--context", default="使用同一统计口径检查输入和历史候选版本。")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--save-candidate", action="store_true", help="Copy the historical candidate as a CSV attachment")
    args = parser.parse_args()

    if args.csv and (args.before or args.after or args.audit or args.save_candidate):
        parser.error("Saved versions, audit and candidate attachments require --workspace.")
    if args.workspace:
        workspace = Workspace.open(args.workspace)
        before_version = args.before or workspace.meta()["base_version"]
        after_version = args.after or workspace.current_head()
        before = workspace.load_version(before_version)
        after = workspace.load_version(after_version) if after_version != before_version else None
        source = {"name": f"{workspace.dataset_id()} / input/source.csv", "sha256": workspace.source_sha256()}
    else:
        before, after = from_csv(args.csv), None
        before_version = after_version = None
        source = {"name": args.csv.name, "sha256": sha256_file(args.csv)}
    numeric = args.numeric
    if numeric is None:
        contracts = infer_contracts(before.frame, before.columns)
        numeric = [name for name, contract in contracts.items() if contract["type"] == "numeric"]
    if len(numeric) != len(set(numeric)) or set(numeric) - (set(before.columns) - {"_rid"}):
        parser.error("--numeric must list distinct business columns in the input.")
    if args.distribution and args.distribution not in numeric:
        parser.error("--distribution must be a numeric column.")
    if (args.audit or args.save_candidate) and after is None:
        parser.error("The audit or candidate attachment requires a distinct comparison version.")
    if after and set(numeric) - set(after.columns):
        parser.error("Compared versions must contain the selected numeric columns.")

    first, first_values = inspect_table(before, numeric)
    second, second_values = inspect_table(after, numeric) if after else (None, {})
    distribution_column = args.distribution or next(iter(numeric), None)
    data = {
        "schema_version": 1, "title": args.title, "context": args.context, "source": source,
        "versions": [before_version, after_version if after else None], "numeric_columns": numeric,
        "before": first, "after": second, "delta": compare_cells(before, after) if after else None,
        "histogram": histogram(first_values, second_values, distribution_column),
        "audit": audit_summary(workspace.root, args.audit, before_version, after_version) if args.audit else None,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    figures = save_figures(data, args.out_dir / "figures")
    render_html(data, figures, args.out_dir)
    atomic_write_json(args.out_dir / "metrics.json", data)
    if args.save_candidate:
        after.frame.drop(columns="_rid").to_csv(args.out_dir / "candidate.csv", index=False, encoding="utf-8-sig")
    print(f"Report: {args.out_dir / 'report.html'}")


if __name__ == "__main__":
    main()
