from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import pytest

from dq_core.errors import DQError
from dq_core.host import HostControl
from dq_core.outliers import detect_outlier_candidates
from dq_core.session import AgentSession
from dq_core.workspace import Workspace


def frame(values: list[float | str], column: str = "value") -> pd.DataFrame:
    return pd.DataFrame({"_rid": range(1, len(values) + 1), column: values})


def test_mad_reports_a_candidate_without_suggesting_a_value() -> None:
    result = detect_outlier_candidates(frame([float(value) for value in range(1, 31)] + [1000.0]))
    column = result["columns"][0]
    assert column["status"] == "candidates"
    assert column["count_high"] == 1
    assert column["examples"] == [{"rid": 31, "value": 1000, "side": "high"}]
    assert column["is_domain_bound"] is False
    for example in column["examples"]:
        assert example["value"] < column["flag_lower"] or example["value"] > column["flag_upper"]
    assert "suggested_value" not in column
    assert "recommended_action" not in column
    assert "threshold" not in column


def test_mad_zero_is_not_applicable_and_does_not_fall_back() -> None:
    values = [0.0] * 25 + [float(value) for value in range(1, 16)] + [99999.0]
    result = detect_outlier_candidates(frame(values))
    column = result["columns"][0]
    assert column["status"] == "not_applicable"
    assert column["reason"] == "mad_zero"
    assert column["candidate_count"] == 0
    assert "flag_lower" not in column


def test_small_sample_is_not_applicable() -> None:
    result = detect_outlier_candidates(frame([float(value) for value in range(18)] + [1000.0]))
    column = result["columns"][0]
    assert column["status"] == "not_applicable"
    assert column["reason"] == "insufficient_sample"


def test_bool_datetime_and_discrete_code_are_not_applicable() -> None:
    data = pd.DataFrame({
        "_rid": range(1, 31),
        "flag": [True, False] * 15,
        "when": pd.date_range("2024-01-01", periods=30, freq="D"),
        "code": [1, 2, 3] * 10,
    })
    result = detect_outlier_candidates(data)
    by_name = {column["column"]: column for column in result["columns"]}
    assert by_name["flag"]["reason"] == "non_numeric"
    assert by_name["when"]["reason"] == "non_numeric"
    assert by_name["code"]["reason"] == "discrete_code"


def test_examples_are_bounded_and_kept_inside_the_column() -> None:
    values = [float(value) for value in range(1, 31)] + [1000.0 + value for value in range(11)]
    result = detect_outlier_candidates(frame(values))
    column = result["columns"][0]
    assert len(column["examples"]) <= 6
    assert all(set(example) == {"rid", "value", "side"} for example in column["examples"])
    assert column["examples_omitted"] is True


def _workspace(tmp_path: Path, values: list[str] | None = None) -> Workspace:
    rows = values or [str(value) for value in range(1, 31)] + ["1000", "2000"]
    source = tmp_path / "source.csv"
    source.write_text("value,note\n" + "\n".join(f"{value},ok" for value in rows) + "\n", encoding="utf-8")
    return Workspace.create(tmp_path / "ws", source)


def _plan(workspace: Workspace, steps: list[dict]) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": steps,
        "cannot_express": None,
        "uncertain": None,
    }


def _step(rids: list[int], column: str = "value", value: str = "30", step_id: str = "s1", evidence: list[str] | None = None) -> dict:
    return {
        "step_id": step_id,
        "op": "set_cell",
        "params": {"column": column, "value": value},
        "scope": {"kind": "rids", "rids": rids},
        "evidence_ids": evidence or [],
        "preconditions": [],
    }


def _decision(session: AgentSession, column: str, kind: str, **values: object) -> str:
    payload = {
        "question_id": "q_001_abcdef",
        "question": "Which value should be used?",
        "answer_text": "1. use the stated value",
        "option_index": 1,
        "option_label": "use the stated value",
        "option_effect": "write the stated value",
        "column": column,
        "kind": kind,
        "source": "user",
        **values,
    }
    return session.record_user_decision(payload)["evidence_id"]


def test_outlier_overwrite_without_a_user_decision_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    with pytest.raises(DQError) as error:
        session.propose_plan(_plan(workspace, [_step([31], value="30")]))
    assert error.value.code == "outlier_write_unconfirmed"


def test_split_steps_do_not_bypass_the_gate(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    with pytest.raises(DQError) as error:
        session.propose_plan(_plan(workspace, [
            _step([31], value="30", step_id="s1"),
            _step([32], value="30", step_id="s2"),
        ]))
    assert error.value.code == "outlier_write_unconfirmed"


def test_approve_modify_decision_allows_the_exact_replacement(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    evidence_id = _decision(session, "value", "approve_modify", replacement="30")
    proposal = session.propose_plan(_plan(workspace, [_step([31], value="30", evidence=[evidence_id])]))
    outlier_flag = next(flag for flag in proposal["flags"] if flag["code"] == "outlier_candidate_overwrite")
    assert outlier_flag["code"] == "outlier_candidate_overwrite"
    assert outlier_flag["count"] == 1
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    assert committed["version"].startswith("v_")
    assert str(workspace.load_version().frame["value"].iloc[30]) == "30"


def test_domain_bound_decision_allows_a_user_bound(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    evidence_id = _decision(session, "value", "domain_bound", lower=29, upper=31)
    proposal = session.propose_plan(_plan(workspace, [_step([31], value="31", evidence=[evidence_id])]))
    outlier_flag = next(flag for flag in proposal["flags"] if flag["code"] == "outlier_candidate_overwrite")
    assert outlier_flag["decision_ids"] == [evidence_id]


def test_statistical_bound_cannot_masquerade_as_a_domain_bound(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    detected = session.detect()
    issue = next(item for item in detected["issues"] if item["issue"] == "outlier_candidates")
    flag_upper = str(issue["flag_upper"])
    evidence_id = _decision(session, "value", "domain_bound", lower=29, upper=31)
    with pytest.raises(DQError) as error:
        session.propose_plan(_plan(workspace, [_step([31], value=flag_upper, evidence=[evidence_id])]))
    assert error.value.code == "stat_bound_as_domain"


def test_decision_for_another_column_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    evidence_id = _decision(session, "note", "approve_modify", replacement="30")
    with pytest.raises(DQError) as error:
        session.propose_plan(_plan(workspace, [_step([31], value="30", evidence=[evidence_id])]))
    assert error.value.code == "decision_mismatch"


def test_wrong_replacement_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    evidence_id = _decision(session, "value", "approve_modify", replacement="29")
    with pytest.raises(DQError) as error:
        session.propose_plan(_plan(workspace, [_step([31], value="30", evidence=[evidence_id])]))
    assert error.value.code == "decision_mismatch"


def test_a_write_to_a_non_candidate_column_is_not_blocked(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    session.detect()
    plan = _plan(workspace, [{
        "step_id": "note",
        "op": "set_cell",
        "params": {"column": "note", "value": "checked"},
        "scope": {"kind": "rids", "rids": [1]},
        "evidence_ids": [],
        "preconditions": [],
    }])
    proposal = session.propose_plan(plan)
    assert proposal["impact"]["changed_cells"] == 1
    assert not any(flag.get("code") == "outlier_candidate_overwrite" for flag in proposal["flags"])
