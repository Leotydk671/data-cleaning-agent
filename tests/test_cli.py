from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from dq_core import cli
from dq_core.ask_user import ASK_USER_PREFIX, AskUserBroker
from dq_core.contracts import MODEL_TOOLS, assert_model_tool_inventory
from dq_core.errors import DQError
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.worker import handle_request
from dq_core.workspace import Workspace


CSV_TEXT = "id,note\nA,x\nB,y\n"


def make_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(CSV_TEXT, encoding="utf-8")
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


def set_cell_script(workspace: Workspace) -> dict:
    return {
        "format": 1,
        "base": workspace.current_head(),
        "requests": [
            {"tool": "inspect", "args": {"columns": None, "limit": 2}},
            {"tool": "propose_plan", "args": {"plan": set_cell_plan(workspace)}},
        ],
    }


def write_script(tmp_path: Path, script: dict, name: str = "script.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    return path


def run_json(capsys, argv: list[str]) -> tuple[int, dict]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def propose(workspace: Workspace, tmp_path: Path, capsys) -> dict:
    script_path = write_script(tmp_path, set_cell_script(workspace))
    code, payload = run_json(capsys, [
        "--workspace", str(workspace.root), "--json", "propose",
        "--script", str(script_path), "--mode", "guarded",
    ])
    assert code == 0
    assert payload["ok"] is True
    return payload["proposals"][0]


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_cli_full_interactive_approval_flow(tmp_path: Path, capsys, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    proposal_id = proposal["proposal_id"]
    assert proposal["needs_approval"] is True

    code, diff = run_json(capsys, ["--workspace", str(workspace.root), "--json", "diff", proposal_id])
    assert code == 0
    assert diff["summary"]["needs_approval"] is True
    assert any(item["after"] == "changed" for item in diff["summary"]["change_inventory"])

    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "commit", proposal_id])
    assert code == 1
    assert payload["error"]["code"] == "approval_required"
    assert workspace.current_head() == proposal["base_version"]

    prefix = diff["preview_hash"][:6]
    monkeypatch.setattr(sys, "stdin", FakeTTY(prefix + "\n"))
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "approve", proposal_id])
    assert code == 0
    version = payload["result"]["version"]
    assert version != proposal["base_version"]
    assert workspace.current_head() == version

    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "verify"])
    assert code == 0
    assert payload["event_chain_ok"] is True
    assert payload["result"]["ok"] is True
    assert payload["content_verified"] is False
    assert payload["result"]["content_verified"] is False


def test_cli_verify_with_assertions_reports_content_verified(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    assertions = tmp_path / "assertions.json"
    assertions.write_text(json.dumps([{"kind": "row_count_leq", "value": 2}]), encoding="utf-8")

    code, payload = run_json(capsys, [
        "--workspace", str(workspace.root), "--json", "verify",
        "--assertions", str(assertions),
    ])

    assert code == 0
    assert payload["content_verified"] is True
    assert payload["result"]["content_verified"] is True
    assert payload["result"]["ok"] is True
    assert len(payload["result"]["results"]) == 1


def test_cli_approve_requires_a_tty(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    args = argparse.Namespace(workspace=str(workspace.root), json=False, proposal_id=proposal["proposal_id"])
    with pytest.raises(DQError) as captured:
        cli.cmd_approve(args, input_fn=lambda _: "", is_tty=False)
    assert captured.value.code == "tty_required"
    assert workspace.current_head() == proposal["base_version"]


def test_cli_approve_rejects_wrong_hash_prefix(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    args = argparse.Namespace(workspace=str(workspace.root), json=False, proposal_id=proposal["proposal_id"])
    with pytest.raises(DQError) as captured:
        cli.cmd_approve(args, input_fn=lambda _: "000000", is_tty=True)
    assert captured.value.code == "confirmation_mismatch"
    assert workspace.current_head() == proposal["base_version"]


@pytest.mark.parametrize(
    ("payload_request", "expected"),
    [
        ({"tool": "ask_user", "args": {"question": "continue?"}}, "host_tool_not_allowed"),
        ({"tool": "bash", "args": {}}, "unknown_tool"),
        ({"tool": "inspect", "args": {"columns": None, "limit": 1}, "approval_token": "x"}, "unknown_field"),
    ],
)
def test_cli_script_rejects_host_tools_and_inline_tokens(tmp_path: Path, capsys, payload_request: dict, expected: str) -> None:
    workspace = make_workspace(tmp_path)
    script = {"format": 1, "base": workspace.current_head(), "requests": [payload_request]}
    path = write_script(tmp_path, script)
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "propose", "--script", str(path)])
    assert code == 1
    assert payload["error"]["code"] == expected
    assert workspace.current_head() == workspace.meta()["base_version"]


def test_cli_script_rejects_commit_plan(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    script = {
        "format": 1,
        "base": workspace.current_head(),
        "requests": [{"tool": "commit_plan", "args": {"proposal_id": "prop_" + "0" * 24}}],
    }
    path = write_script(tmp_path, script)
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "propose", "--script", str(path)])
    assert code == 1
    assert payload["error"]["code"] == "script_tool_not_allowed"


def test_cli_script_rejects_stale_base(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    script = set_cell_script(workspace)
    script["base"] = "v_" + "0" * 12
    path = write_script(tmp_path, script)
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "propose", "--script", str(path)])
    assert code == 1
    assert payload["error"]["code"] == "stale_script"


def test_cli_diff_refuses_a_tampered_preview(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    matches = list((workspace.root / "runs").glob(f"*/previews/{proposal['proposal_id']}/data.parquet"))
    assert len(matches) == 1
    data_path = matches[0]
    data_path.write_bytes(data_path.read_bytes() + b"tamper")
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "diff", proposal["proposal_id"]])
    assert code == 1
    assert payload["error"]["code"] == "preview_incomplete"


def test_ask_user_answer_is_not_approval() -> None:
    output: list[str] = []
    broker = AskUserBroker(input_fn=lambda _: "yes", output_fn=output.append)
    with patch.object(HostApprovalBroker, "approve", side_effect=AssertionError("approval broker must not be called")):
        result = broker.ask("Continue?")
    assert result == {"answer": "yes", "approval": False}
    assert ASK_USER_PREFIX in output[0]
    assert "token" not in result


def test_tool_inventory_must_be_exact() -> None:
    assert_model_tool_inventory(MODEL_TOOLS + ("ask_user",))
    with pytest.raises(DQError) as captured:
        assert_model_tool_inventory(MODEL_TOOLS)
    assert captured.value.code == "tool_inventory_violation"


def test_worker_rejects_misrouted_ask_user(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review")
    with pytest.raises(DQError) as captured:
        handle_request({
            "protocol_version": "dq.worker.v1",
            "request_id": "r1",
            "tool": "ask_user",
            "args": {"question": "continue?"},
        }, session)
    assert captured.value.code == "host_tool_misrouted"


def test_convert_unit_fails_before_execution(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="guarded")
    plan = {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "convert_unit",
            "params": {"column": "note", "factor": "2"},
            "scope": {"kind": "all"},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }
    with pytest.raises(DQError) as captured:
        session.propose_plan(plan)
    assert captured.value.code == "evidence_generator_missing"


def test_status_lists_ops_without_evidence_generator(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    args = argparse.Namespace(workspace=str(workspace.root), json=False)
    result = cli.cmd_status(args)
    assert "convert_unit" in result["declared_without_evidence_generator"]


def test_cli_init_accepts_a_chinese_path_with_spaces(tmp_path: Path, capsys) -> None:
    source = tmp_path / "源 数据.csv"
    source.write_text(CSV_TEXT, encoding="utf-8")
    workspace = tmp_path / "工作 区"
    code, payload = run_json(capsys, [
        "--workspace", str(workspace), "--json", "init", "--csv", str(source),
    ])
    assert code == 0
    assert payload["ok"] is True
    assert payload["head"].startswith("v_")
    assert Path(payload["workspace"]) == workspace.resolve()


def test_cli_approve_rejects_a_piped_stdin(tmp_path: Path, capsys, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("not a terminal\n"))
    code, payload = run_json(capsys, [
        "--workspace", str(workspace.root), "--json", "approve", proposal["proposal_id"],
    ])
    assert code == 1
    assert payload["error"]["code"] == "tty_required"
    assert workspace.current_head() == proposal["base_version"]


def test_cli_does_not_leak_an_approval_token(tmp_path: Path, capsys, monkeypatch) -> None:
    workspace = make_workspace(tmp_path)
    proposal = propose(workspace, tmp_path, capsys)
    code, diff = run_json(capsys, ["--workspace", str(workspace.root), "--json", "diff", proposal["proposal_id"]])
    prefix = diff["preview_hash"][:6]
    monkeypatch.setattr(sys, "stdin", FakeTTY(prefix + "\n"))
    code, _ = run_json(capsys, ["--workspace", str(workspace.root), "--json", "approve", proposal["proposal_id"]])
    assert code == 0
    captured = capsys.readouterr()
    assert "apr_" not in captured.out
    assert "apr_" not in captured.err
    for path in workspace.root.rglob("*.jsonl"):
        assert "apr_" not in path.read_text(encoding="utf-8")


def test_cli_accepts_a_utf8_bom_script(tmp_path: Path, capsys) -> None:
    workspace = make_workspace(tmp_path)
    path = tmp_path / "script-bom.json"
    path.write_text(json.dumps(set_cell_script(workspace), ensure_ascii=False), encoding="utf-8-sig")
    code, payload = run_json(capsys, ["--workspace", str(workspace.root), "--json", "propose", "--script", str(path)])
    assert code == 0
    assert payload["ok"] is True


def test_cli_patch_summarizes_a_committed_version(tmp_path: Path, capsys) -> None:
    from dq_core.host import HostControl

    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_cli_patch")
    proposal = session.propose_plan(set_cell_plan(workspace))
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])

    code = cli.main(["--workspace", str(workspace.root), "patch"])
    captured = capsys.readouterr()
    assert code == 0
    assert "patch: verified" in captured.out
    assert committed["version"] in captured.out
    assert proposal["patch_sha256"] in captured.out