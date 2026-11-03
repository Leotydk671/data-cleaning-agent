#!/usr/bin/env python3
"""Report one A2 run from its own audit log and proposal records.

This is deliberately a *report*, not a score. It records what happened:
tool counts/errors, approval count, question count, wall-clock latency,
evidence coverage and per-column changes. It does not read an oracle and
does not decide whether the cleaning was semantically correct.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dq_core.approval_view import evidence_status, semantic_commitments  # noqa: E402
from dq_core.workspace import Workspace  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize one dq A2 run")
    parser.add_argument("--workspace", required=True, help="initialized dq workspace")
    parser.add_argument("--audit", help="specific audit JSONL; default: newest in .state/agent-cli")
    parser.add_argument("--out", help="write the machine-readable report here")
    parser.add_argument("--json", action="store_true", help="print JSON only")
    parser.add_argument(
        "--prose-questions",
        type=int,
        default=None,
        help="manually counted questions asked in prose (not via ask_user); omit if not annotated",
    )
    return parser.parse_args()


def read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def newest_audit(workspace: Path) -> Path:
    directory = workspace / ".state" / "agent-cli"
    files = sorted(directory.glob("*.jsonl"), key=lambda item: item.stat().st_mtime)
    if not files:
        raise SystemExit(f"no audit JSONL under {directory}")
    return files[-1]


def timestamp(event: dict[str, Any]) -> datetime | None:
    value = event.get("timestamp")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def ms_between(left: dict[str, Any], right: dict[str, Any]) -> float | None:
    start = timestamp(left)
    end = timestamp(right)
    if start is None or end is None:
        return None
    return round((end - start).total_seconds() * 1000, 1)


def pair_tools(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    starts = [event for event in events if event.get("type") == "tool.start"]
    ends = [event for event in events if event.get("type") == "tool.end"]
    used: set[int] = set()
    pairs: list[dict[str, Any]] = []
    for start in starts:
        match = None
        call_id = start.get("tool_call_id")
        if call_id:
            for index, end in enumerate(ends):
                if index not in used and end.get("tool_call_id") == call_id:
                    match = (index, end)
                    break
        if match is None:
            for index, end in enumerate(ends):
                if index not in used and end.get("tool") == start.get("tool"):
                    match = (index, end)
                    break
        if match is None:
            pairs.append({"start": start, "end": None})
            continue
        index, end = match
        used.add(index)
        pairs.append({"start": start, "end": end})
    return pairs


def proposal_records(workspace: Path, run_id: str) -> list[dict[str, Any]]:
    proposals: list[dict[str, Any]] = []
    run_dir = workspace / "runs" / run_id
    for path in sorted((run_dir / "proposals").glob("*.json")):
        try:
            proposals.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return proposals


def summarize_proposal(proposal: dict[str, Any]) -> dict[str, Any]:
    steps = proposal.get("step_summary") if isinstance(proposal.get("step_summary"), list) else []
    statuses: list[str] = []
    by_column: dict[str, int] = {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        status, _kinds = evidence_status(step)
        statuses.append(status)
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        diff = step.get("diff") if isinstance(step.get("diff"), dict) else {}
        column = params.get("column")
        if isinstance(column, str):
            by_column[column] = by_column.get(column, 0) + int(diff.get("changed_cells", 0) or 0)
    required_present = statuses.count("required_present")
    required_missing = statuses.count("required_missing")
    required_total = required_present + required_missing
    summary = proposal.get("diff_summary") if isinstance(proposal.get("diff_summary"), dict) else {}
    flags = proposal.get("flags") if isinstance(proposal.get("flags"), list) else []
    plan = proposal.get("plan") if isinstance(proposal.get("plan"), dict) else {}
    uncertain = plan.get("uncertain") if isinstance(plan.get("uncertain"), list) else []
    cannot_express = plan.get("cannot_express") if isinstance(plan.get("cannot_express"), dict) else None
    commitments = semantic_commitments(proposal)
    return {
        "proposal_id": proposal.get("proposal_id"),
        "base_version": proposal.get("base_version"),
        "risk": proposal.get("risk"),
        "needs_approval": proposal.get("needs_approval"),
        "policy_version": proposal.get("policy_version"),
        "engine_version": proposal.get("engine_version"),
        "opset_version": proposal.get("opset_version"),
        "uncertain_count": len(uncertain),
        "semantic_commitment_count": len(commitments),
        "assumptions_disclosed": len(commitments) + len(uncertain),
        "cannot_express": cannot_express is not None,
        "steps": len(steps),
        "changed_cells": int(summary.get("changed_cells", 0) or 0),
        "rows_before": int(summary.get("rows_before", 0) or 0),
        "rows_after": int(summary.get("rows_after", 0) or 0),
        "columns_before": int(summary.get("columns_before", 0) or 0),
        "columns_after": int(summary.get("columns_after", 0) or 0),
        "flags": [flag.get("code") for flag in flags if isinstance(flag, dict)],
        "evidence_status_counts": {
            "required_present": required_present,
            "required_missing": required_missing,
            "not_required": statuses.count("not_required"),
            "no_independent_evidence": statuses.count("no_independent_evidence"),
            "unknown": statuses.count("unknown"),
        },
        "required_evidence_coverage": (
            round(required_present / required_total, 4) if required_total else None
        ),
        "no_independent_evidence_share": (
            round(statuses.count("no_independent_evidence") / len(steps), 4) if steps else None
        ),
        "changed_cells_by_step_column": dict(sorted(by_column.items())),
        "change_inventory": summary.get("change_inventory", []),
    }


def count_verify_calls(pairs: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Return (verify_calls, without_assertions, unparsed_args)."""
    calls = 0
    without_assertions = 0
    unparsed = 0
    for pair in pairs:
        start = pair["start"]
        if start.get("tool") != "verify":
            continue
        calls += 1
        raw = start.get("args")
        if not isinstance(raw, str):
            unparsed += 1
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            unparsed += 1
            continue
        assertions = parsed.get("assertions") if isinstance(parsed, dict) else None
        if not isinstance(assertions, list) or not assertions:
            without_assertions += 1
    return calls, without_assertions, unparsed


def build_report(workspace: Path, audit: Path, prose_questions: int | None = None) -> dict[str, Any]:
    events = read_events(audit)
    session_start = next((event for event in events if event.get("type") == "session.start"), {})
    pairs = pair_tools(events)
    tool_counts: dict[str, int] = {}
    tool_errors = 0
    tool_durations: list[float | None] = []
    for pair in pairs:
        start = pair["start"]
        end = pair["end"]
        tool = str(start.get("tool"))
        tool_counts[tool] = tool_counts.get(tool, 0) + 1
        failed = bool(end and end.get("isError"))
        tool_result = next(
            (
                event
                for event in events
                if event.get("type") == "tool.result"
                and event.get("tool_call_id")
                and event.get("tool_call_id") == start.get("tool_call_id")
            ),
            None,
        )
        if tool_result is not None and tool_result.get("ok") is False:
            failed = True
        if failed:
            tool_errors += 1
        tool_durations.append(ms_between(start, end) if end else None)

    verify_calls, verify_without_assertions, verify_unparsed = count_verify_calls(pairs)

    decisions = [event for event in events if event.get("type") == "approval.decision"]
    commits = [event for event in events if event.get("type") == "approval.commit"]
    model_retries = [event for event in events if event.get("type") == "pi.auto_retry_start"]
    model_errors = [event for event in events if event.get("type") == "agent.error"]
    structured_questions = [
        event for event in events
        if event.get("type") == "question.asked"
    ]
    legacy_questions = [event for event in events if event.get("type") == "user.question"]
    questions = structured_questions or legacy_questions
    structured_answers = [
        event for event in events
        if event.get("type") in {"question.answered", "question.defaulted", "question.free_text"}
    ]
    legacy_answers = [event for event in events if event.get("type") == "user.answer"]
    answered = structured_answers or legacy_answers
    user_messages = [event for event in events if event.get("type") == "user.message"]
    first_user = user_messages[0] if user_messages else None
    last_event = events[-1] if events else None
    approval_waits: list[float | None] = []
    shown = None
    for event in events:
        if event.get("type") == "approval_view_shown":
            shown = event
        elif event.get("type") == "approval.commit" and shown is not None:
            approval_waits.append(ms_between(shown, event))
            shown = None

    run_id = audit.stem
    proposals = [summarize_proposal(proposal) for proposal in proposal_records(workspace, run_id)]
    head_now = None
    try:
        head_now = Workspace(workspace).current_head()
    except Exception:
        pass

    return {
        "schema_version": 1,
        "workspace": str(workspace),
        "audit": str(audit),
        "run_id": run_id,
        "model": session_start.get("model"),
        "mode": session_start.get("mode"),
        "prompt_sha256": session_start.get("prompt_sha256"),
        "tool_contract_sha256": session_start.get("tool_contract_sha256"),
        "head_at_start": session_start.get("head"),
        "head_now": head_now,
        "task": [event.get("text") for event in user_messages],
        "tools": {
            "calls": len(pairs),
            "by_tool": dict(sorted(tool_counts.items())),
            "errors": tool_errors,
            "verify_calls": verify_calls,
            "verify_without_assertions": verify_without_assertions,
            "verify_unparsed_args": verify_unparsed,
            "durations_ms": tool_durations,
            "total_duration_ms": round(sum(value for value in tool_durations if value is not None), 1),
        },
        "approvals": {
            "decisions": len(decisions),
            "commits": len(commits),
            "decisions_detail": [
                {"proposal_id": event.get("proposalId"), "decision": event.get("decision")}
                for event in decisions
            ],
        },
        "model_stability": {
            "retries": len(model_retries),
            "failed_turns": len(model_errors),
            "error_messages": [
                str(event.get("message", ""))[:300] for event in model_errors
            ],
            "protocol_clean": not model_retries and not model_errors,
        },
        "questions": {
            "asked": len(questions),
            "answered": len(answered),
            "prose_questions": prose_questions,
            "prose_questions_source": "manual" if prose_questions is not None else "unannotated",
        },
        "timing": {
            "turn_wall_ms": ms_between(first_user, last_event) if first_user and last_event else None,
            "approval_wait_ms": approval_waits,
        },
        "proposals": proposals,
    }


def render(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("A2 run 报告（只记录事实，不是质量分数）")
    lines.append(f"工作区: {report['workspace']}")
    lines.append(f"审计日志: {report['audit']}")
    lines.append(f"模型: {report['model']}   模式: {report['mode']}   run: {report['run_id']}")
    prompt_hash = report.get("prompt_sha256")
    tools_hash = report.get("tool_contract_sha256")
    if prompt_hash or tools_hash:
        def short(value: str | None) -> str:
            return value[:12] + "…" if value else "<未记录>"
        lines.append(f"可复现: prompt {short(prompt_hash)}   工具契约 {short(tools_hash)}")
    else:
        lines.append("可复现: <旧日志未记录 prompt / 工具契约哈希>")
    lines.append(f"起点 HEAD: {report['head_at_start'] or '<未记录>'}")
    lines.append(f"当前 HEAD: {report['head_now'] or '<未知>'}")
    if report["task"]:
        lines.append("任务:")
        for text in report["task"]:
            lines.append(f"  - {text}")
    tools = report["tools"]
    lines.append(f"工具: {tools['calls']} 次，错误 {tools['errors']} 次，工具耗时合计 {tools['total_duration_ms']} ms")
    if tools["by_tool"]:
        lines.append("  次数: " + "，".join(f"{name} {count}" for name, count in tools["by_tool"].items()))
    if tools.get("verify_calls"):
        note = ""
        if tools.get("verify_unparsed_args"):
            note = f"，另有 {tools['verify_unparsed_args']} 次参数无法解析"
        lines.append(
            f"  内容校验: verify 调用 {tools['verify_calls']} 次，"
            f"其中 {tools['verify_without_assertions']} 次没有断言（未做内容验证）{note}"
        )
    approvals = report["approvals"]
    lines.append(f"审批: {approvals['decisions']} 次决定，{approvals['commits']} 次提交")
    for item in approvals["decisions_detail"]:
        lines.append(f"  - {item['proposal_id']}: {item['decision']}")
    stability = report["model_stability"]
    if stability["protocol_clean"]:
        lines.append("模型稳定性: 重试 0 次，失败回合 0 次（协议上干净）")
    else:
        lines.append(
            f"模型稳定性: 重试 {stability['retries']} 次，失败回合 {stability['failed_turns']} 次"
            "（不可比；需要重跑这个槽位）"
        )
        for message in stability["error_messages"]:
            lines.append(f"  - 失败回合: {message}")
    questions = report["questions"]
    prose = questions.get("prose_questions")
    prose_text = "未标注" if prose is None else str(prose)
    lines.append(
        f"提问: 结构化发起 {questions['asked']}，散文 {prose_text}（人工计数）；回答 {questions['answered']}"
    )
    timing = report["timing"]
    if timing["turn_wall_ms"] is not None:
        lines.append(f"本轮总耗时: {timing['turn_wall_ms']} ms")
    waits = [value for value in timing["approval_wait_ms"] if value is not None]
    if waits:
        lines.append("审批等待: " + "，".join(f"{value} ms" for value in waits))
    for proposal in report["proposals"]:
        counts = proposal["evidence_status_counts"]
        coverage = proposal["required_evidence_coverage"]
        notes = [
            f"承诺 {proposal.get('semantic_commitment_count', 0)} 条",
            f"模型自述 {proposal.get('uncertain_count', 0)} 条",
        ]
        if proposal.get("cannot_express"):
            notes.append("含 cannot_express")
        versions = " ".join(
            value for value in (
                proposal.get("policy_version"),
                proposal.get("engine_version"),
                proposal.get("opset_version"),
            ) if value
        )
        lines.append(
            f"提案 {proposal['proposal_id']}: {proposal['steps']} 步，"
            f"{proposal['changed_cells']} 个单元格，风险 {proposal['risk']}，"
            + "，".join(notes)
        )
        if versions:
            lines.append(f"  版本: {versions}")
        lines.append(
            "  证据: "
            f"有 {counts['required_present']}，缺 {counts['required_missing']}，"
            f"不要求 {counts['not_required']}，无独立 {counts['no_independent_evidence']}；"
            + ("要求覆盖率 " + f"{coverage:.1%}" if coverage is not None else "要求覆盖率 <无要求步骤>")
        )
        if proposal["changed_cells_by_step_column"]:
            lines.append(
                "  逐列改动: "
                + "，".join(f"{column} {count}" for column, count in proposal["changed_cells_by_step_column"].items())
            )
        if proposal["flags"]:
            lines.append("  风险标记: " + "，".join(str(code) for code in proposal["flags"]))
    lines.append("说明: 逐列改动来自步骤参数与 diff 计数；没有读取 oracle，也不判断语义是否正确。")
    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    if args.prose_questions is not None and args.prose_questions < 0:
        raise SystemExit("--prose-questions must be a non-negative integer")
    workspace = Path(args.workspace).resolve()
    audit = Path(args.audit).resolve() if args.audit else newest_audit(workspace).resolve()
    report = build_report(workspace, audit, prose_questions=args.prose_questions)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).resolve().write_text(text, encoding="utf-8")
    sys.stdout.write(text if args.json else render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
