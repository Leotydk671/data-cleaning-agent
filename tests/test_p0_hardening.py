from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from dq_core.contracts import MODEL_TOOLS
from dq_core.errors import DQError
from dq_core.host import HostControl
from dq_core.session import AgentSession, HostApprovalBroker, Policy
from dq_core.table import read_parquet, write_parquet
from dq_core.util import sha256_file
from dq_core.worker import handle_request
from dq_core.workspace import Workspace


def make_workspace(tmp_path: Path, text: str) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(text, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def set_cell_plan(workspace: Workspace, rid: int = 1, value: str = "changed") -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "set_cell",
            "params": {"column": "note", "value": value},
            "scope": {"kind": "rids", "rids": [rid]},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def date_plan(workspace: Workspace, evidence_id: str, rids: list[int] | None = None) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "parse_datetime",
            "params": {"column": "d", "format": "%d/%m/%Y", "timezone": "Asia/Shanghai"},
            "scope": {"kind": "rids", "rids": rids} if rids else {"kind": "all"},
            "evidence_ids": [evidence_id],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def approve(workspace: Workspace, session: AgentSession, proposal_id: str) -> str:
    return HostApprovalBroker(workspace).approve(session._proposal(proposal_id))


def assert_code(code: str, callback) -> None:
    with pytest.raises(DQError) as captured:
        callback()
    assert captured.value.code == code


def test_profile_evidence_rebinds_to_current_head(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,NA\nB,NA\n")
    session = AgentSession(workspace, autonomy="review")
    first = session.propose_plan(set_cell_plan(workspace, rid=1, value="fixed"))
    session.commit_plan(first["proposal_id"], approve(workspace, session, first["proposal_id"]))

    profile = session.profile(column="note", sentinels=["NA"])
    assert profile["version"] == workspace.current_head()
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "standardize_missing",
            "params": {"column": "note", "sentinels": ["NA"], "replacement": None},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["missing_sentinels"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    session.commit_plan(proposal["proposal_id"], approve(workspace, session, proposal["proposal_id"]))


def test_revert_is_host_only_and_ancestor_only(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    base = workspace.current_head()
    first = session.propose_plan(set_cell_plan(workspace, rid=1, value="A"))
    first_version = session.commit_plan(first["proposal_id"], approve(workspace, session, first["proposal_id"]))["version"]

    assert "revert" not in MODEL_TOOLS
    assert not hasattr(session, "revert")
    request = {
        "protocol_version": "dq.worker.v1",
        "request_id": "r1",
        "tool": "revert",
        "args": {"target_version": base, "reason": "model request"},
    }
    assert_code("unknown_tool", lambda: handle_request(request, session))

    HostControl(workspace).revert(base, "test")
    assert workspace.current_head() == base
    second = session.propose_plan(set_cell_plan(workspace, rid=1, value="B"))
    session.commit_plan(second["proposal_id"], approve(workspace, session, second["proposal_id"]))

    assert_code("revert_not_ancestor", lambda: HostControl(workspace).revert(first_version, "sibling"))
    assert_code("host_required", lambda: HostControl(workspace).revert(base, "agent", actor="agent"))


def test_proposal_and_evidence_identifiers_cannot_escape(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace)
    assert_code("invalid_proposal_id", lambda: session.commit_plan("../../outside"))
    request = {
        "protocol_version": "dq.worker.v1",
        "request_id": "r1",
        "tool": "commit_plan",
        "args": {"proposal_id": "../outside"},
    }
    assert_code("unknown_tool", lambda: handle_request(request, session))

    evidence_id = session.profile(keys=["k"])["evidence_ids"]["duplicates"]
    assert_code("invalid_evidence", lambda: session._evidence(["../../outside"]))


def test_tampered_evidence_and_proposal_are_rejected(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nA,x\nB,y\n")
    session = AgentSession(workspace)
    evidence_id = session.profile(keys=["k"])["evidence_ids"]["duplicates"]
    evidence_path = session.run_dir / "evidence" / f"{evidence_id}.json"
    record = json.loads(evidence_path.read_text(encoding="utf-8"))
    record["payload"]["duplicate_rows"] = 0
    evidence_path.write_text(json.dumps(record), encoding="utf-8")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "drop_duplicates",
            "params": {"keys": ["k"], "keep": "first"},
            "scope": {"kind": "all"},
            "evidence_ids": [evidence_id],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    assert_code("evidence_corrupt", lambda: session.propose_plan(plan))

    proposal = session.propose_plan(set_cell_plan(workspace))
    proposal_path = session.run_dir / "proposals" / f"{proposal['proposal_id']}.json"
    proposal_record = json.loads(proposal_path.read_text(encoding="utf-8"))
    proposal_record["needs_approval"] = False
    proposal_path.write_text(json.dumps(proposal_record), encoding="utf-8")
    assert_code("proposal_corrupt", lambda: session.commit_plan(proposal["proposal_id"]))


def test_crash_between_version_write_and_commit_event_recovers(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    token = approve(workspace, session, proposal["proposal_id"])
    base = workspace.current_head()
    original = Workspace._append_event_unlocked
    failed = {"value": False}

    def fail_once(self: Workspace, event: dict) -> dict:
        if event.get("event") == "COMMIT" and not failed["value"]:
            failed["value"] = True
            raise OSError("simulated crash before the commit event")
        return original(self, event)

    with patch.object(Workspace, "_append_event_unlocked", fail_once):
        with pytest.raises(OSError):
            session.commit_plan(proposal["proposal_id"], token)

    assert workspace.current_head() == base
    assert any(item.get("plan_hash") == proposal["plan_hash"] for item in workspace.list_versions())
    result = session.commit_plan(proposal["proposal_id"], token)
    assert result["already_committed"] is False
    assert workspace.current_head() == result["version"]
    assert session.ledger["commits"] == 1


def test_concurrent_commits_serialize_and_one_wins(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    first = session.propose_plan(set_cell_plan(workspace, rid=1, value="one"))
    second = session.propose_plan(set_cell_plan(workspace, rid=2, value="two"))
    tokens = {
        first["proposal_id"]: approve(workspace, session, first["proposal_id"]),
        second["proposal_id"]: approve(workspace, session, second["proposal_id"]),
    }
    barrier = threading.Barrier(2)

    def run(proposal_id: str) -> tuple[str, object]:
        barrier.wait()
        try:
            return "ok", session.commit_plan(proposal_id, tokens[proposal_id])
        except DQError as error:
            return "error", error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [first["proposal_id"], second["proposal_id"]]))

    successes = [value for status, value in results if status == "ok"]
    failures = [value for status, value in results if status == "error"]
    assert len(successes) == 1
    assert failures == ["version_conflict"]
    assert workspace.current_head() == successes[0]["version"]
    assert session.ledger["commits"] == 1


def test_date_ambiguity_is_kernel_derived_and_flagged(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n05/06/2023\n07/08/2023\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%d/%m/%Y")
    evidence_id = profile["evidence_ids"]["date_format"]
    record = json.loads((session.run_dir / "evidence" / f"{evidence_id}.json").read_text(encoding="utf-8"))
    payload = record["payload"]
    assert payload["alternative_format"] == "%m/%d/%Y"
    assert payload["format_origin"] == "kernel_derived"
    assert payload["ambiguous_count"] == 2
    assert payload["disambiguating_examples"] == 0

    proposal = session.propose_plan(date_plan(workspace, evidence_id))
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "date_order_ambiguous" for flag in proposal["flags"])


def test_date_disambiguating_example_removes_ambiguity_flag(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n05/06/2023\n13/06/2023\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%d/%m/%Y")
    evidence_id = profile["evidence_ids"]["date_format"]
    record = json.loads((session.run_dir / "evidence" / f"{evidence_id}.json").read_text(encoding="utf-8"))
    payload = record["payload"]
    assert payload["ambiguous_count"] == 1
    assert payload["primary_only_count"] == 1
    assert payload["counterexamples_checked"] is True

    proposal = session.propose_plan(date_plan(workspace, evidence_id))
    assert not any(flag["code"] == "date_order_ambiguous" for flag in proposal["flags"])
    assert proposal["needs_approval"] is False


def test_mixed_date_orders_are_flagged(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n05/06/2023\n06/13/2023\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%d/%m/%Y")
    evidence_id = profile["evidence_ids"]["date_format"]
    record = json.loads((session.run_dir / "evidence" / f"{evidence_id}.json").read_text(encoding="utf-8"))
    assert record["payload"]["alternative_only_count"] == 1

    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [
            {
                "step_id": "drop",
                "op": "drop_rows",
                "params": {},
                "scope": {"kind": "rids", "rids": [2]},
                "evidence_ids": [],
                "preconditions": [],
            },
            {
                "step_id": "parse",
                "op": "parse_datetime",
                "params": {"column": "d", "format": "%d/%m/%Y", "timezone": "Asia/Shanghai"},
                "scope": {"kind": "all"},
                "evidence_ids": [evidence_id],
                "preconditions": [],
            },
        ],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "date_format_mixed" for flag in proposal["flags"])


def test_type_changing_operation_cannot_cover_only_part_of_a_column(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n05/06/2023\n07/08/2023\n")
    session = AgentSession(workspace, autonomy="guarded")
    evidence_id = session.profile(date_column="d", date_format="%d/%m/%Y")["evidence_ids"]["date_format"]
    assert_code("column_type_scope_required", lambda: session.propose_plan(date_plan(workspace, evidence_id, rids=[1])))


def test_detect_reports_leading_zero_identifier(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "zip\n021000\n100000\n")
    session = AgentSession(workspace)
    result = session.detect()
    assert any(issue["issue"] == "leading_zero_identifier" for issue in result["issues"])


def test_control_characters_in_header_are_rejected(tmp_path: Path) -> None:
    source = tmp_path / "bad.csv"
    source.write_text("ok,\u202eevil\n1,2\n", encoding="utf-8")
    assert_code("invalid_header", lambda: Workspace.create(tmp_path / "bad-workspace", source))


def test_event_log_tampering_is_detected(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\n")
    lines = workspace.event_path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["version"] = "v_" + "0" * 24
    lines[0] = json.dumps(record)
    workspace.event_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert_code("event_log_inconsistent", workspace.current_head)


def test_approval_expiry_and_single_use(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    assert_code(
        "approval_expired",
        lambda: session.commit_plan(
            proposal["proposal_id"],
            HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]), ttl_seconds=-1),
        ),
    )
    token = approve(workspace, session, proposal["proposal_id"])
    session.commit_plan(proposal["proposal_id"], token)
    assert_code("approval_used", lambda: HostApprovalBroker(workspace).validate(token, session._proposal(proposal["proposal_id"])))


def test_policy_is_part_of_the_proposal_boundary(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    guarded = AgentSession(workspace, autonomy="guarded", policy=Policy(autonomy="guarded"), run_id="run_policy")
    proposal = guarded.propose_plan(set_cell_plan(workspace))
    review = AgentSession(workspace, autonomy="review", run_id="run_policy")
    assert_code("policy_changed", lambda: review.commit_plan(proposal["proposal_id"]))


def test_model_request_cannot_carry_an_approval_token(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\n")
    session = AgentSession(workspace)
    proposal = session.propose_plan(set_cell_plan(workspace))
    request = {
        "protocol_version": "dq.worker.v1",
        "request_id": "r1",
        "tool": "propose_plan",
        "args": {"plan": set_cell_plan(workspace), "approval_token": "apr_" + "0" * 48},
    }
    assert_code("unknown_field", lambda: handle_request(request, session))


def test_host_control_refuses_an_incomplete_preview(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    proposal_id = proposal["proposal_id"]
    preview_dir = session.run_dir / "previews" / proposal_id
    (preview_dir / "complete.json").unlink()

    host = HostControl(workspace)
    assert_code("preview_incomplete", lambda: host.proposal_summary(session, proposal_id))
    assert_code("preview_incomplete", lambda: host.approve(session, proposal_id))
    assert_code("preview_incomplete", lambda: host.approve_and_commit(session, proposal_id))


def test_host_control_refuses_a_preview_with_a_missing_artifact(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    proposal_id = proposal["proposal_id"]
    (session.run_dir / "previews" / proposal_id / "data.parquet").unlink()

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal_id),
    )


def test_iso_dates_are_not_marked_as_day_month_ambiguous(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n2023-06-05\n2023-08-07\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%Y-%m-%d")
    evidence_id = profile["evidence_ids"]["date_format"]
    evidence = json.loads((session.run_dir / "evidence" / f"{evidence_id}.json").read_text(encoding="utf-8"))
    assert evidence["payload"]["alternative_format"] is None

    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "parse_datetime",
            "params": {"column": "d", "format": "%Y-%m-%d", "timezone": "Asia/Shanghai"},
            "scope": {"kind": "all"},
            "evidence_ids": [evidence_id],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert not any(flag["code"] == "date_order_ambiguous" for flag in proposal["flags"])


def test_guarded_category_mapping_always_requires_approval(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,sex\nA,M\nB,F\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(category_column="sex")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "map_categories",
            "params": {"column": "sex", "mapping": {"M": "F"}, "unmapped": "keep"},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["categories"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "semantic_mapping_requires_approval" for flag in proposal["flags"])


def test_guarded_missing_standardization_always_requires_approval(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,NA\nB,x\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(column="note", sentinels=["NA"])
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "standardize_missing",
            "params": {"column": "note", "sentinels": ["NA"], "replacement": None},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["missing_sentinels"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "missing_standardization_requires_approval" for flag in proposal["flags"])


def test_guarded_text_normalization_that_merges_values_requires_approval(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,x \n")
    session = AgentSession(workspace, autonomy="guarded")
    plan = {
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
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "text_normalization_merges_values" for flag in proposal["flags"])


def test_unsupported_date_format_is_rejected_before_execution(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n05/06/2023\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%x")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "parse_datetime",
            "params": {"column": "d", "format": "%x", "timezone": "Asia/Shanghai"},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["date_format"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    assert_code("date_format_uncertain", lambda: session.propose_plan(plan))


def test_compact_date_format_is_flagged_for_approval(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "d\n20240102\n")
    session = AgentSession(workspace, autonomy="guarded")
    profile = session.profile(date_column="d", date_format="%Y%d%m")
    evidence = json.loads((session.run_dir / "evidence" / f"{profile['evidence_ids']['date_format']}.json").read_text(encoding="utf-8"))
    assert evidence["payload"]["format_uncertain"] is True
    assert "compact_date_fields" in evidence["payload"]["format_issues"]
    assert evidence["payload"]["counterexamples_checked"] is False
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "parse_datetime",
            "params": {"column": "d", "format": "%Y%d%m", "timezone": "Asia/Shanghai"},
            "scope": {"kind": "all"},
            "evidence_ids": [profile["evidence_ids"]["date_format"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    proposal = session.propose_plan(plan)
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "date_format_uncertain" for flag in proposal["flags"])


def test_host_control_rejects_tampered_preview_artifact(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    preview_dir = session.run_dir / "previews" / proposal["proposal_id"]
    artifact = preview_dir / "summary.json"
    artifact.write_bytes(artifact.read_bytes() + b"\n")

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal["proposal_id"]),
    )


@pytest.mark.parametrize("artifact_name", ["data.parquet", "diff.parquet"])
def test_host_control_rejects_tampered_binary_preview(tmp_path: Path, artifact_name: str) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    preview_dir = session.run_dir / "previews" / proposal["proposal_id"]
    artifact = preview_dir / artifact_name
    artifact.write_bytes(artifact.read_bytes() + b"tamper")

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal["proposal_id"]),
    )


def test_host_control_rejects_a_corrupt_complete_marker(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    preview_dir = session.run_dir / "previews" / proposal["proposal_id"]
    (preview_dir / "complete.json").write_text("{not json", encoding="utf-8")

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal["proposal_id"]),
    )


def test_host_control_rejects_a_rehashed_but_wrong_summary(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    preview_dir = session.run_dir / "previews" / proposal["proposal_id"]
    summary_path = preview_dir / "summary.json"
    summary_path.write_text(json.dumps({"risk": "R0"}), encoding="utf-8")
    complete_path = preview_dir / "complete.json"
    complete = json.loads(complete_path.read_text(encoding="utf-8"))
    complete["artifacts"]["summary.json"] = sha256_file(summary_path)
    complete_path.write_text(json.dumps(complete), encoding="utf-8")

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal["proposal_id"]),
    )


def test_host_control_rejects_rehashed_data_with_different_content(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(set_cell_plan(workspace))
    preview_dir = session.run_dir / "previews" / proposal["proposal_id"]
    data_path = preview_dir / "data.parquet"
    frame = read_parquet(data_path)
    frame.loc[frame["_rid"] == 1, "note"] = "tampered"
    write_parquet(frame, data_path)
    complete_path = preview_dir / "complete.json"
    complete = json.loads(complete_path.read_text(encoding="utf-8"))
    complete["artifacts"]["data.parquet"] = sha256_file(data_path)
    complete_path.write_text(json.dumps(complete), encoding="utf-8")

    assert_code(
        "preview_incomplete",
        lambda: HostControl(workspace).proposal_summary(session, proposal["proposal_id"]),
    )


def test_proposal_diff_summary_tampering_is_rejected(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="guarded")
    proposal = session.propose_plan(set_cell_plan(workspace))
    proposal_path = session.run_dir / "proposals" / f"{proposal['proposal_id']}.json"
    record = json.loads(proposal_path.read_text(encoding="utf-8"))
    record["diff_summary"]["changed_cells"] = 0
    proposal_path.write_text(json.dumps(record), encoding="utf-8")

    assert_code("proposal_corrupt", lambda: session.commit_plan(proposal["proposal_id"]))


def test_literal_writes_require_approval_in_guarded_mode(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,y\n")
    session = AgentSession(workspace, autonomy="guarded")
    proposal = session.propose_plan(set_cell_plan(workspace))
    assert proposal["needs_approval"] is True
    assert any(flag["code"] == "literal_write_requires_approval" for flag in proposal["flags"])
    assert_code("approval_required", lambda: session.commit_plan(proposal["proposal_id"]))

    fill_source = tmp_path / "fill.csv"
    fill_source.write_text("k,note\nA,NA\nB,x\n", encoding="utf-8")
    fill_workspace = Workspace.create(tmp_path / "fill-workspace", fill_source)
    fill_session = AgentSession(fill_workspace, autonomy="guarded")
    profile = fill_session.profile(column="note", sentinels=["NA"])
    fill_plan = {
        "plan_version": 1,
        "base_version": fill_workspace.current_head(),
        "steps": [
            {
                "step_id": "standardize",
                "op": "standardize_missing",
                "params": {"column": "note", "sentinels": ["NA"], "replacement": None},
                "scope": {"kind": "all"},
                "evidence_ids": [profile["evidence_ids"]["missing_sentinels"]],
                "preconditions": [],
            },
            {
                "step_id": "fill",
                "op": "fill_constant",
                "params": {"column": "note", "value": "unknown"},
                "scope": {"kind": "all"},
                "evidence_ids": [],
                "preconditions": [],
            },
        ],
        "cannot_express": None,
        "uncertain": None,
    }
    fill_proposal = fill_session.propose_plan(fill_plan)
    assert fill_proposal["needs_approval"] is True
    assert any(flag["code"] == "literal_write_requires_approval" for flag in fill_proposal["flags"])


def test_verify_rejects_empty_assertions(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\n")
    session = AgentSession(workspace, autonomy="review")

    assert_code("invalid_assertion", lambda: session.verify(assertions=[]))
    assert_code("invalid_assertion", lambda: session.verify())
    assert_code(
        "invalid_assertion",
        lambda: handle_request(
            {
                "protocol_version": "dq.worker.v1",
                "request_id": "r1",
                "tool": "verify",
                "args": {"assertions": []},
            },
            session,
        ),
    )


def test_verify_runs_declared_assertions(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\nB,\n")
    session = AgentSession(workspace, autonomy="review")

    result = session.verify(assertions=[
        {"kind": "row_count_leq", "value": 2},
        {"kind": "no_nulls", "columns": ["k"]},
    ])

    assert result["ok"] is True
    assert result["content_verified"] is True
    assert len(result["results"]) == 2


def test_verify_error_lists_supported_assertion_kinds(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, "k,note\nA,x\n")
    session = AgentSession(workspace, autonomy="review")

    with pytest.raises(DQError) as captured:
        session.verify(assertions=[{"kind": "distinct_values", "columns": ["k"]}])

    assert captured.value.code == "invalid_assertion"
    for kind in ("row_count_leq", "unique", "no_nulls", "columns_exist"):
        assert kind in captured.value.message
