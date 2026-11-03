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
