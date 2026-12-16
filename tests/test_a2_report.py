from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from a2_report import build_report, render  # noqa: E402


def write_audit(workspace: Path, events: list[dict]) -> Path:
    path = workspace / ".state" / "agent-cli" / "run_test.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n",
        encoding="utf-8",
    )
    return path


def test_report_prefers_structured_questions_over_legacy_duplicates(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "question.asked", "question_id": "q_001"},
        {"type": "question.answered", "question_id": "q_001"},
        {"type": "user.question", "question_id": "q_001"},
        {"type": "user.answer", "question_id": "q_001"},
    ])

    report = build_report(workspace, audit)

    assert report["questions"]["asked"] == 1
    assert report["questions"]["answered"] == 1
    assert report["questions"]["prose_questions"] is None
    assert report["questions"]["prose_questions_source"] == "unannotated"


def test_report_reads_legacy_question_events_when_structured_events_are_absent(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.question", "question_id": "q_001"},
        {"type": "user.answer", "question_id": "q_001"},
    ])

    report = build_report(workspace, audit)

    assert report["questions"]["asked"] == 1
    assert report["questions"]["answered"] == 1
    assert report["decisions"]["total"] == 1
    assert report["decisions"]["questions"]["choice"] == 1


def test_report_records_manual_prose_question_count(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "question.asked", "question_id": "q_001"},
        {"type": "question.answered", "question_id": "q_001"},
    ])

    report = build_report(workspace, audit, prose_questions=2)

    assert report["questions"]["asked"] == 1
    assert report["questions"]["prose_questions"] == 2
    assert report["questions"]["prose_questions_source"] == "manual"


def test_report_flags_verify_calls_without_assertions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "tool.start", "tool": "verify", "tool_call_id": "t1", "args": "{}"},
        {"type": "tool.end", "tool": "verify", "tool_call_id": "t1"},
        {
            "type": "tool.start",
            "tool": "verify",
            "tool_call_id": "t2",
            "args": json.dumps({"assertions": [{"kind": "row_count_leq", "value": 10}]}),
        },
        {"type": "tool.end", "tool": "verify", "tool_call_id": "t2"},
        {"type": "tool.start", "tool": "verify", "tool_call_id": "t3", "args": json.dumps({"assertions": []})},
        {"type": "tool.end", "tool": "verify", "tool_call_id": "t3"},
    ])

    report = build_report(workspace, audit)

    assert report["tools"]["verify_calls"] == 3
    assert report["tools"]["verify_without_assertions"] == 2
    assert report["tools"]["verify_unparsed_args"] == 0


def test_report_surfaces_reproducibility_hashes_and_plan_assumptions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    proposals = workspace / "runs" / "run_test" / "proposals"
    proposals.mkdir(parents=True)
    (proposals / "prop_test.json").write_text(json.dumps({
        "proposal_id": "prop_test",
        "base_version": "v_" + "0" * 24,
        "risk": "R2",
        "needs_approval": True,
        "policy_version": "p" * 64,
        "engine_version": "0.1.0",
        "opset_version": "ops.v1",
        "plan": {
            "uncertain": ["timezone assumed UTC", "country mapped to ISO alpha-2"],
            "cannot_express": {"reason": "no unit evidence", "detail": "convert_unit unavailable"},
        },
        "step_summary": [],
        "diff_summary": {},
        "flags": [],
    }), encoding="utf-8")
    audit = write_audit(workspace, [
        {
            "type": "session.start",
            "model": "mock/model",
            "mode": "review",
            "prompt_sha256": "a" * 64,
            "tool_contract_sha256": "b" * 64,
        },
    ])

    report = build_report(workspace, audit)

    assert report["prompt_sha256"] == "a" * 64
    assert report["tool_contract_sha256"] == "b" * 64
    proposal = report["proposals"][0]
    assert proposal["uncertain_count"] == 2
    assert proposal["semantic_commitment_count"] == 0
    assert proposal["assumptions_disclosed"] == 2
    assert proposal["cannot_express"] is True
    assert proposal["policy_version"] == "p" * 64
    assert proposal["engine_version"] == "0.1.0"
    assert proposal["opset_version"] == "ops.v1"
    text = render(report)
    assert "承诺 0 条" in text
    assert "模型自述 2 条" in text
    assert "含 cannot_express" in text


def test_report_marks_provider_retries_and_failed_turns_as_not_clean(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "pi.auto_retry_start"},
        {"type": "pi.auto_retry_end"},
        {"type": "agent.error", "message": "529 upstream is at capacity"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["retries"] == 1
    assert stability["failed_turns"] == 1
    assert stability["protocol_clean"] is False
    assert "529" in stability["error_messages"][0]
    assert "不可比" in render(report)

def test_report_sums_model_token_usage_without_estimating_missing_values(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {
            "type": "model.usage",
            "available": True,
            "input": 10,
            "output": 5,
            "cache_read": 3,
            "cache_write": 2,
            "reasoning": 1,
            "total_tokens": 20,
        },
        {
            "type": "model.usage",
            "available": True,
            "input": 7,
            "output": 4,
            "cache_read": 1,
            "cache_write": 0,
            "reasoning": 0,
            "total_tokens": 12,
        },
        {
            "type": "model.usage",
            "available": False,
            "input": None,
            "output": None,
            "cache_read": None,
            "cache_write": None,
            "reasoning": None,
            "total_tokens": None,
        },
    ])

    report = build_report(workspace, audit)

    usage = report["usage"]
    assert usage["status"] == "available"
    assert usage["responses"] == 3
    assert usage["available_responses"] == 2
    assert usage["missing_responses"] == 1
    assert usage["input_tokens"] == 17
    assert usage["output_tokens"] == 9
    assert usage["cache_read_tokens"] == 4
    assert usage["cache_write_tokens"] == 2
    assert usage["reasoning_tokens"] == 1
    assert usage["total_tokens"] == 32
    assert usage["non_cache_tokens"] is None
    assert report["gates"]["non_cache_tokens"]["status"] == "unknown"
    text = render(report)
    assert "Token:" in text
    assert "输入 17" in text
    assert "总计 32" in text


def test_report_computes_non_cache_tokens_and_fails_the_budget_gate(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {
            "type": "model.usage",
            "available": True,
            "input": 500_000,
            "output": 100_000,
            "cache_read": 9_000_000,
            "cache_write": 1_000,
            "reasoning": 0,
            "total_tokens": 9_601_000,
        },
    ])

    report = build_report(workspace, audit)

    usage = report["usage"]
    assert usage["non_cache_tokens"] == 601_000
    assert usage["total_tokens"] == 9_601_000
    gate = report["gates"]["non_cache_tokens"]
    assert gate["value"] == 601_000
    assert gate["limit"] == 500_000
    assert gate["status"] == "fail"
    text = render(report)
    assert "非缓存 token" in text
    assert "601,000 / 500,000" in text


def test_report_merges_approvals_and_questions_into_decisions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "timestamp": "2026-11-05T10:00:00Z", "text": "task"},
        {
            "type": "approval_view_shown",
            "timestamp": "2026-11-05T10:00:10Z",
            "proposalId": "prop_1",
        },
        {
            "type": "approval.decision",
            "timestamp": "2026-11-05T10:00:20Z",
            "proposalId": "prop_1",
            "decision": "approved",
            "reason": "hash_prefix_match",
        },
        {
            "type": "approval.commit",
            "timestamp": "2026-11-05T10:00:22Z",
            "proposalId": "prop_1",
        },
        {
            "type": "approval_view_shown",
            "timestamp": "2026-11-05T10:00:30Z",
            "proposalId": "prop_2",
        },
        {
            "type": "approval.decision",
            "timestamp": "2026-11-05T10:00:40Z",
            "proposalId": "prop_2",
            "decision": "rejected",
            "reason": "explicit_reject",
        },
        {
            "type": "question.asked",
            "timestamp": "2026-11-05T10:01:00Z",
            "question_id": "q_1",
            "kind": "preference",
            "blocking": True,
        },
        {
            "type": "question.answered",
            "timestamp": "2026-11-05T10:01:10Z",
            "question_id": "q_1",
            "choice_label": "保留重复行",
        },
        {
            "type": "question.asked",
            "timestamp": "2026-11-05T10:02:00Z",
            "question_id": "q_2",
            "kind": "scope",
            "blocking": True,
        },
        {
            "type": "question.defaulted",
            "timestamp": "2026-11-05T10:02:05Z",
            "question_id": "q_2",
            "default": "skip",
        },
        {
            "type": "question.asked",
            "timestamp": "2026-11-05T10:03:00Z",
            "question_id": "q_3",
            "kind": "preference",
            "blocking": True,
            "reason": "\\u6700\\u5c0f\\u6539\\u52a8\\u539f\\u5219",
        },
        {
            "type": "question.free_text",
            "timestamp": "2026-11-05T10:03:30Z",
            "question_id": "q_3",
            "text": "先报告重复数量，但本轮不批准删行。",
        },
        {"type": "session.end", "timestamp": "2026-11-05T10:05:00Z"},
    ])

    report = build_report(workspace, audit)

    decisions = report["decisions"]
    assert decisions["total"] == 5
    assert decisions["approvals"] == {"approved": 1, "rejected": 1}
    assert decisions["questions"] == {
        "asked": 3,
        "choice": 1,
        "default": 1,
        "free_text": 1,
        "unanswered": 0,
    }
    assert [item["kind"] for item in decisions["items"]] == [
        "approval", "approval", "question", "question", "question"
    ]
    timing = report["timing"]
    assert timing["turn_wall_ms"] == 300_000
    assert timing["approval_wait_total_ms"] == 22_000
    assert timing["question_wait_total_ms"] == 45_000
    assert timing["active_ms"] == 278_000
    assert timing["active_excluding_all_human_ms"] == 233_000
    assert report["gates"]["active"]["status"] == "pass"
    text = render(report)
    assert "提案批准 1" in text
    assert "提案明确拒绝 1" in text
    assert "自由文本「先报告重复数量" in text
    assert "问题：最小改动原则" in text
    assert "active（墙钟 − 审批等待）" in text

def test_report_classifies_a_clean_run_without_retries(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "text": "task"},
        {"type": "pi.turn_start", "turnIndex": 0},
        {"type": "pi.assistant_end", "stopReason": "stop", "errorMessage": None},
        {"type": "pi.turn_end", "stopReason": "stop"},
        {"type": "session.end"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["classification"] == "clean"
    assert stability["protocol_clean"] is True
    assert stability["retries"] == 0
    assert "clean" in render(report)


def test_report_classifies_a_retry_that_recovered_as_recovered(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "text": "task"},
        {"type": "pi.turn_start", "turnIndex": 0},
        {"type": "pi.assistant_end", "stopReason": "error", "errorMessage": "529 upstream is at capacity"},
        {"type": "pi.turn_end", "stopReason": "error"},
        {
            "type": "pi.auto_retry_start",
            "attempt": 1,
            "maxAttempts": 3,
            "delayMs": 2000,
            "errorMessage": "529 upstream is at capacity",
        },
        {"type": "pi.turn_start", "turnIndex": 1},
        {"type": "pi.assistant_end", "stopReason": "stop", "errorMessage": None},
        {"type": "pi.auto_retry_end", "success": True, "attempt": 1},
        {"type": "pi.turn_end", "stopReason": "stop"},
        {"type": "session.end"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["classification"] == "recovered"
    assert stability["protocol_clean"] is False
    assert stability["retries"] == 1
    assert stability["recovered_retries"] == 1
    assert stability["retry_history"][0]["error"] == "529 upstream is at capacity"
    text = render(report)
    assert "recovered" in text
    assert "仍计入本轮" in text
    assert "529" in text


def test_report_marks_a_retry_after_a_side_effect_as_dirty(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "text": "task"},
        {"type": "pi.turn_start", "turnIndex": 0},
        {"type": "tool.start", "tool": "propose_plan", "tool_call_id": "t1", "args": "{}"},
        {"type": "tool.end", "tool": "propose_plan", "tool_call_id": "t1", "isError": False},
        {"type": "pi.assistant_end", "stopReason": "error", "errorMessage": "503 service unavailable"},
        {"type": "pi.turn_end", "stopReason": "error"},
        {
            "type": "pi.auto_retry_start",
            "attempt": 1,
            "maxAttempts": 3,
            "delayMs": 2000,
            "errorMessage": "503 service unavailable",
        },
        {"type": "pi.turn_start", "turnIndex": 1},
        {"type": "pi.assistant_end", "stopReason": "stop", "errorMessage": None},
        {"type": "pi.auto_retry_end", "success": True, "attempt": 1},
        {"type": "session.end"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["classification"] == "dirty"
    assert "tool.start" in stability["classification_reason"]
    assert stability["retry_history"][0]["side_effects"] == ["tool.start"]
    assert "不可比" in render(report)


def test_report_marks_an_exhausted_retry_as_dirty(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "text": "task"},
        {"type": "pi.turn_start", "turnIndex": 0},
        {"type": "pi.assistant_end", "stopReason": "error", "errorMessage": "529 upstream is at capacity"},
        {
            "type": "pi.auto_retry_start",
            "attempt": 3,
            "maxAttempts": 3,
            "delayMs": 8000,
            "errorMessage": "529 upstream is at capacity",
        },
        {"type": "pi.auto_retry_end", "success": False, "attempt": 3, "finalError": "529 upstream is at capacity"},
        {"type": "agent.error", "message": "529 upstream is at capacity"},
        {"type": "session.end"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["classification"] == "dirty"
    assert "最终仍有失败回合" in stability["classification_reason"]
    assert "不可比" in render(report)


def test_report_marks_authentication_and_quota_errors_as_infra_failed(tmp_path: Path) -> None:
    for index, message in enumerate(("403 Forbidden", "insufficient_quota: no credit")):
        workspace = tmp_path / f"infra-{index}"
        audit = write_audit(workspace, [
            {"type": "session.start", "model": "mock/model", "mode": "review"},
            {"type": "user.message", "text": "task"},
            {"type": "pi.turn_start", "turnIndex": 0},
            {"type": "pi.assistant_end", "stopReason": "error", "errorMessage": message},
            {"type": "agent.error", "message": message},
            {"type": "session.end"},
        ])

        report = build_report(workspace, audit)

        stability = report["model_stability"]
        assert stability["classification"] == "infra_failed"
        assert stability["infra_errors"] == [message]
        text = render(report)
        assert "infra_failed" in text
        assert "不是模型能力失败" in text


def test_report_keeps_old_retry_logs_without_success_field_as_dirty(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "pi.auto_retry_start"},
        {"type": "pi.auto_retry_end"},
    ])

    report = build_report(workspace, audit)

    stability = report["model_stability"]
    assert stability["classification"] == "dirty"
    assert "旧日志" in stability["classification_reason"]


def test_report_honors_custom_active_limit(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    audit = write_audit(workspace, [
        {"type": "session.start", "model": "mock/model", "mode": "review"},
        {"type": "user.message", "text": "task", "timestamp": "2026-11-05T10:00:00Z"},
        {"type": "session.end", "timestamp": "2026-11-05T10:20:00Z"},
    ])

    default = build_report(workspace, audit)
    custom = build_report(workspace, audit, active_limit_ms=25 * 60 * 1000)

    assert default["timing"]["active_ms"] == 1_200_000
    assert default["gates"]["active"] == {"value": 1_200_000, "limit": 900_000, "status": "fail"}
    assert custom["gates"]["active"] == {"value": 1_200_000, "limit": 1_500_000, "status": "pass"}
