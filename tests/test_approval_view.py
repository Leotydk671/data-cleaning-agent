from __future__ import annotations

import json
from pathlib import Path

import pytest

from dq_core.approval_view import build_approval_view
from dq_core.contracts import MODEL_TOOLS
from dq_core.errors import DQError
from dq_core.host import HostControl
from dq_core.model_view import build_model_view
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.workspace import Workspace
from dq_core.util import sha256_file, sha256_json


def make_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text("id,note\nA,x\nB,y\n", encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def set_cell_plan(workspace: Workspace, value: str = "changed") -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "set_cell",
            "params": {"column": "note", "value": value},
            "scope": {"kind": "rids", "rids": [1]},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def typed_event(step_id: str, row_id: int, column: str = "note", before="x", after="y") -> dict:
    return {
        "step_id": step_id,
        "row_id": row_id,
        "column": column,
        "before": {"type": "string", "text": before, "trunc": False},
        "after": {"type": "string", "text": after, "trunc": False},
    }


def proposal_with_steps(steps: list[dict], *, risk: str = "R3", flags: list[dict] | None = None) -> dict:
    changed = sum(step["diff"]["changed_cells"] for step in steps)
    return {
        "proposal_id": "prop_" + "a" * 24,
        "preview_hash": "b" * 64,
        "base_version": "v_" + "c" * 24,
        "risk": risk,
        "needs_approval": True,
        "flags": flags or [],
        "step_summary": steps,
        "diff_summary": {
            "rows_before": 2,
            "rows_after": 2,
            "columns_before": 2,
            "columns_after": 2,
            "cells_before": 4,
            "changed_cells": changed,
            "rows_removed": 0,
            "rows_added": 0,
            "columns_removed": [],
            "columns_added": [],
            "change_inventory": [{"column": "note", "before": "x", "after": "y", "count": changed}],
        },
        "impact": {
            "rows_before": 2,
            "rows_after": 2,
            "cells_before": 4,
            "changed_cells": changed,
            "removed_rows": 0,
            "removed_columns": 0,
        },
    }


def step(
    step_id: str,
    changed_cells: int,
    events: list[dict],
    column: str = "note",
    *,
    op: str = "normalize_text",
    evidence_ids: list[str] | None = None,
) -> dict:
    return {
        "step_id": step_id,
        "op": op,
        "params": {"column": column, "operations": ["trim", "lower"]},
        "evidence_ids": evidence_ids or [],
        "scope_hit_count": changed_cells,
        "scope_rid_digest": "d" * 64,
        "diff": {
            "changed_cells": changed_cells,
            "sample_typed": [
                {
                    "kind": "cell_changed",
                    "rid": event["row_id"],
                    "column": event["column"],
                    "before_typed": event["before"],
                    "after_typed": event["after"],
                }
                for event in events
            ],
        },
    }


def test_steps_explain_evidence_status_without_recomputing_the_gate() -> None:
    evidence_id = "ev_" + "a" * 24
    steps = [
        step("s1", 1, [typed_event("s1", 1)], op="normalize_text"),
        step("s2", 1, [typed_event("s2", 2)], op="set_cell"),
        step("s3", 1, [typed_event("s3", 3)], op="standardize_missing", evidence_ids=[evidence_id]),
        step("s4", 1, [typed_event("s4", 4)], op="standardize_missing"),
    ]
    view = build_approval_view(
        proposal_with_steps(steps),
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    statuses = [row["evidence_status"] for row in view["steps"]]
    assert statuses == ["not_required", "no_independent_evidence", "required_present", "required_missing"]
    assert view["steps"][2]["evidence_kinds"] == ["missing_sentinel_analysis"]
    assert view["steps"][2]["evidence_ids"] == [evidence_id]


def test_view_copies_risk_and_flags_without_recomputing() -> None:
    steps = [step("s1", 2, [typed_event("s1", 1), typed_event("s1", 2)])]
    proposal = proposal_with_steps(
        steps,
        risk="R3",
        flags=[{"code": "text_normalization_merges_values", "step_id": "s1", "message": "raw"}],
    )
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert view["risk"]["level"] == "R3"
    assert view["risk"]["reasons"][0]["step_id"] == "s1"
    assert "raw" not in view["risk"]["reasons"][0]["message"]
    assert view["warnings"][0]["code"] == "text_normalization_merges_values"
    assert "requires_ack" not in json.dumps(view, ensure_ascii=False)
    assert "confirmation" not in view
    assert "view_hash" not in view
    assert view["steps"][0]["changed_cells"] == 2
    assert view["steps"][0]["summary"] == "去首尾空格 + 转小写"


def test_changes_are_sampled_round_robin_and_mark_omitted() -> None:
    steps = [
        step(f"s{index}", 4, [typed_event(f"s{index}", row) for row in range(1, 5)])
        for index in range(1, 4)
    ]
    proposal = proposal_with_steps(steps)
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    shown = view["changes"]["shown"]
    assert len(shown) == 7
    assert {change["step_id"] for change in shown} == {"s1", "s2", "s3"}
    assert view["changes"]["omitted"] == 5


def test_more_than_seven_changed_steps_only_show_first_seven() -> None:
    steps = [step(f"s{index}", 1, [typed_event(f"s{index}", 1)]) for index in range(1, 11)]
    proposal = proposal_with_steps(steps)
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert len(view["changes"]["shown"]) == 7
    assert [change["step_id"] for change in view["changes"]["shown"]] == [f"s{index}" for index in range(1, 8)]
    assert view["changes"]["omitted"] == 3


def test_typed_values_distinguish_null_empty_and_truncation() -> None:
    events = [
        {
            "row_id": 1,
            "column": "note",
            "before": {"type": "null", "text": None, "trunc": False},
            "after": {"type": "string", "text": "", "trunc": False},
        },
        {
            "row_id": 2,
            "column": "note",
            "before": {"type": "string", "text": "x" * 201, "trunc": True},
            "after": {"type": "string", "text": "y" * 250, "trunc": True},
        },
    ]
    proposal = proposal_with_steps([step("s1", 2, events)])
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    first = view["changes"]["shown"][0]
    assert first["before"] == {"type": "null", "text": None, "trunc": False}
    assert first["after"]["type"] == "string"
    assert first["after"]["text"] == ""
    second = view["changes"]["shown"][1]
    assert second["before"]["trunc"] is True
    assert len(second["after"]["text"]) == 200


def test_propose_plan_returns_view_and_does_not_store_it(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    result = session.propose_plan(set_cell_plan(workspace))
    view = result["approval_view"]
    assert view["schema_version"] == 1
    assert view["proposal_id"] == result["proposal_id"]
    assert view["preview_hash"] == result["preview_hash"]
    assert view["target"]["dataset_id"] == workspace.dataset_id()
    assert view["risk"]["level"] == result["risk"]
    summary = HostApprovalBroker(workspace).summary(session._proposal(result["proposal_id"]))
    assert view["proposal_summary_sha256"] == sha256_json(summary)
    stored = json.loads((session.run_dir / "proposals" / f"{result['proposal_id']}.json").read_text(encoding="utf-8"))
    assert "approval_view" not in stored


def test_export_preview_diff_checks_full_hash_and_is_model_invisible(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export_test")
    result = session.propose_plan(set_cell_plan(workspace))
    control = HostControl(workspace)
    exported = control.export_preview_diff(session, result["proposal_id"], result["preview_hash"])
    assert exported["ok"] is True
    path = Path(exported["path"])
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert result["proposal_id"] in text
    assert result["preview_hash"] in text
    assert text.startswith("# dq preview diff v1\n")
    assert exported["file_sha256"] == sha256_file(path)
    assert "export_preview_diff" not in MODEL_TOOLS

    with pytest.raises(DQError) as captured:
        control.export_preview_diff(session, result["proposal_id"], "0" * 64)
    assert captured.value.code == "preview_changed"


def test_expected_proposal_summary_hash_is_checked_before_commit(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    result = session.propose_plan(set_cell_plan(workspace))
    before = workspace.current_head()
    control = HostControl(workspace)
    with pytest.raises(DQError) as captured:
        control.approve_and_commit(
            session,
            result["proposal_id"],
            expected_preview_hash=result["preview_hash"],
            expected_proposal_summary_sha256="0" * 64,
        )
    assert captured.value.code == "approval_view_stale"
    assert workspace.current_head() == before

def test_view_surfaces_plan_assumptions_and_unexpressible_limits() -> None:
    steps = [step("s1", 1, [typed_event("s1", 1)])]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = {
        "uncertain": ["country 选 US：US/USA 2:2", "源数据无时区，假设 UTC"],
        "cannot_express": {"reason": "不能指定显示格式", "detail": "算子只能改变类型"},
    }
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert view["assumptions"] == ["country 选 US：US/USA 2:2", "源数据无时区，假设 UTC"]
    assert view["assumptions_omitted"] == 0
    assert view["unexpressible"] == {
        "reason": "不能指定显示格式",
        "detail": "算子只能改变类型",
    }


def _plan(steps: list[dict], uncertain=None) -> dict:
    return {"steps": steps, "uncertain": uncertain, "cannot_express": None}


def _plan_step(step_id: str, op: str, params: dict) -> dict:
    return {
        "step_id": step_id,
        "op": op,
        "params": params,
        "scope": {"kind": "all"},
        "evidence_ids": [],
        "preconditions": [],
    }


def test_host_derives_commitments_even_when_the_model_says_nothing() -> None:
    steps = [step("s1", 1, [typed_event("s1", 1)], column="email")]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = _plan([
        _plan_step("s1", "normalize_text", {"column": "email", "operations": ["strip", "casefold"]}),
    ])
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert view["assumptions"] == []
    assert view["semantic_commitments"] == ["email：casefold 把大小写不同的取值视为同一个值"]


def test_strip_alone_is_not_a_semantic_commitment() -> None:
    steps = [step("s1", 1, [typed_event("s1", 1)], column="email")]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = _plan([
        _plan_step("s1", "normalize_text", {"column": "email", "operations": ["strip"]}),
    ])
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert view["semantic_commitments"] == []


def test_category_mapping_commitment_lists_pairs_and_unmapped_policy() -> None:
    steps = [step("s1", 2, [typed_event("s1", 1)], column="country")]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = _plan([
        _plan_step("s1", "map_categories", {
            "column": "country",
            "mapping": {"USA": "US", "United States": "US"},
            "unmapped": "keep",
        }),
    ])
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert view["semantic_commitments"] == [
        "country：把 USA→US、United States→US 映射为同一取值；未列出的取值保持不变"
    ]


def test_commitments_are_capped_and_counted() -> None:
    steps = [step("s1", 6, [typed_event("s1", 1)], column="note")]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = _plan([
        _plan_step(f"s{index}", "normalize_text", {"column": f"col{index}", "operations": ["casefold"]})
        for index in range(7)
    ])
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert len(view["semantic_commitments"]) == 5
    assert view["semantic_commitments_omitted"] == 2


def test_view_limits_and_counts_omitted_assumptions() -> None:
    steps = [step("s1", 1, [typed_event("s1", 1)])]
    proposal = proposal_with_steps(steps)
    proposal["plan"] = {"uncertain": [f"assumption {index}" for index in range(7)], "cannot_express": None}
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    assert len(view["assumptions"]) == 5
    assert view["assumptions_omitted"] == 2
    assert view["unexpressible"] is None


def test_model_view_is_terse_and_whitelisted() -> None:
    steps = [step("s1", 2, [typed_event("s1", 1), typed_event("s1", 2)])]
    proposal = proposal_with_steps(
        steps,
        flags=[{"code": "text_normalization_merges_values", "step_id": "s1", "message": "raw"}],
    )
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    model = build_model_view(proposal, view)
    assert set(model) == {
        "schema_version", "proposal_id", "needs_approval", "risk", "summary",
        "card_sha12", "target", "impact", "flag_codes", "flag_count",
        "flags_omitted", "steps_total", "residuals",
    }
    assert model["proposal_id"] == proposal["proposal_id"]
    assert model["card_sha12"] == "e" * 12
    assert model["risk"]["reason_codes"] == ["text_normalization_merges_values"]
    assert model["flag_codes"] == ["text_normalization_merges_values"]
    assert model["flag_count"] == 1
    assert model["steps_total"] == 1
    assert model["impact"]["changed_cells"] == 2
    assert "approval_summary" not in json.dumps(model, ensure_ascii=False)
    assert "approval_view" not in json.dumps(model, ensure_ascii=False)
    assert len(json.dumps(model, ensure_ascii=False)) < 1200


def test_model_view_accumulates_view_and_model_truncation() -> None:
    flags = [{"code": f"flag_{index:02d}", "step_id": "s1", "message": "x"} for index in range(25)]
    proposal = proposal_with_steps([step("s1", 1, [typed_event("s1", 1)])], flags=flags)
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    model = build_model_view(proposal, view)
    assert len(model["flag_codes"]) == 12
    assert model["flags_omitted"] == 13
    assert len(model["risk"]["reason_codes"]) == 12
    assert model["risk"]["reasons_omitted"] == 13


def test_model_view_does_not_disguise_unknown_values() -> None:
    proposal = proposal_with_steps([step("s1", 1, [typed_event("s1", 1)])], risk="??")
    view = build_approval_view(
        proposal,
        run_id="run_test",
        dataset_id="ds_test",
        proposal_summary_sha256="e" * 64,
    )
    view["impact"].pop("changed_cells")
    model = build_model_view(proposal, view)
    assert model["risk"]["level"] == "UNKNOWN"
    assert model["impact"]["changed_cells"] is None
    assert "修改计数不可用" in model["summary"]
    assert "R0" not in model["summary"]
