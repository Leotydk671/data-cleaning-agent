from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from dq_core.contracts import validate_params
from dq_core.errors import DQError
from dq_core.near_duplicate import classify_columns, detect_near_duplicates
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.workspace import Workspace


def frame(rows: list[dict[str, str]], columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=columns, dtype=object)


def scan_of(rows: list[dict[str, str]], columns: list[str]):
    return detect_near_duplicates(frame(rows, columns))


MAGNIFIED = "cat,x,y\n" "a,10,2\n" "b,20,3\n" "a,400,80\n" "b,800,120\n"


def test_detects_a_scaled_copy_and_keeps_the_earlier_row() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "10", "y": "2"},
            {"_rid": "2", "cat": "a", "x": "400", "y": "80"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.factor == 40.0
    assert scan.pairs == [(1, 2)]
    assert scan.unresolved == {}


def test_exact_duplicates_are_not_near_duplicates() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "10", "y": "2"},
            {"_rid": "2", "cat": "a", "x": "10", "y": "2"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.factor is None
    assert scan.pairs == []


def test_one_informative_column_is_not_enough() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "10"},
            {"_rid": "2", "cat": "a", "x": "400"},
        ],
        ["_rid", "cat", "x"],
    )
    assert scan.factor is None
    assert scan.pairs == []


def test_zero_cells_do_not_block_detection() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "0", "y": "5", "z": "3"},
            {"_rid": "2", "cat": "a", "x": "0", "y": "200", "z": "120"},
        ],
        ["_rid", "cat", "x", "y", "z"],
    )
    assert scan.pairs == [(1, 2)]


def test_negative_values_are_scaled_correctly() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "-5", "y": "2"},
            {"_rid": "2", "cat": "a", "x": "-200", "y": "80"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.pairs == [(1, 2)]


def test_scaled_row_before_its_base_is_a_direction_conflict() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "400", "y": "80"},
            {"_rid": "2", "cat": "a", "x": "10", "y": "2"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.pairs == []
    assert scan.unresolved.get("direction_conflict", 0) >= 1


def test_a_chain_of_two_factors_is_rejected() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "10", "y": "2"},
            {"_rid": "2", "cat": "a", "x": "400", "y": "80"},
            {"_rid": "3", "cat": "a", "x": "16000", "y": "3200"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.pairs == []
    assert scan.unresolved.get("shared_row", 0) >= 1


def test_minority_factors_are_reported_not_deleted() -> None:
    scan = scan_of(
        [
            {"_rid": "1", "cat": "a", "x": "10", "y": "2"},
            {"_rid": "2", "cat": "a", "x": "400", "y": "80"},
            {"_rid": "3", "cat": "b", "x": "10", "y": "2"},
            {"_rid": "4", "cat": "b", "x": "400", "y": "80"},
            {"_rid": "5", "cat": "c", "x": "10", "y": "2"},
            {"_rid": "6", "cat": "c", "x": "100", "y": "20"},
        ],
        ["_rid", "cat", "x", "y"],
    )
    assert scan.factor == 40.0
    assert scan.pairs == [(1, 2), (3, 4)]
    assert scan.unresolved.get("minority_factor_pairs", 0) >= 1


def test_zero_padded_identifiers_are_not_scaled() -> None:
    invariant, scaled = classify_columns(
        frame(
            [
                {"_rid": "1", "code": "007", "x": "10", "y": "2"},
                {"_rid": "2", "code": "280", "x": "400", "y": "80"},
            ],
            ["_rid", "code", "x", "y"],
        )
    )
    assert "code" in invariant
    assert "x" in scaled and "y" in scaled


def make_workspace(tmp_path: Path, text: str) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(text, encoding="utf-8")
    return Workspace.create(tmp_path / "ws", source)


def near_duplicate_step(report: dict) -> dict:
    issue = next(item for item in report["issues"] if item["issue"] == "near_duplicate_rows")
    return {
        "step_id": "s1",
        "op": "drop_near_duplicates",
        "params": {"factor": str(int(issue["factor"]))},
        "scope": {"kind": "all"},
        "evidence_ids": [issue["evidence_id"]],
        "preconditions": [],
    }


def plan(session: AgentSession, workspace: Workspace, step: dict) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [step],
        "cannot_express": None,
        "uncertain": None,
    }


def test_drop_near_duplicates_restores_the_original_table(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, MAGNIFIED)
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    issue = next(item for item in report["issues"] if item["issue"] == "near_duplicate_rows")
    assert issue["count"] == 2
    assert issue["factor"] == 40.0
    assert issue["examples"]

    proposal = session.propose_plan(plan(session, workspace, near_duplicate_step(report)))
    assert proposal["risk"] == "R4"
    assert proposal["impact"]["removed_rows"] == 2
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    head = session.commit_plan(proposal["proposal_id"], token)["version"]

    after = workspace.load_version(head).frame
    assert after["_rid"].tolist() == [1, 2]
    assert after[["cat", "x", "y"]].to_dict("records") == [
        {"cat": "a", "x": "10", "y": "2"},
        {"cat": "b", "x": "20", "y": "3"},
    ]


def test_drop_near_duplicates_rejects_a_non_all_scope(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, MAGNIFIED)
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    step = near_duplicate_step(report)
    step["scope"] = {"kind": "predicate", "mode": "all", "conditions": [{"column": "cat", "op": "equals", "value": "a"}]}
    with pytest.raises(DQError) as captured:
        session.propose_plan(plan(session, workspace, step))
    assert captured.value.code == "invalid_scope"


def test_drop_near_duplicates_rejects_a_factor_that_does_not_match_the_evidence(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, MAGNIFIED)
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    step = near_duplicate_step(report)
    step["params"]["factor"] = "10"
    with pytest.raises(DQError) as captured:
        session.propose_plan(plan(session, workspace, step))
    assert captured.value.code == "evidence_mismatch"


def test_evidence_from_an_old_version_is_rejected(tmp_path: Path) -> None:
    workspace = make_workspace(
        tmp_path,
        "cat,x,y,note\n"
        "a,10,2, keep \n"
        "b,20,3,keep\n"
        "a,400,80,keep\n"
        "b,800,120,keep\n",
    )
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    step = near_duplicate_step(report)

    first = session.propose_plan(plan(session, workspace, {
        "step_id": "s0",
        "op": "normalize_text",
        "params": {"column": "note", "operations": ["strip"]},
        "scope": {"kind": "all"},
        "evidence_ids": [],
        "preconditions": [],
    }))
    token = HostApprovalBroker(workspace).approve(session._proposal(first["proposal_id"]))
    session.commit_plan(first["proposal_id"], token)

    with pytest.raises(DQError) as captured:
        session.propose_plan(plan(session, workspace, step))
    assert captured.value.code == "evidence_stale"


def test_factor_parameter_contract() -> None:
    assert validate_params("drop_near_duplicates", {"factor": "40"})["factor"] == "40"
    assert validate_params("drop_near_duplicates", {"factor": "40.5"})["factor"] == "40.5"
    for bad in ("1", "0.5", "-40", "not-a-number", 40):
        with pytest.raises(DQError):
            validate_params("drop_near_duplicates", {"factor": bad})

def test_second_detect_after_commit_finds_no_near_duplicates(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, MAGNIFIED)
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    proposal = session.propose_plan(plan(session, workspace, near_duplicate_step(report)))
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    session.commit_plan(proposal["proposal_id"], token)

    again = AgentSession(workspace, autonomy="review").detect()
    assert not [item for item in again["issues"] if item["issue"] == "near_duplicate_rows"]


def test_exact_dedup_then_near_duplicate_in_one_plan(tmp_path: Path) -> None:
    text = (
        "cat,v,w\n"
        "a,10,1\n"
        "b,20,2\n"
        "c,30,3\n"
        "a,10,1\n"
        "b,800,80\n"
        "c,1200,120\n"
    )
    workspace = make_workspace(tmp_path, text)
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    duplicate = next(item for item in report["issues"] if item["issue"] == "duplicate_rows")
    near = near_duplicate_step(report)
    near["step_id"] = "s2"
    combined = plan(session, workspace, {
        "step_id": "s1",
        "op": "drop_duplicates",
        "params": {"keys": ["cat", "v", "w"], "keep": "first"},
        "scope": {"kind": "all"},
        "evidence_ids": [duplicate["evidence_id"]],
        "preconditions": [],
    })
    combined["steps"] = [combined["steps"][0], near]

    proposal = session.propose_plan(combined)
    assert proposal["impact"]["removed_rows"] == 3
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    head = session.commit_plan(proposal["proposal_id"], token)["version"]
    after = workspace.load_version(head).frame
    assert after[["cat", "v", "w"]].to_dict("records") == [
        {"cat": "a", "v": "10", "w": "1"},
        {"cat": "b", "v": "20", "w": "2"},
        {"cat": "c", "v": "30", "w": "3"},
    ]
