"""Lock the meaning of the two autonomy modes.

The names are counter-intuitive: `review` is the strict one, `guarded` is the
permissive one. The canonical definition lives in
docs/concepts/02-canonical-terms.md. These tests exist so the two cannot be
swapped by accident, and so the documentation cannot silently drift from the
code.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dq_core.session import AgentSession
from dq_core.workspace import Workspace


PADDED_CSV = "id,note\nA, x \nB, y \n"


def make_workspace(tmp_path: Path, csv_text: str = PADDED_CSV) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(csv_text, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def normalize_plan(workspace: Workspace) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "normalize_text",
            "params": {"column": "note", "operations": ["strip"]},
            "scope": {"kind": "all"},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def drop_column_plan(workspace: Workspace) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "drop_column",
            "params": {"column": "note"},
            "scope": {"kind": "all"},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def literal_write_plan(workspace: Workspace) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "set_cell",
            "params": {"column": "note", "value": "z"},
            "scope": {"kind": "rids", "rids": [1]},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def test_review_is_the_strict_mode(tmp_path: Path) -> None:
    """Documented: `review` requires approval for every proposal, even low risk."""
    workspace = make_workspace(tmp_path)
    proposal = AgentSession(workspace, autonomy="review").propose_plan(normalize_plan(workspace))
    assert proposal["flags"] == []
    assert proposal["needs_approval"] is True


def test_guarded_is_the_permissive_mode(tmp_path: Path) -> None:
    """Documented: `guarded` auto-commits low risk, and the low-risk case here has no flags."""
    workspace = make_workspace(tmp_path)
    proposal = AgentSession(workspace, autonomy="guarded").propose_plan(normalize_plan(workspace))
    assert proposal["flags"] == []
    assert proposal["needs_approval"] is False


@pytest.mark.parametrize("plan_factory", [drop_column_plan, literal_write_plan])
def test_guarded_still_stops_for_dangerous_or_unevidenced_steps(tmp_path: Path, plan_factory) -> None:
    """Documented: `guarded` is not "anything goes" — R5 and literal writes still stop."""
    workspace = make_workspace(tmp_path)
    proposal = AgentSession(workspace, autonomy="guarded").propose_plan(plan_factory(workspace))
    assert proposal["needs_approval"] is True


def test_the_canonical_glossary_describes_these_two_modes() -> None:
    """The doc is the contract; if the wording moves, this test should be looked at too."""
    root = Path(__file__).resolve().parents[1]
    glossary = root / "docs" / "concepts" / "02-canonical-terms.md"
    text = glossary.read_text(encoding="utf-8")
    assert "review" in text and "guarded" in text
    assert "最严" in text
    assert "较松" in text
    assert "逐提案审批档" in text
    assert "风险分级档" in text

    banned = ("`guarded`（有卫兵守卫）", "(方案审查)", "`guarded`（卫兵守卫")
    for path in (root / "docs").rglob("*.md"):
        if "research" in path.parts:
            continue
        body = path.read_text(encoding="utf-8")
        for phrase in banned:
            assert phrase not in body, (
                f"{path.relative_to(root)} reintroduced the misleading gloss: {phrase}"
            )