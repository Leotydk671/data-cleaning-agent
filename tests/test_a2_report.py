from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from a2_report import build_report  # noqa: E402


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
