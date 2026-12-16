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
import re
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
    parser.add_argument(
        "--active-limit-ms",
        type=int,
        default=ACTIVE_LIMIT_MS,
        help="active-time gate limit in milliseconds (default: 15 minutes)",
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


def summarize_usage(events: list[dict[str, Any]]) -> dict[str, Any]:
    records = [event for event in events if event.get("type") == "model.usage"]
    available = [record for record in records if record.get("available") is True]

    def total(key: str) -> int:
        result = 0
        for record in available:
            value = record.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                result += value
        return result

    if available:
        status = "available"
    elif records:
        status = "unavailable"
    else:
        status = "not_recorded"

    # reasoning_tokens is a subset of output_tokens; do not add it again.
    non_cache: int | None = None
    if available and len(available) == len(records):
        candidate = 0
        complete = True
        for record in available:
            input_tokens = record.get("input")
            output_tokens = record.get("output")
            cache_write = record.get("cache_write")
            if not isinstance(input_tokens, int) or isinstance(input_tokens, bool):
                complete = False
                break
            if not isinstance(output_tokens, int) or isinstance(output_tokens, bool):
                complete = False
                break
            if cache_write is not None and (
                not isinstance(cache_write, int) or isinstance(cache_write, bool)
            ):
                complete = False
                break
            candidate += input_tokens + output_tokens + (cache_write or 0)
        if complete:
            non_cache = candidate

    return {
        "status": status,
        "responses": len(records),
        "available_responses": len(available),
        "missing_responses": len(records) - len(available),
        "input_tokens": total("input"),
        "output_tokens": total("output"),
        "cache_read_tokens": total("cache_read"),
        "cache_write_tokens": total("cache_write"),
        "reasoning_tokens": total("reasoning"),
        "total_tokens": total("total_tokens"),
        "non_cache_tokens": non_cache,
    }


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


ACTIVE_LIMIT_MS = 15 * 60 * 1000
NON_CACHE_TOKEN_LIMIT = 500_000
MODEL_RESPONSE_LIMIT = 50


def gate(value: float | int | None, limit: float | int) -> dict[str, Any]:
    if value is None:
        status = "unknown"
    elif value <= limit:
        status = "pass"
    else:
        status = "fail"
    return {"value": value, "limit": limit, "status": status}


def format_duration(value_ms: float) -> str:
    total_seconds = int(round(value_ms / 1000))
    minutes, seconds = divmod(total_seconds, 60)
    if minutes:
        return f"{minutes}分{seconds}秒"
    return f"{seconds}秒"


_ESCAPED_UNICODE = re.compile(r"\\u([0-9a-fA-F]{4})")


def display_text(value: Any, limit: int | None = None) -> str:
    r"""Decode literal \uXXXX for display only; the JSON report keeps raw values."""
    text = str(value or "")
    text = _ESCAPED_UNICODE.sub(lambda match: chr(int(match.group(1), 16)), text)
    text = text.replace("\n", " ")
    if limit is not None and len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def summarize_decisions(events: list[dict[str, Any]]) -> dict[str, Any]:
    approvals: list[dict[str, Any]] = []
    for event in events:
        if event.get("type") != "approval.decision":
            continue
        approvals.append({
            "kind": "approval",
            "id": event.get("proposalId"),
            "outcome": event.get("decision"),
            "reason": event.get("reason"),
            "risk": event.get("risk"),
            "timestamp": event.get("timestamp"),
        })

    asked = [event for event in events if event.get("type") == "question.asked"]
    terminals = [
        event for event in events
        if event.get("type") in {"question.answered", "question.defaulted", "question.free_text"}
    ]
    if not asked:
        # Older traces used user.question / user.answer instead of question.*.
        asked = [event for event in events if event.get("type") == "user.question"]
        terminals = [event for event in events if event.get("type") == "user.answer"]
    used: set[int] = set()
    questions: list[dict[str, Any]] = []
    for question in asked:
        question_id = question.get("question_id")
        match_index = None
        for index, terminal in enumerate(terminals):
            if index in used:
                continue
            terminal_id = terminal.get("question_id")
            if question_id is not None and terminal_id is not None and terminal_id != question_id:
                continue
            match_index = index
            break
        if match_index is None:
            questions.append({
                "kind": "question",
                "id": question_id,
                "question_kind": question.get("kind"),
                "blocking": question.get("blocking"),
                "outcome": "unanswered",
                "label": None,
                "text": None,
                "default": None,
                "reason": question.get("reason"),
                "timestamp": question.get("timestamp"),
            })
            continue
        used.add(match_index)
        terminal = terminals[match_index]
        event_type = terminal.get("type")
        if event_type in {"question.answered", "user.answer"}:
            outcome = "choice"
        elif event_type == "question.defaulted":
            outcome = "default"
        else:
            outcome = "free_text"
        questions.append({
            "kind": "question",
            "id": question_id,
            "question_kind": question.get("kind"),
            "blocking": question.get("blocking"),
            "outcome": outcome,
            "label": terminal.get("choice_label") or terminal.get("answer"),
            "text": terminal.get("text"),
            "default": terminal.get("default"),
            "reason": question.get("reason"),
            "timestamp": terminal.get("timestamp"),
        })

    terminal_questions = [item for item in questions if item["outcome"] != "unanswered"]
    items = approvals + terminal_questions
    items.sort(key=lambda item: str(item.get("timestamp") or ""))
    return {
        "total": len(items),
        "approvals": {
            "approved": sum(1 for item in approvals if item["outcome"] == "approved"),
            "rejected": sum(1 for item in approvals if item["outcome"] == "rejected"),
        },
        "questions": {
            "asked": len(questions),
            "choice": sum(1 for item in questions if item["outcome"] == "choice"),
            "default": sum(1 for item in questions if item["outcome"] == "default"),
            "free_text": sum(1 for item in questions if item["outcome"] == "free_text"),
            "unanswered": sum(1 for item in questions if item["outcome"] == "unanswered"),
        },
        "items": items,
    }


def _total_ms(values: list[float | None]) -> float | None:
    if not values:
        return 0.0
    if any(value is None for value in values):
        return None
    return round(sum(value for value in values if value is not None), 1)


def summarize_timing(
    events: list[dict[str, Any]],
    first_user: dict[str, Any] | None,
    last_event: dict[str, Any] | None,
) -> dict[str, Any]:
    wall = ms_between(first_user, last_event) if first_user and last_event else None

    approval_waits: list[float | None] = []
    for index, shown in enumerate(events):
        if shown.get("type") != "approval_view_shown":
            continue
        proposal_id = shown.get("proposalId")
        decision_index = None
        for offset in range(index + 1, len(events)):
            candidate = events[offset]
            if (
                candidate.get("type") == "approval.decision"
                and candidate.get("proposalId") == proposal_id
            ):
                decision_index = offset
                break
        if decision_index is None:
            continue
        end = events[decision_index]
        if end.get("decision") == "approved":
            for offset in range(decision_index + 1, len(events)):
                candidate = events[offset]
                if (
                    candidate.get("type") == "approval.commit"
                    and candidate.get("proposalId") == proposal_id
                ):
                    end = candidate
                    break
        approval_waits.append(ms_between(shown, end))

    question_waits: list[float | None] = []
    for index, question in enumerate(events):
        if question.get("type") != "question.asked":
            continue
        question_id = question.get("question_id")
        for offset in range(index + 1, len(events)):
            candidate = events[offset]
            if candidate.get("type") not in {
                "question.answered", "question.defaulted", "question.free_text"
            }:
                continue
            terminal_id = candidate.get("question_id")
            if question_id is not None and terminal_id is not None and terminal_id != question_id:
                continue
            question_waits.append(ms_between(question, candidate))
            break

    approval_total = _total_ms(approval_waits)
    question_total = _total_ms(question_waits)
    active = (
        round(wall - approval_total, 1)
        if wall is not None and approval_total is not None
        else None
    )
    active_excluding_all_human = (
        round(wall - approval_total - question_total, 1)
        if wall is not None and approval_total is not None and question_total is not None
        else None
    )
    return {
        "turn_wall_ms": wall,
        "approval_wait_ms": approval_waits,
        "approval_wait_total_ms": approval_total,
        "question_wait_ms": question_waits,
        "question_wait_total_ms": question_total,
        "human_wait_total_ms": (
            round(approval_total + question_total, 1)
            if approval_total is not None and question_total is not None
            else None
        ),
        "active_ms": active,
        "active_excluding_all_human_ms": active_excluding_all_human,
    }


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


INFRA_ERROR_PATTERN = re.compile(
    r"\b(401|402|403)\b|insufficient_quota|quota|billing|credit balance|"
    r"unauthorized|forbidden|invalid api key|authentication",
    re.IGNORECASE,
)
# 一次重试窗口内出现这些事件，说明失败前已经对外部世界产生了动作或拿到了人的回答。
# 保守起见把只读工具也算进来：宁可把一次可恢复运行判脏，也不把“模型忘了自己做过什么”的运行当干净样本。
SIDE_EFFECT_EVENT_TYPES = {
    "tool.start",
    "approval.decision",
    "approval.commit",
    "question.answered",
    "question.defaulted",
    "question.free_text",
}


def classify_stability(events: list[dict[str, Any]]) -> dict[str, Any]:
    """按 Pi 的真实重试行为给一次运行分类，不修改原始事件。"""
    retries: list[dict[str, Any]] = []
    current_side_effects: list[str] = []
    errors: list[str] = []
    infra_errors: list[str] = []
    aborted = False
    assistant_failed = False
    retry_errors: list[str] = []

    for event in events:
        event_type = str(event.get("type", ""))
        if event_type in {"user.message", "pi.turn_start"}:
            current_side_effects = []
            continue
        if event_type in SIDE_EFFECT_EVENT_TYPES:
            current_side_effects.append(event_type)
            continue
        if event_type == "pi.assistant_end":
            stop_reason = event.get("stopReason")
            if stop_reason == "aborted":
                aborted = True
                assistant_failed = True
            elif stop_reason == "error":
                assistant_failed = True
            else:
                assistant_failed = False
            continue
        if event_type == "agent.error":
            message = str(event.get("message", ""))
            if message and message not in errors:
                errors.append(message)
            continue
        if event_type == "pi.auto_retry_start":
            message = str(event.get("errorMessage", "") or "")
            if message:
                retry_errors.append(message)
            retries.append({
                "attempt": event.get("attempt"),
                "max_attempts": event.get("maxAttempts"),
                "delay_ms": event.get("delayMs"),
                "error": message,
                "side_effects": list(current_side_effects),
                "resolved": None,
            })
            continue
        if event_type == "pi.auto_retry_end":
            if event.get("success") is True:
                for retry in retries:
                    if retry["resolved"] is None:
                        retry["resolved"] = True
            elif event.get("success") is False:
                final_error = str(event.get("finalError", "") or "")
                for retry in retries:
                    if retry["resolved"] is None:
                        retry["resolved"] = False
                        if final_error:
                            retry["final_error"] = final_error
            # 旧日志的 payload 是 {}：success 缺失，保持 resolved=None，按“无法判定”处理。

    for message in errors + retry_errors + [
        str(retry.get("final_error", "")) for retry in retries
    ]:
        if message and INFRA_ERROR_PATTERN.search(message):
            if message not in infra_errors:
                infra_errors.append(message)

    if infra_errors:
        classification = "infra_failed"
        reason = "基础设施错误（鉴权、余额或供应商拒绝），不是模型能力失败"
    elif errors or assistant_failed:
        classification = "dirty"
        reason = "最终仍有失败回合"
    elif aborted:
        classification = "dirty"
        reason = "本轮被中止（aborted），不能作为能力样本"
    elif not retries:
        classification = "clean"
        reason = "无重试、无失败回合"
    elif any(retry["resolved"] is not True for retry in retries):
        classification = "dirty"
        reason = "重试最终未成功，或旧日志缺少重试结果"
    else:
        dirty_retries = [retry for retry in retries if retry["side_effects"]]
        if dirty_retries:
            classification = "dirty"
            kinds = sorted({kind for retry in dirty_retries for kind in retry["side_effects"]})
            reason = "失败发生前本轮已有副作用：" + "、".join(kinds)
        else:
            classification = "recovered"
            reason = "可重试错误后成功；失败回合已从模型投影删除"

    return {
        "classification": classification,
        "classification_reason": reason,
        "retry_history": retries,
        "infra_errors": infra_errors[:5],
        "aborted": aborted,
    }


def build_report(workspace: Path, audit: Path, prose_questions: int | None = None, active_limit_ms: int = ACTIVE_LIMIT_MS) -> dict[str, Any]:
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

    approval_decisions = [event for event in events if event.get("type") == "approval.decision"]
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
    timing = summarize_timing(events, first_user, last_event)
    usage = summarize_usage(events)
    stability = classify_stability(events)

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
        "usage": usage,
        "decisions": summarize_decisions(events),
        "approvals": {
            "decisions": len(approval_decisions),
            "commits": len(commits),
            "decisions_detail": [
                {"proposal_id": event.get("proposalId"), "decision": event.get("decision")}
                for event in approval_decisions
            ],
        },
        "model_stability": {
            "classification": stability["classification"],
            "classification_reason": stability["classification_reason"],
            "retries": len(model_retries),
            "failed_turns": len(model_errors),
            "recovered_retries": (
                len(model_retries)
                if stability["classification"] == "recovered"
                else 0
            ),
            "retry_history": stability["retry_history"],
            "infra_errors": stability["infra_errors"],
            "aborted": stability["aborted"],
            "error_messages": [
                str(event.get("message", ""))[:300] for event in model_errors
            ],
            "protocol_clean": stability["classification"] == "clean",
        },
        "questions": {
            "asked": len(questions),
            "answered": len(answered),
            "prose_questions": prose_questions,
            "prose_questions_source": "manual" if prose_questions is not None else "unannotated",
        },
        "timing": timing,
        "gates": {
            "active": gate(timing["active_ms"], active_limit_ms),
            "non_cache_tokens": gate(usage["non_cache_tokens"], NON_CACHE_TOKEN_LIMIT),
            "model_responses": gate(usage["responses"], MODEL_RESPONSE_LIMIT),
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
    usage = report["usage"]
    if usage["status"] == "available":
        lines.append(
            "Token: "
            f"输入 {usage['input_tokens']}，输出 {usage['output_tokens']}，"
            f"缓存读 {usage['cache_read_tokens']}，缓存写 {usage['cache_write_tokens']}，"
            f"总计 {usage['total_tokens']}"
        )
        if usage["reasoning_tokens"]:
            lines.append(f"  其中 reasoning {usage['reasoning_tokens']}（已含在输出中）")
        if usage["missing_responses"]:
            lines.append(f"  另有 {usage['missing_responses']} 次模型响应未报告 usage")
    elif usage["status"] == "unavailable":
        lines.append("Token: 模型响应未报告 usage（不估算）")
    else:
        lines.append("Token: 旧日志未记录 usage")
    if usage["non_cache_tokens"] is not None:
        lines.append(f"  非缓存 token（输入+输出+缓存写）: {usage['non_cache_tokens']}")
    elif usage["status"] == "available":
        lines.append("  非缓存 token: 无法完整计算（有响应未报告 usage，或缺少 input/output）")
    if tools.get("verify_calls"):
        note = ""
        if tools.get("verify_unparsed_args"):
            note = f"，另有 {tools['verify_unparsed_args']} 次参数无法解析"
        lines.append(
            f"  内容校验: verify 调用 {tools['verify_calls']} 次，"
            f"其中 {tools['verify_without_assertions']} 次没有断言（未做内容验证）{note}"
        )
    decisions = report["decisions"]
    approvals = report["approvals"]
    questions_summary = report["questions"]
    lines.append(
        f"决定: {decisions['total']} 次"
        f"（提案批准 {decisions['approvals']['approved']}，提案明确拒绝 {decisions['approvals']['rejected']}；"
        f"提问选择 {decisions['questions']['choice']}，默认回退 {decisions['questions']['default']}，"
        f"自由文本 {decisions['questions']['free_text']}"
        + (
            f"，未回答 {decisions['questions']['unanswered']}"
            if decisions["questions"]["unanswered"]
            else ""
        )
        + f"；提案提交 {approvals['commits']} 次）"
    )
    for item in decisions["items"]:
        if item["kind"] == "approval":
            label = "批准" if item["outcome"] == "approved" else "拒绝"
            reason = f"，原因 {item['reason']}" if item.get("reason") else ""
            lines.append(f"  - 提案 {item['id']}: {label}{reason}")
            continue
        prefix = f"  - 提问 {item['id']}"
        if item.get("question_kind"):
            prefix += f"（{item['question_kind']}）"
        reason = display_text(item.get("reason"), 40)
        reason_text = f"；问题：{reason}" if reason else ""
        if item["outcome"] == "choice":
            label = display_text(item.get("label"), 80)
            lines.append(prefix + f": 选择「{label}」" + reason_text)
        elif item["outcome"] == "default":
            default = display_text(item.get("default"), 80)
            lines.append(prefix + f": 默认回退「{default}」" + reason_text)
        else:
            answer = display_text(item.get("text"), 80)
            lines.append(prefix + f": 自由文本「{answer}」" + reason_text)
    stability = report["model_stability"]
    classification = stability["classification"]
    if classification == "clean":
        lines.append("模型稳定性: clean；重试 0 次，失败回合 0 次（协议上干净）")
    elif classification == "recovered":
        lines.append(
            f"模型稳定性: recovered；重试 {stability['retries']} 次后成功，"
            "失败回合已从模型投影删除（原始审计保留）"
        )
        lines.append("  注：重试尝试的 token 与时间仍计入本轮，不能当作零成本。")
    elif classification == "infra_failed":
        lines.append(
            "模型稳定性: infra_failed（基础设施错误，不是模型能力失败）；"
            "修好配置后换新 Root 重跑，不要拿这次结果比较能力"
        )
    else:
        lines.append(
            f"模型稳定性: dirty；重试 {stability['retries']} 次，失败回合 {stability['failed_turns']} 次"
            "（不可比；需要重跑这个槽位）"
        )
        lines.append(f"  原因: {stability['classification_reason']}")
    if classification in {"recovered", "dirty"}:
        for retry in stability["retry_history"]:
            attempt = retry.get("attempt")
            error = retry.get("error") or retry.get("final_error") or "未记录错误文本"
            side_effects = retry.get("side_effects") or []
            suffix = f"；副作用 {len(side_effects)} 个" if side_effects else ""
            lines.append(f"  - 第 {attempt} 次重试: {display_text(error, 160)}{suffix}")
    if classification != "clean":
        for message in stability["error_messages"]:
            lines.append(f"  - 失败回合: {display_text(message, 160)}")
    if classification == "infra_failed":
        for message in stability["infra_errors"]:
            lines.append(f"  - 基础设施错误: {display_text(message, 160)}")
    prose = questions_summary.get("prose_questions")
    prose_text = "未标注" if prose is None else str(prose)
    lines.append(
        f"正文散问: {prose_text}（人工计数）；结构化提问共 {questions_summary['asked']} 次，"
        f"其中已回答 {questions_summary['answered']} 次"
    )
    timing = report["timing"]
    if timing["turn_wall_ms"] is not None:
        lines.append(f"本轮墙钟: {format_duration(timing['turn_wall_ms'])}（{timing['turn_wall_ms']} ms）")
    waits = [value for value in timing["approval_wait_ms"] if value is not None]
    if waits:
        total = timing["approval_wait_total_ms"]
        total_text = f"；合计 {format_duration(total)}" if total is not None else "；合计无法完整计算"
        lines.append(
            "审批等待: "
            + "，".join(f"{format_duration(value)}（{value} ms）" for value in waits)
            + total_text
        )
    question_waits = [value for value in timing["question_wait_ms"] if value is not None]
    if question_waits:
        total = timing["question_wait_total_ms"]
        total_text = f"；合计 {format_duration(total)}" if total is not None else "；合计无法完整计算"
        lines.append(
            "提问等待: "
            + "，".join(f"{format_duration(value)}（{value} ms）" for value in question_waits)
            + total_text
        )
    if timing["active_ms"] is not None:
        lines.append(
            f"active（墙钟 − 审批等待）: {format_duration(timing['active_ms'])}"
            f"（{timing['active_ms']} ms）"
        )
    if timing["active_excluding_all_human_ms"] is not None:
        lines.append(
            f"active（再扣除提问等待，参考）: "
            f"{format_duration(timing['active_excluding_all_human_ms'])}"
            f"（{timing['active_excluding_all_human_ms']} ms）"
        )
    gates = report["gates"]
    for label, item in (
        ("active", gates["active"]),
        ("非缓存 token", gates["non_cache_tokens"]),
        ("模型响应", gates["model_responses"]),
    ):
        if item["status"] == "unknown":
            lines.append(f"预算闸 {label}: 无法判定（数据缺失）")
            continue
        verdict = "通过" if item["status"] == "pass" else "超限"
        if label == "active":
            value_text = format_duration(item["value"])
            limit_text = format_duration(item["limit"])
        else:
            value_text = f"{item['value']:,}"
            limit_text = f"{item['limit']:,}"
        lines.append(f"预算闸 {label}: {value_text} / {limit_text}（{verdict}）")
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
    if args.active_limit_ms <= 0:
        raise SystemExit("--active-limit-ms must be a positive integer")
    report = build_report(workspace, audit, prose_questions=args.prose_questions, active_limit_ms=args.active_limit_ms)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).resolve().write_text(text, encoding="utf-8")
    sys.stdout.write(text if args.json else render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
