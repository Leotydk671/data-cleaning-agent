from __future__ import annotations

from pathlib import Path

from dq_core.session import AgentSession
from dq_core.workspace import Workspace


def make_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text("id,note\nA,x\nB,y\n", encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def test_detect_scope_says_absence_is_not_cleanliness(tmp_path: Path) -> None:
    session = AgentSession(make_workspace(tmp_path), autonomy="review")
    report = session.detect()

    assert report["issues"] == []
    scope = report["detection_scope"]
    assert scope["finding_count"] == 0
    assert scope["absence_is_not_cleanliness"] is True
    assert "duplicate_rows" in scope["covered_issue_kinds"]
    assert "near_duplicate_rows" in scope["covered_issue_kinds"]
    assert any("not a clean-data certificate" in item for item in scope["limits"])


def test_verify_scope_covers_only_the_named_assertions(tmp_path: Path) -> None:
    session = AgentSession(make_workspace(tmp_path), autonomy="review")
    report = session.verify([{"kind": "row_count_leq", "value": 10}])

    assert report["ok"] is True
    scope = report["verification_scope"]
    assert scope["kind"] == "assertions_only"
    assert scope["assertion_count"] == 1
    assert "not a clean-data certificate" in scope["does_not_establish"]