from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from dq_core.contracts import MODEL_TOOLS, assert_model_tool_inventory
from dq_core.errors import DQError
from dq_core.session import AgentSession, HostApprovalBroker, Policy
from dq_core.table import DataState, diff_frames
from dq_core.util import safe_join, safe_text, sha256_file
from dq_core.worker import handle_request
from dq_core.workspace import EMPTY_DIFF_SCHEMA, Workspace
import pyarrow as pa


CSV_TEXT = """order_id,zip,amount,order_date,note
A1,021000,1999.99,01/05/2023,
A1,021000,1999.99,01/05/2023,
B2,100000,20.10,2023-03-04,NA
C3,300000,100,31/02/2024,hello
"""


@pytest.fixture
def source_csv(tmp_path: Path) -> Path:
    path = tmp_path / "source.csv"
    path.write_text(CSV_TEXT, encoding="utf-8")
    return path


@pytest.fixture
def workspace(tmp_path: Path, source_csv: Path) -> Workspace:
    return Workspace.create(tmp_path / "workspace", source_csv)


def new_session(workspace: Workspace, autonomy: str = "review", policy: Policy | None = None) -> AgentSession:
    return AgentSession(workspace, autonomy=autonomy, policy=policy)


def approve_session(workspace: Workspace, session: AgentSession, proposal_id: str) -> str:
    broker = HostApprovalBroker(workspace)
    return broker.approve(session._proposal(proposal_id))


def drop_duplicate_plan(workspace: Workspace, session: AgentSession, keys: list[str] | None = None) -> dict:
    keys = keys or ["order_id"]
    profile = session.profile(keys=keys)
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "drop_duplicates",
            "params": {"keys": keys, "keep": "first"},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["duplicates"]],
            "preconditions": [{"kind": "column_exists", "column": keys[0]}],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def commit_with_approval(workspace: Workspace, session: AgentSession, proposal_id: str) -> dict:
    token = approve_session(workspace, session, proposal_id)
    return session.commit_plan(proposal_id, token)


def assert_code(code: str, callback) -> None:
    with pytest.raises(DQError) as captured:
        callback()
    assert captured.value.code == code


def test_t1_raw_input_is_unchanged(workspace: Workspace, source_csv: Path) -> None:
    original_hash = sha256_file(source_csv)
    assert workspace.source_sha256() == original_hash
    with workspace.input_path().open("a", encoding="utf-8") as handle:
        handle.write("tamper\n")
    assert sha256_file(source_csv) == original_hash
    assert_code("raw_modified", workspace.source_sha256)


def test_t2_partial_version_never_becomes_head(workspace: Workspace) -> None:
    session = new_session(workspace)
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "set_cell", "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    token = approve_session(workspace, session, proposal["proposal_id"])
    head_before = workspace.current_head()
    versions_before = len(workspace.list_versions())

    import dq_core.workspace as workspace_module

    original = workspace_module.atomic_write_json

    def fail_completion(path: Path, value: object) -> None:
        if path.name == "complete.json":
            raise OSError("simulated worker kill before complete marker")
        return original(path, value)

    with patch.object(workspace_module, "atomic_write_json", side_effect=fail_completion):
        with pytest.raises(OSError):
            session.commit_plan(proposal["proposal_id"], token)

    assert workspace.current_head() == head_before
    assert len(workspace.list_versions()) == versions_before


def test_t3_commit_is_idempotent(workspace: Workspace) -> None:
    session = new_session(workspace)
    proposal = session.propose_plan(drop_duplicate_plan(workspace, session))
    first = commit_with_approval(workspace, session, proposal["proposal_id"])
    versions_after_first = len(workspace.list_versions())
    head_after_first = workspace.current_head()
    second = session.commit_plan(proposal["proposal_id"])
    assert first["version"] == second["version"]
    assert second["already_committed"] is True
    assert len(workspace.list_versions()) == versions_after_first
    assert workspace.current_head() == head_after_first


def test_t4_revert_only_moves_head(workspace: Workspace) -> None:
    session = new_session(workspace)
    base = workspace.current_head()
    plan = {
        "plan_version": 1,
        "base_version": base,
        "steps": [{
            "step_id": "s1", "op": "set_cell", "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    committed = commit_with_approval(workspace, session, proposal["proposal_id"])
    versions_after_commit = len(workspace.list_versions())
    workspace.revert(base, "test revert", "user")
    assert workspace.current_head() == base
    assert len(workspace.list_versions()) == versions_after_commit
    assert any(event["event"] == "HEAD_MOVED" for event in workspace.events())


def test_t5_rid_scope_survives_row_deletion(workspace: Workspace) -> None:
    session = new_session(workspace)
    duplicate_plan = drop_duplicate_plan(workspace, session)
    duplicate_plan["steps"].append({
        "step_id": "s2",
        "op": "set_cell",
        "params": {"column": "note", "value": "changed-b2"},
        "scope": {"kind": "rids", "rids": [3]},
        "evidence_ids": [],
        "preconditions": [{"kind": "column_exists", "column": "note"}],
    })
    proposal = session.propose_plan(duplicate_plan)
    committed = commit_with_approval(workspace, session, proposal["proposal_id"])
    frame = workspace.load_version(committed["version"]).frame
    assert 2 not in set(frame["_rid"].tolist())
    b2 = frame.loc[frame["_rid"] == 3].iloc[0]
    c3 = frame.loc[frame["_rid"] == 4].iloc[0]
    assert b2["note"] == "changed-b2"
    assert c3["note"] == "hello"


def test_t6_physical_row_positions_are_rejected(workspace: Workspace) -> None:
    session = new_session(workspace)
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "set_cell", "params": {"column": "note", "value": "x"},
            "scope": {"kind": "all", "row_start": 1}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    assert_code("scope_not_stable", lambda: session.propose_plan(plan))


def test_t7_evidence_cannot_be_fabricated_or_reused(workspace: Workspace) -> None:
    session = new_session(workspace)
    fake = "ev_" + "0" * 24
    fake_plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "drop_duplicates", "params": {"keys": ["order_id"], "keep": "first"},
            "scope": {"kind": "all"}, "evidence_ids": [fake], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    assert_code("evidence_not_found", lambda: session.propose_plan(fake_plan))

    wrong_keys = drop_duplicate_plan(workspace, session, keys=["order_id"])
    wrong_keys["steps"][0]["params"]["keys"] = ["city"]
    assert_code("evidence_mismatch", lambda: session.propose_plan(wrong_keys))

    first_plan = drop_duplicate_plan(workspace, session)
    old_evidence = first_plan["steps"][0]["evidence_ids"][0]
    first = session.propose_plan(first_plan)
    commit_with_approval(workspace, session, first["proposal_id"])
    stale_plan = drop_duplicate_plan(workspace, session)
    stale_plan["base_version"] = workspace.current_head()
    stale_plan["steps"][0]["evidence_ids"] = [old_evidence]
    assert_code("evidence_stale", lambda: session.propose_plan(stale_plan))


def test_t8_type_precision_null_and_empty_survive(workspace: Workspace) -> None:
    frame = pd.DataFrame({
        "_rid": pd.Series([1, 2, 3], dtype="int64"),
        "zip": pd.Series(["021000", "", None], dtype=object),
        "amount": pd.Series([Decimal("1999.99"), None, Decimal("20.10")], dtype=object),
        "ts": pd.Series([
            pd.Timestamp("2024-03-01 00:00:00", tz="Asia/Shanghai"),
            None,
            pd.Timestamp("2023-03-04 12:00:00", tz="UTC"),
        ], dtype=object),
    })
    state = DataState(frame=frame, schema={"zip": "string", "amount": "decimal[2]", "ts": "datetime"})
    empty_diff = pa.Table.from_pylist([], schema=EMPTY_DIFF_SCHEMA)
    manifest = workspace.write_commit(state, workspace.current_head(), "roundtrip", empty_diff, workspace.source_sha256())
    loaded = workspace.load_version(manifest["version_id"]).frame
    assert loaded.loc[0, "zip"] == "021000"
    assert loaded.loc[1, "zip"] == ""
    assert pd.isna(loaded.loc[2, "zip"])
    assert loaded.loc[0, "amount"] == Decimal("1999.99")
    assert loaded.loc[0, "ts"].tzinfo is not None

    session = new_session(workspace)
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "cast_type", "params": {"column": "zip", "to": "int64"},
            "scope": {"kind": "all"}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    assert_code("identifier_like_value", lambda: session.propose_plan(plan))


def test_t9_paths_and_tool_inventory_are_closed(workspace: Workspace, tmp_path: Path) -> None:
    assert_code("path_escape", lambda: safe_join(workspace.root, "../oracle/canary"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "canary").write_text("TOKEN", encoding="utf-8")
    link = workspace.root / "escape"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        link = None
    if link is not None:
        with pytest.raises(DQError) as captured:
            safe_join(workspace.root, "escape/canary")
        assert captured.value.code in {"path_escape", "unsafe_path"}
    assert_model_tool_inventory(MODEL_TOOLS + ("ask_user",))
    assert_code("tool_inventory_violation", lambda: assert_model_tool_inventory(MODEL_TOOLS + ("bash",)))
    session = new_session(workspace)
    request = {"protocol_version": "dq.worker.v1", "request_id": "r1", "tool": "inspect", "args": {"path": "../oracle"}}
    assert_code("unknown_field", lambda: handle_request(request, session))


def test_t10_protocol_and_inline_plan_are_rejected(workspace: Workspace) -> None:
    session = new_session(workspace)
    old_request = {"protocol_version": "dq.worker.v0", "request_id": "r1", "tool": "inspect", "args": {}}
    assert_code("protocol_mismatch", lambda: handle_request(old_request, session))
    inline_request = {
        "protocol_version": "dq.worker.v1",
        "request_id": "r2",
        "tool": "commit_plan",
        "args": {"proposal_id": "prop_" + "0" * 24, "plan": "inline"},
    }
    assert_code("unknown_field", lambda: handle_request(inline_request, session))


def test_t11_changed_input_blocks_commit(workspace: Workspace) -> None:
    session = new_session(workspace)
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "set_cell", "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    token = approve_session(workspace, session, proposal["proposal_id"])
    with workspace.input_path().open("a", encoding="utf-8") as handle:
        handle.write("tamper\n")
    assert_code("raw_modified", lambda: session.commit_plan(proposal["proposal_id"], token))


def test_t12_publish_is_not_a_model_tool(workspace: Workspace) -> None:
    assert "publish" not in MODEL_TOOLS
    assert not hasattr(AgentSession, "publish")
    session = new_session(workspace)
    request = {"protocol_version": "dq.worker.v1", "request_id": "r1", "tool": "publish", "args": {}}
    assert_code("unknown_tool", lambda: handle_request(request, session))


def test_review_requires_kernel_generated_approval(workspace: Workspace) -> None:
    session = new_session(workspace)
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "set_cell", "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert_code("approval_required", lambda: session.commit_plan(proposal["proposal_id"]))
    assert "approval_summary" in proposal
    assert proposal["approval_summary"]["notice"].startswith("This summary is generated by dq_core")


def test_cumulative_small_changes_trigger_approval(tmp_path: Path) -> None:
    source = tmp_path / "cumulative.csv"
    source.write_text("k,note\nA, one \nB, two \n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "cumulative-workspace", source)
    policy = Policy(autonomy="guarded", max_cumulative_changed_cells=1)
    session = AgentSession(workspace, autonomy="guarded", policy=policy)
    first_plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "normalize_text", "params": {"column": "note", "operations": ["strip"]},
            "scope": {"kind": "rids", "rids": [1]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    first = session.propose_plan(first_plan)
    assert first["needs_approval"] is False
    session.commit_plan(first["proposal_id"])

    second_plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1", "op": "normalize_text", "params": {"column": "note", "operations": ["strip"]},
            "scope": {"kind": "rids", "rids": [2]}, "evidence_ids": [], "preconditions": [],
        }],
        "cannot_express": None, "uncertain": None,
    }
    second = session.propose_plan(second_plan)
    assert second["impact"]["cumulative_changed_cells"] == 2
    assert second["needs_approval"] is True


def test_control_characters_are_escaped_for_humans() -> None:
    rendered = safe_text("ok\x1b[31mred\u202eevil")
    assert "\x1b" not in rendered
    assert "\u202e" not in rendered
    assert "\\u001b" in rendered
    assert "\\u202e" in rendered


def test_error_details_are_escaped_for_humans() -> None:
    error = DQError("bad_value", "data contains unsafe text", {"value": "ok\x1b[31mred\u202eevil"})
    rendered = json.dumps(error.to_dict(), ensure_ascii=False)
    assert "\x1b" not in rendered
    assert "\u202e" not in rendered
    assert "\\u001b" in rendered
    assert "\\u202e" in rendered
