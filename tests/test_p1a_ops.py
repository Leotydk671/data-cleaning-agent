from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from dq_core.approval_view import semantic_commitments
from dq_core.contracts import validate_params
from dq_core.errors import DQError
from dq_core.ops import extract_number, impute
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.workspace import Workspace

CSV_TEXT = """id,amount,hours,city
A1,12.3 单位,40,BOMBAY
A2,7 单位,,Mumbai
A3,9,35,BOMBAY
A4,10,40,Bombay 
A5,11,39,Mumbai
"""


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(CSV_TEXT, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def frame_with(values: dict[str, list]) -> pd.DataFrame:
    return pd.DataFrame(values, dtype=object)


def whole(frame: pd.DataFrame) -> pd.Series:
    return pd.Series([True] * len(frame), index=frame.index)


def test_extract_number_keeps_the_number_and_drops_the_text() -> None:
    frame = frame_with({"amount": ["12.3 单位", "7", None]})
    extract_number(frame, {}, {"columns": ["amount"]}, whole(frame))
    assert frame["amount"].tolist() == ["12.3", "7", None]


def test_extract_number_keeps_unparsable_cells_by_default() -> None:
    frame = frame_with({"amount": ["n/a"]})
    extract_number(frame, {}, {"columns": ["amount"]}, whole(frame))
    assert frame["amount"].tolist() == ["n/a"]


def test_extract_number_can_null_or_reject_unparsable_cells() -> None:
    frame = frame_with({"amount": ["n/a"]})
    extract_number(frame, {}, {"columns": ["amount"], "on_unparsed": "null"}, whole(frame))
    assert frame["amount"].tolist() == [None]

    strict = frame_with({"amount": ["n/a"]})
    with pytest.raises(DQError) as captured:
        extract_number(strict, {}, {"columns": ["amount"], "on_unparsed": "error"}, whole(strict))
    assert captured.value.code == "unparsable_cell"


def test_extract_number_respects_a_custom_pattern() -> None:
    frame = frame_with({"amount": ["usd 12.50", "eur 7"]})
    extract_number(frame, {}, {"columns": ["amount"], "pattern": r"usd\s+(\d+\.\d+)"}, whole(frame))
    assert frame["amount"].tolist() == ["12.5", "eur 7"]


def test_impute_median_only_touches_empty_cells() -> None:
    frame = frame_with({"hours": ["40", None, "35", "", "39"]})
    impute(frame, {}, {"columns": ["hours"], "method": "median"}, whole(frame))
    assert frame["hours"].tolist() == ["40", "39", "35", "39", "39"]


def test_impute_mode_is_the_sorted_first_most_frequent_value() -> None:
    frame = frame_with({"city": ["BOMBAY", "Mumbai", "BOMBAY", None]})
    impute(frame, {}, {"columns": ["city"], "method": "mode"}, whole(frame))
    assert frame["city"].tolist() == ["BOMBAY", "Mumbai", "BOMBAY", "BOMBAY"]


def test_impute_constant_writes_the_declared_value() -> None:
    frame = frame_with({"city": ["A", None]})
    impute(frame, {}, {"columns": ["city"], "method": "constant", "value": "unknown"}, whole(frame))
    assert frame["city"].tolist() == ["A", "unknown"]


def test_impute_median_rejects_a_text_column() -> None:
    frame = frame_with({"city": ["A", None]})
    with pytest.raises(DQError) as captured:
        impute(frame, {}, {"columns": ["city"], "method": "median"}, whole(frame))
    assert captured.value.code == "type_mismatch"


def test_impute_skips_an_all_empty_column_when_asked() -> None:
    frame = frame_with({"city": [None, None]})
    impute(frame, {}, {"columns": ["city"], "method": "mode", "on_all_missing": "keep"}, whole(frame))
    assert frame["city"].isna().all()


def test_impute_refuses_an_all_empty_column_by_default() -> None:
    frame = frame_with({"city": [None, None]})
    with pytest.raises(DQError) as captured:
        impute(frame, {}, {"columns": ["city"], "method": "mode"}, whole(frame))
    assert captured.value.code == "all_missing_column"


def test_contract_rejects_unknown_impute_method_and_fit_scope() -> None:
    with pytest.raises(DQError):
        validate_params("impute", {"columns": ["a"], "method": "mean"})
    with pytest.raises(DQError):
        validate_params("impute", {"columns": ["a"], "method": "median", "fit_scope": "train"})


def test_contract_accepts_defaults() -> None:
    assert validate_params("extract_number", {"columns": ["a"]})["columns"] == ["a"]
    assert validate_params("impute", {"columns": ["a"], "method": "median"})["method"] == "median"


def test_commitments_describe_the_assumptions_of_both_ops() -> None:
    proposal = {
        "plan": {
            "steps": [
                {"step_id": "s1", "op": "extract_number", "params": {"columns": ["amount"], "on_unparsed": "null"}},
                {"step_id": "s2", "op": "impute", "params": {"columns": ["hours"], "method": "median"}},
            ]
        }
    }
    texts = semantic_commitments(proposal)
    assert len(texts) == 2
    assert "amount" in texts[0] and "只保留单元格里的数字" in texts[0]
    assert "hours" in texts[1] and "中位数" in texts[1] and "不是原始值" in texts[1]


def test_detect_reports_parse_failures_case_variants_and_missing(workspace: Workspace) -> None:
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    issues = report["issues"]
    by_column = {(issue["column"], issue["issue"]): issue for issue in issues if "column" in issue}
    assert by_column[("amount", "unparsable_numeric_text")]["count"] == 2
    assert by_column[("city", "case_variant_categories")]["count"] == 1
    assert by_column[("hours", "missing_or_empty")]["null_count"] + by_column[("hours", "missing_or_empty")]["empty_count"] == 1
    assert report["evidence_ids"]["missingness"].startswith("ev_")
    assert report["evidence_ids"]["format"].startswith("ev_")


def test_p1a_plan_extracts_numbers_and_fills_hours(workspace: Workspace) -> None:
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [
            {
                "step_id": "s1",
                "op": "extract_number",
                "params": {"columns": ["amount"]},
                "scope": {"kind": "all"},
                "evidence_ids": [report["evidence_ids"]["format"]],
                "preconditions": [{"kind": "column_exists", "column": "amount"}],
            },
            {
                "step_id": "s2",
                "op": "impute",
                "params": {"columns": ["hours"], "method": "median"},
                "scope": {"kind": "all"},
                "evidence_ids": [report["evidence_ids"]["missingness"]],
                "preconditions": [{"kind": "column_exists", "column": "hours"}],
            },
        ],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    session.commit_plan(proposal["proposal_id"], token)

    sample = session.inspect(columns=["id", "amount", "hours"], limit=10)["sample"]
    amounts = {row["id"]: row["amount"] for row in sample}
    hours = {row["id"]: row["hours"] for row in sample}
    assert amounts["A1"] == "12.3"
    assert amounts["A2"] == "7"
    assert hours["A2"] == "39.5"


def test_plan_without_the_required_evidence_is_rejected(workspace: Workspace) -> None:
    session = AgentSession(workspace, autonomy="review")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "impute",
            "params": {"columns": ["hours"], "method": "median"},
            "scope": {"kind": "all"},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    with pytest.raises(DQError) as captured:
        session.propose_plan(plan)
    assert captured.value.code == "evidence_required"