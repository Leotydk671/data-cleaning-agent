from __future__ import annotations

from pathlib import Path

import pandas as pd

from dq_core.approval_view import build_approval_view
from dq_core.column_contract import amplification, audit_column, evaluate_postcondition, infer_contract
from dq_core.host import HostControl
from dq_core.ops import canonicalize_categories
from dq_core.session import AgentSession
from dq_core.workspace import Workspace


def make_workspace(tmp_path: Path, text: str) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(text, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def age_csv() -> str:
    rows = ["id,age,note"]
    for index in range(20):
        rows.append(f"{index},39.0,alpha")
    for index in range(20, 28):
        rows.append(f"{index},49,beta")
    rows.append("28,nan 单位,alpha")
    rows.append("29,nan 单位,beta")
    rows.append("30,42,alpha")
    return "\n".join(rows) + "\n"


def whole(frame: pd.DataFrame) -> pd.Series:
    return pd.Series(True, index=frame.index)


def test_detect_finds_sentinel_suffix_and_numeric_residual(tmp_path: Path) -> None:
    session = AgentSession(make_workspace(tmp_path, age_csv()), autonomy="review")
    report = session.detect()
    by_issue: dict[str, list[dict]] = {}
    for issue in report["issues"]:
        by_issue.setdefault(issue["issue"], []).append(issue)

    suffix = by_issue["sentinel_with_suffix"][0]
    assert suffix["column"] == "age"
    assert suffix["count"] == 2
    assert suffix["disposition"] == "informational"

    residual = by_issue["numeric_residual"][0]
    assert residual["column"] == "age"
    assert residual["count"] == 2
    assert residual["disposition"] == "unresolved"
    assert residual["residual_kinds"] == {"not_numeric": 2}

    mixed = by_issue["numeric_format_mixed"][0]
    assert mixed["column"] == "age"
    assert mixed["integer_cells"] == 9
    assert mixed["decimal_cells"] == 20

    # Text columns are not restated as numeric problems.
    assert all(issue["column"] != "note" for issue in by_issue["numeric_residual"])


def test_contract_residual_is_reported_only_for_numeric_contracts() -> None:
    frame = pd.DataFrame({"age": ["39.0"] * 20 + ["nan 单位"] * 2})
    contract = infer_contract(frame["age"], "age")
    assert contract["type"] == "numeric"
    audit = audit_column(frame, contract)
    assert audit["residual_count"] == 2
    assert audit["parse_rate"] == 0.909091
    assert audit["violations"][0]["code"] == "numeric_residual"

    categories = pd.DataFrame({"note": ["alpha", "beta", "gamma"]})
    category_contract = infer_contract(categories["note"], "note")
    assert category_contract["type"] == "category"
    assert audit_column(categories, category_contract)["residual_count"] == 0


def test_extract_number_postcondition_rejects_leftover_extractable_cells() -> None:
    before = pd.DataFrame({"amount": ["12 kg", "13 kg"]})
    after = before.copy()
    step = {"step_id": "s1", "op": "extract_number", "params": {"columns": ["amount"]}}
    result = evaluate_postcondition(step, before, after)
    assert result["ok"] is False
    assert result["checks"][0]["code"] == "no_extractable_cell_left"
    assert result["checks"][0]["remaining"] == 2


def test_drop_duplicates_postcondition_and_delta() -> None:
    before = pd.DataFrame({"k": ["A", "A", "B", "C", "C", "C"], "_rid": list(range(6))})
    after = before.drop(index=[1, 4, 5]).reset_index(drop=True)
    step = {"step_id": "s1", "op": "drop_duplicates", "params": {"keys": ["k"], "keep": "first"}}
    result = evaluate_postcondition(step, before, after)
    assert result["ok"] is True


def test_canonicalize_rewrites_only_minority_spellings() -> None:
    frame = pd.DataFrame({"w": ["Private"] * 10 + ["private"] * 2 + ["PRIVATE "] * 1})
    details = canonicalize_categories(frame, {}, {"column": "w"}, whole(frame))
    assert details["mapped_values"] == 2
    assert frame["w"].tolist().count("Private") == 13
    assert set(frame["w"]) == {"Private"}

    before = pd.DataFrame({"w": ["Private"] * 10 + ["private"] * 2 + ["PRIVATE "] * 1})
    amp = amplification(before, frame, "w", 3)
    assert amp["minority_cells"] == 3
    assert amp["ratio"] == 1.0


def test_canonicalize_categories_proposal_can_be_committed(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "w\nPrivate\nPrivate\nPrivate\nprivate\nPRIVATE \n")
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    issue = next(item for item in report["issues"] if item["issue"] == "case_variant_categories")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "canonicalize_categories",
            "params": {"column": "w"},
            "scope": {"kind": "all"},
            "evidence_ids": [issue["evidence_id"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert "details" not in proposal["step_summary"][0]
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    assert committed["version"].startswith("v_")
    assert workspace.load_version().frame["w"].tolist() == ["Private"] * 5


def test_standardize_missing_with_residual_flag_can_be_committed(tmp_path: Path) -> None:
    rows = ["id,age,note"]
    for index in range(20):
        rows.append(f"{index},39.0,alpha")
    rows.append("20,49.0 单位,beta")
    rows.append("21,?,alpha")
    rows.append("22,?,beta")
    workspace = make_workspace(tmp_path, "\n".join(rows) + "\n")
    session = AgentSession(workspace, autonomy="review")
    report = session.detect()
    issue = next(
        item for item in report["issues"]
        if item["issue"] == "missing_sentinel_candidate" and item["column"] == "age"
    )
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "standardize_missing",
            "params": {"column": "age", "sentinels": ["?"], "replacement": None},
            "scope": {"kind": "all"},
            "evidence_ids": [issue["evidence_id"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["audit"]["residual_total"] > 0
    assert any(flag["code"] == "column_contract_residual" for flag in proposal["flags"])
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    assert committed["version"].startswith("v_")
    assert committed["version"] != proposal["base_version"]


def test_estimate_effect_is_computed_by_the_engine(tmp_path: Path) -> None:
    session = AgentSession(
        make_workspace(tmp_path, "k,v\nA,1\nA,2\nB,3\nC,4\nC,5\nC,6\n"),
        autonomy="review",
    )
    estimate = session.estimate_effect({"op": "drop_duplicates", "keys": ["k"], "keep": "first"})
    assert estimate["rows_before"] == 6
    assert estimate["duplicate_groups"] == 2
    assert estimate["duplicate_rows"] == 5
    assert estimate["rows_to_remove"] == 3
    assert estimate["rows_after"] == 3
    assert estimate["computed_by"] == "engine"


def test_verify_new_assertions_bind_to_versions(tmp_path: Path) -> None:
    session = AgentSession(make_workspace(tmp_path, age_csv()), autonomy="review")
    report = session.verify([
        {"kind": "numeric_parse_rate", "columns": ["age"], "min_rate": 0.99},
        {"kind": "protected_unchanged", "columns": ["note"]},
        {"kind": "no_case_variants", "columns": ["note"]},
    ])
    assert report["ok"] is False
    numeric, protected, variants = report["results"]
    assert numeric["parse_rates"]["age"] < 0.99
    assert protected["ok"] is True
    assert variants["ok"] is True
    assert all(item["assertion_id"].startswith("va_") for item in report["results"])
    assert "that a value is correct" in report["verification_scope"]["not_assertable"]


def test_approval_view_shows_residuals_and_failed_postconditions() -> None:
    proposal = {
        "proposal_id": "prop_" + "a" * 24,
        "preview_hash": "b" * 64,
        "base_version": "v_" + "c" * 12,
        "risk": "R2",
        "needs_approval": True,
        "impact": {"changed_cells": 2, "rows_before": 10, "rows_after": 10},
        "diff_summary": {"rows_before": 10, "rows_after": 10, "cells_before": 30, "changed_cells": 2},
        "flags": [{"code": "column_contract_residual", "step_id": "s1"}],
        "step_summary": [{
            "step_id": "s1",
            "op": "extract_number",
            "params": {"columns": ["age"]},
            "diff": {"changed_cells": 2},
            "postcondition": {"step_id": "s1", "op": "extract_number", "ok": False,
                              "checks": [{"code": "no_extractable_cell_left", "ok": False,
                                          "column": "age", "remaining": 2}]},
        }],
        "audit": {
            "residual_total": 2,
            "columns": {
                "age": {
                    "column": "age", "type": "numeric", "residual_count": 2,
                    "residual_kinds": {"not_numeric": 2}, "parse_rate": 0.9,
                    "residual_samples": ["nan 单位"],
                }
            },
        },
    }
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="d" * 64,
    )
    assert view["residual_total"] == 2
    assert view["residuals"][0]["column"] == "age"
    assert view["residuals"][0]["samples"] == ["nan 单位"]
    assert view["postconditions"][0]["ok"] is False
    assert view["postconditions"][0]["failed"][0]["code"] == "no_extractable_cell_left"
