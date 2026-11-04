from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from dq_core.bridge import BRIDGE_VERSION, main
from dq_core.contracts import PROTOCOL_VERSION
from dq_core.workspace import Workspace


CSV_TEXT = "id,note\nA,x\nB,y\n"
RUN_ID = "run_bridge_test_0001"


def make_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(CSV_TEXT, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def plan_for(workspace: Workspace, value: str = "changed") -> dict:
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


def tool_request(tool: str, args: dict, request_id: str = "req-1", run_id: str = RUN_ID) -> dict:
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "tool",
        "run_id": run_id,
        "payload": {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "tool": tool,
            "args": args,
        },
    }


def approval_request(proposal_id: str, request_id: str = "req-2", run_id: str = RUN_ID, **extra) -> dict:
    body = {"proposal_id": proposal_id, **extra}
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "host_approve_commit",
        "run_id": run_id,
        "payload": body,
    }
def revert_request(target_version: str, request_id: str = "req-3", run_id: str = RUN_ID, **extra) -> dict:
    body = {"target_version": target_version, **extra}
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "host_revert",
        "run_id": run_id,
        "payload": body,
    }


def status_request(request_id: str = "req-4", run_id: str = RUN_ID, **extra) -> dict:
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "host_status",
        "run_id": run_id,
        "payload": extra,
    }


def export_request(proposal_id: str, preview_hash: str, request_id: str = "req-5", run_id: str = RUN_ID) -> dict:
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "host_export_preview_diff",
        "run_id": run_id,
        "payload": {"proposal_id": proposal_id, "expected_preview_hash": preview_hash},
    }


def export_dataset_request(output: str, request_id: str = "req-6", run_id: str = RUN_ID, **extra) -> dict:
    return {
        "bridge_version": BRIDGE_VERSION,
        "request_id": request_id,
        "kind": "host_export_dataset",
        "run_id": run_id,
        "payload": {"output": output, **extra},
    }


class _Stdin:
    def __init__(self, raw: str) -> None:
        self.buffer = io.BytesIO(raw.encode("utf-8"))


def run_bridge(monkeypatch, workspace, request, mode="review", allow_host_actions=False, raw=None):
    text_in = raw if raw is not None else json.dumps(request, ensure_ascii=False)
    monkeypatch.setattr(sys, "stdin", _Stdin(text_in))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    argv = ["--workspace", str(workspace.root), "--mode", mode]
    if allow_host_actions:
        argv.append("--allow-host-actions")
    code = main(argv)
    written = out.getvalue()
    assert written.count("\n") == 1 and written.endswith("\n"), written
    return code, json.loads(written), written


def run_bridge_process(workspace, request, mode="review", allow_host_actions=False):
    argv = [sys.executable, "-m", "dq_core.bridge", "--workspace", str(workspace.root), "--mode", mode]
    if allow_host_actions:
        argv.append("--allow-host-actions")
    completed = subprocess.run(
        argv,
        input=json.dumps(request, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (completed.stdout, completed.stderr)
    return completed.returncode, json.loads(lines[0])


def test_bridge_exports_a_verified_preview_only_as_a_host_action(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal = proposed["result"]["result"]
    request = export_request(proposal["proposal_id"], proposal["preview_hash"])

    code, denied, _ = run_bridge(monkeypatch, workspace, request, mode="review")
    assert code == 0
    assert denied["ok"] is False
    assert denied["error"]["code"] == "host_action_not_allowed"

    code, exported, _ = run_bridge(monkeypatch, workspace, request, mode="review", allow_host_actions=True)
    assert code == 0
    assert exported["ok"] is True
    result = exported["result"]
    assert result["preview_hash"] == proposal["preview_hash"]
    assert result["path"].endswith(".diff.txt")
    assert result["lines"] > 1

    code, model_attempt, _ = run_bridge(
        monkeypatch,
        workspace,
        tool_request("export_preview_diff", {"proposal_id": proposal["proposal_id"]}),
        mode="review",
        allow_host_actions=True,
    )
    assert code == 0
    assert model_attempt["ok"] is False
    assert model_attempt["error"]["code"] == "unknown_tool"


def test_bridge_exports_a_transport_dataset_only_as_a_host_action(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, verified, _ = run_bridge(
        monkeypatch,
        workspace,
        tool_request("verify", {"assertions": [{"kind": "row_count_leq", "value": 10}], "version": None}),
        mode="review",
    )
    assert verified["ok"] is True
    request = export_dataset_request(str(tmp_path / "published" / "cleaned.csv"))

    code, denied, _ = run_bridge(monkeypatch, workspace, request, mode="review")
    assert code == 0
    assert denied["ok"] is False
    assert denied["error"]["code"] == "host_action_not_allowed"

    code, exported, _ = run_bridge(monkeypatch, workspace, request, mode="review", allow_host_actions=True)
    assert code == 0
    assert exported["ok"] is True
    result = exported["result"]
    assert result["export_kind"] == "transport"
    assert Path(result["path"]).read_text(encoding="utf-8") == CSV_TEXT
    assert Path(result["report_path"]).is_file()

    code, model_attempt, _ = run_bridge(
        monkeypatch,
        workspace,
        tool_request("export_dataset", {"output": str(tmp_path / "model.csv")}),
        mode="review",
        allow_host_actions=True,
    )
    assert code == 0
    assert model_attempt["ok"] is False
    assert model_attempt["error"]["code"] == "unknown_tool"


def test_bridge_tool_call_returns_one_envelope(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    code, response, _ = run_bridge(
        monkeypatch, workspace, tool_request("inspect", {"columns": None, "limit": 2}), mode="guarded",
    )
    assert code == 0
    assert set(response) == {"bridge_version", "request_id", "ok", "result"}
    assert response["bridge_version"] == BRIDGE_VERSION
    assert response["request_id"] == "req-1"
    assert response["ok"] is True
    assert response["result"]["ok"] is True
    assert response["result"]["request_id"] == "req-1"
    assert response["result"]["result"]["sample"] == [
        {"_rid": "1", "id": "A", "note": "x"},
        {"_rid": "2", "id": "B", "note": "y"},
    ]


def test_bridge_rejects_unknown_envelope_field(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    request = tool_request("inspect", {"columns": None, "limit": 2})
    request["approval_token"] = "apr_forged"
    code, response, _ = run_bridge(monkeypatch, workspace, request, mode="guarded")
    assert code == 0
    assert response["ok"] is False
    assert set(response) == {"bridge_version", "request_id", "ok", "error"}
    assert set(response["error"]) == {"code", "message", "details"}
    assert response["error"]["code"] == "unknown_field"
    assert "approval_token" in response["error"]["details"]["fields"]


def test_bridge_rejects_an_unsupported_version(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    request = tool_request("inspect", {"columns": None, "limit": 2})
    request["bridge_version"] = "dq.bridge.v1"
    code, response, _ = run_bridge(monkeypatch, workspace, request, mode="guarded")
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "bridge_version_mismatch"


def test_bridge_rejects_an_unknown_kind(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    request = tool_request("inspect", {"columns": None, "limit": 2})
    request["kind"] = "host_delete_everything"
    code, response, _ = run_bridge(monkeypatch, workspace, request, mode="guarded")
    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_kind"


def test_bridge_rejects_a_malformed_run_id(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    request = tool_request("inspect", {"columns": None, "limit": 2}, run_id="../../escape")
    code, response, _ = run_bridge(monkeypatch, workspace, request, mode="guarded")
    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_run_id"


def test_bridge_rejects_input_that_is_not_json(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    code, response, _ = run_bridge(monkeypatch, workspace, None, mode="guarded", raw="not json at all")
    assert code == 0
    assert response["request_id"] is None
    assert response["error"]["code"] == "invalid_json"


def test_bridge_rejects_a_mismatched_inner_request_id(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    request = tool_request("inspect", {"columns": None, "limit": 2})
    request["payload"]["request_id"] = "req-other"
    code, response, _ = run_bridge(monkeypatch, workspace, request, mode="guarded")
    assert response["ok"] is False
    assert response["error"]["code"] == "request_id_mismatch"


def test_bridge_host_action_needs_the_explicit_flag(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal_id = proposed["result"]["result"]["proposal_id"]
    code, response, _ = run_bridge(monkeypatch, workspace, approval_request(proposal_id), mode="review")
    assert response["ok"] is False
    assert response["error"]["code"] == "host_action_not_allowed"
    assert workspace.current_head() == proposed["result"]["result"]["base_version"]


def test_bridge_approval_flow_commits_without_leaking_a_token(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    base_version = workspace.current_head()
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal = proposed["result"]["result"]
    assert proposal["needs_approval"] is True

    code, response, written = run_bridge(
        monkeypatch, workspace, approval_request(proposal["proposal_id"], expected_preview_hash=proposal["preview_hash"]),
        mode="review", allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is True
    version = response["result"]["version"]
    assert version != base_version
    assert workspace.current_head() == version
    assert "apr_" not in written
    assert "apr_" not in json.dumps(response, ensure_ascii=False)


def test_bridge_rejects_a_changed_preview_expectation(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal = proposed["result"]["result"]
    code, response, _ = run_bridge(
        monkeypatch, workspace, approval_request(proposal["proposal_id"], expected_preview_hash="0" * 64),
        mode="review", allow_host_actions=True,
    )
    assert response["ok"] is False
    assert response["error"]["code"] == "preview_changed"
    assert workspace.current_head() == proposal["base_version"]


def test_bridge_policy_change_between_propose_and_commit_is_rejected(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal = proposed["result"]["result"]
    code, response, _ = run_bridge(
        monkeypatch, workspace, approval_request(proposal["proposal_id"]), mode="guarded", allow_host_actions=True,
    )
    assert response["ok"] is False
    assert response["error"]["code"] == "policy_changed"
    assert workspace.current_head() == proposal["base_version"]


def test_bridge_model_tool_cannot_supply_an_approval_token(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal_id = proposed["result"]["result"]["proposal_id"]
    code, response, _ = run_bridge(
        monkeypatch, workspace,
        tool_request("propose_plan", {"plan": plan_for(workspace), "approval_token": "apr_forged"}),
        mode="review",
    )
    assert response["ok"] is False
    assert response["error"]["code"] == "unknown_field"
    assert workspace.current_head() == proposed["result"]["result"]["base_version"]


def test_bridge_commit_plan_is_not_a_model_tool(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal_id = proposed["result"]["result"]["proposal_id"]
    code, response, _ = run_bridge(
        monkeypatch, workspace, tool_request("commit_plan", {"proposal_id": proposal_id}), mode="review",
    )
    assert response["ok"] is False
    assert response["error"]["code"] == "unknown_tool"
    assert workspace.current_head() == proposed["result"]["result"]["base_version"]


def test_bridge_host_approval_commits_a_low_risk_guarded_proposal(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.csv"
    source.write_text("id,note\nA, x \nB, y \n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "workspace", source)
    base_version = workspace.current_head()
    plan = {
        "plan_version": 1,
        "base_version": base_version,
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
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan}), mode="guarded",
    )
    proposal = proposed["result"]["result"]
    assert proposal["flags"] == []
    assert proposal["needs_approval"] is False
    code, response, _ = run_bridge(
        monkeypatch, workspace, approval_request(proposal["proposal_id"]), mode="guarded", allow_host_actions=True,
    )
    assert response["ok"] is True
    assert workspace.current_head() != base_version


def test_bridge_literal_write_always_needs_approval_in_guarded_mode(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="guarded",
    )
    proposal = proposed["result"]["result"]
    assert proposal["risk"] == "R3"
    assert proposal["needs_approval"] is True
    assert [flag["code"] for flag in proposal["flags"]] == ["literal_write_requires_approval"]


def test_bridge_unknown_proposal_is_an_error_not_a_crash(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    code, response, _ = run_bridge(
        monkeypatch,
        workspace,
        approval_request("prop_" + "0" * 24),
        mode="guarded",
        allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "proposal_not_found"


def test_bridge_keeps_the_run_across_separate_processes(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    base_version = workspace.current_head()

    first_code, proposed = run_bridge_process(
        workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}, request_id="req-a"), mode="review",
    )
    assert first_code == 0
    assert proposed["ok"] is True
    proposal = proposed["result"]["result"]
    assert proposal["needs_approval"] is True

    second_code, committed = run_bridge_process(
        workspace, approval_request(proposal["proposal_id"], request_id="req-b"), mode="review", allow_host_actions=True,
    )
    assert second_code == 0
    assert committed["ok"] is True, committed
    assert committed["request_id"] == "req-b"
    version = committed["result"]["version"]
    assert version != base_version
    assert workspace.current_head() == version

def test_bridge_host_status_requires_the_explicit_flag(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    code, response, _ = run_bridge(monkeypatch, workspace, status_request(), mode="guarded")
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "host_action_not_allowed"


def test_bridge_host_status_is_read_only_and_reports_versions(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    before = workspace.current_head()
    code, response, _ = run_bridge(
        monkeypatch, workspace, status_request(), mode="guarded", allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is True
    assert response["result"]["head"] == before
    assert response["result"]["workspace"] == str(workspace.root)
    assert [item["version"] for item in response["result"]["versions"]] == [before]


def test_bridge_host_status_rejects_unknown_fields(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    code, response, _ = run_bridge(
        monkeypatch, workspace, status_request(include_oracle=True), mode="guarded", allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "unknown_field"


def test_bridge_host_revert_requires_the_explicit_flag(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    base = workspace.current_head()
    code, response, _ = run_bridge(monkeypatch, workspace, revert_request(base), mode="guarded")
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "host_action_not_allowed"


def test_bridge_host_revert_moves_head_back_without_rewriting_versions(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    base = workspace.current_head()
    _, proposed, _ = run_bridge(
        monkeypatch, workspace, tool_request("propose_plan", {"plan": plan_for(workspace)}), mode="review",
    )
    proposal = proposed["result"]["result"]
    _, committed, _ = run_bridge(
        monkeypatch, workspace, approval_request(proposal["proposal_id"], expected_preview_hash=proposal["preview_hash"]),
        mode="review", allow_host_actions=True,
    )
    assert committed["ok"] is True, committed
    versions_after_commit = len(workspace.list_versions())
    assert versions_after_commit == 2

    code, reverted, _ = run_bridge(
        monkeypatch, workspace, revert_request(base, reason="test rollback"), mode="review", allow_host_actions=True,
    )
    assert code == 0
    assert reverted["ok"] is True, reverted
    assert reverted["result"]["version"] == base
    assert workspace.current_head() == base
    assert len(workspace.list_versions()) == versions_after_commit


def test_bridge_host_revert_refuses_an_agent_actor(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    base = workspace.current_head()
    code, response, _ = run_bridge(
        monkeypatch, workspace, revert_request(base, actor="agent"), mode="guarded", allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "host_required"
    assert workspace.current_head() == base


def test_bridge_host_revert_rejects_unknown_fields(tmp_path, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    base = workspace.current_head()
    code, response, _ = run_bridge(
        monkeypatch, workspace, revert_request(base, force=True), mode="guarded", allow_host_actions=True,
    )
    assert code == 0
    assert response["ok"] is False
    assert response["error"]["code"] == "unknown_field"
    assert "force" in response["error"]["details"]["fields"]
