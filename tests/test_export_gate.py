from __future__ import annotations

import json
from pathlib import Path

import pytest

from dq_core.errors import DQError
from dq_core.host import HostControl
from dq_core.session import AgentSession
from dq_core.workspace import Workspace


def make_workspace(tmp_path: Path, text: str = "id,note\nA,x\nB,y\n") -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(text, encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def set_cell_plan(workspace: Workspace) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "set_cell",
            "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1]},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def blocked_details(callback) -> dict:
    with pytest.raises(DQError) as captured:
        callback()
    assert captured.value.code == "export_blocked"
    return captured.value.details


def test_export_requires_verify_bound_to_the_current_head(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    missing = next(check for check in details["checks"] if check["code"] == "VERIFY_MISSING")
    assert missing["waivable"] is True
    assert len(missing["fingerprint"]) == 12
    assert not (tmp_path / "out.csv").exists()


def test_export_writes_a_transport_csv_and_a_host_generated_report(tmp_path: Path) -> None:
    workspace = make_workspace(
        tmp_path,
        'id,zip,note\nA,021000,"hello, world"\nB,100000,\nC,300000,"line1\nline2"\n',
    )
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    assert session.verify([{"kind": "row_count_leq", "value": 10}])["ok"] is True

    result = HostControl(workspace).export_dataset(tmp_path / "published" / "cleaned.csv")
    assert result["export_kind"] == "transport"
    assert result["certification"] == "none"
    assert result["row_count"] == 3
    assert result["columns"] == ["id", "zip", "note"]
    assert result["path"].endswith("cleaned.csv")

    csv_text = Path(result["path"]).read_text(encoding="utf-8")
    assert csv_text == 'id,zip,note\nA,021000,"hello, world"\nB,100000,\nC,300000,"line1\nline2"\n'
    assert "_rid" not in csv_text.splitlines()[0]
    assert "021000" in csv_text

    report = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
    assert report["export_kind"] == "transport"
    assert report["certification"] == "none"
    assert report["export"]["csv_sha256"] == result["csv_sha256"]
    assert report["roundtrip"]["ok"] is True
    assert report["columns"]["hashes"]["zip"]["changed"] is False
    statuses = {check["code"]: check["status"] for check in report["checks"]}
    assert statuses["VERIFY"] == "pass"
    assert statuses["EXPORT_ROUNDTRIP"] == "pass"
    assert statuses["ROLE_LABEL"] == "not_checked"
    assert statuses["RID_MAPPING"] == "not_checked"
    assert any("not a certified clean dataset" in item for item in report["limitations"])


def test_an_old_verify_cannot_back_a_new_head(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    assert session.verify([{"kind": "row_count_leq", "value": 10}])["ok"] is True
    proposal = session.propose_plan(set_cell_plan(workspace))
    HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])

    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    assert any(check["code"] == "VERIFY_MISSING" for check in details["checks"])


def test_a_failed_verify_blocks_export(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    assert session.verify([{"kind": "row_count_leq", "value": 0}])["ok"] is False

    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    failed = next(check for check in details["checks"] if check["code"] == "VERIFY_FAILED")
    assert failed["waivable"] is True
    assert len(failed["fingerprint"]) == 12


def test_a_live_proposal_blocks_export_and_cannot_be_waived(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    session.propose_plan(set_cell_plan(workspace))
    session.verify([{"kind": "row_count_leq", "value": 10}])

    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    proposal_check = next(check for check in details["checks"] if check["code"] == "PROPOSALS")
    assert proposal_check["waivable"] is False
    assert proposal_check["detail"]["open"][0]["proposal_id"].startswith("prop_")

    with pytest.raises(DQError) as captured:
        HostControl(workspace).export_dataset(
            tmp_path / "out.csv",
            waivers=[f"PROPOSALS:{proposal_check['fingerprint']}"],
            waiver_reason="trying to waive an undecided change",
        )
    assert captured.value.code == "invalid_waiver"


def test_unresolved_findings_block_export_and_can_be_waived_with_a_fingerprint(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, 'id,amount\nA,1\nB,2\nC,3\nD,4\nE,5\nF,"1,234"\n')
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    session.verify([{"kind": "row_count_leq", "value": 10}])

    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    unresolved = next(check for check in details["checks"] if check["code"] == "UNRESOLVED_FINDINGS")
    assert unresolved["detail"]["unresolved"][0]["column"] == "amount"
    assert len(unresolved["fingerprint"]) == 12

    result = HostControl(workspace).export_dataset(
        tmp_path / "out.csv",
        waivers=[f"UNRESOLVED_FINDINGS:{unresolved['fingerprint']}"],
        waiver_reason="the 1,234 value is a recorded locale exception for this prototype",
    )
    report = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
    statuses = {check["code"]: check["status"] for check in report["checks"]}
    assert statuses["UNRESOLVED_FINDINGS"] == "waived"
    assert report["waivers"][0]["operator"]
    assert report["waivers"][0]["human_asserted"] is True


def test_waiver_requires_a_reason_and_must_match_a_current_failure(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    details = blocked_details(lambda: HostControl(workspace).export_dataset(tmp_path / "out.csv"))
    fingerprint = next(check for check in details["checks"] if check["code"] == "VERIFY_MISSING")["fingerprint"]

    with pytest.raises(DQError) as captured:
        HostControl(workspace).export_dataset(
            tmp_path / "out.csv",
            waivers=[f"VERIFY_MISSING:{fingerprint}"],
        )
    assert captured.value.code == "invalid_waiver"

    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    session.verify([{"kind": "row_count_leq", "value": 10}])
    with pytest.raises(DQError) as captured:
        HostControl(workspace).export_dataset(
            tmp_path / "out.csv",
            waivers=[f"VERIFY_MISSING:{fingerprint}"],
            waiver_reason="this waiver is stale and must not be accepted",
        )
    assert captured.value.code == "waiver_unused"


def test_export_refuses_inside_workspace_and_existing_output(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    session.verify([{"kind": "row_count_leq", "value": 10}])

    with pytest.raises(DQError) as captured:
        HostControl(workspace).export_dataset(workspace.root / "cleaned.csv")
    assert captured.value.code == "export_path_inside_workspace"

    output = tmp_path / "out.csv"
    output.write_text("already here", encoding="utf-8")
    with pytest.raises(DQError) as captured:
        HostControl(workspace).export_dataset(output)
    assert captured.value.code == "output_exists"
    assert output.read_text(encoding="utf-8") == "already here"


def test_export_report_records_the_commit_chain_and_approval(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export")
    proposal = session.propose_plan(set_cell_plan(workspace))
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    session.verify([{"kind": "row_count_leq", "value": 10}])

    result = HostControl(workspace).export_dataset(tmp_path / "out.csv")
    report = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
    assert len(report["commits"]) == 1
    assert report["commits"][0]["version"] == committed["version"]
    assert report["commits"][0]["proposal_id"] == proposal["proposal_id"]
    assert report["commits"][0]["plan_source"] == "model_proposed_and_host_validated"
    assert report["approvals"][0]["proposal_id"] == proposal["proposal_id"]
    assert report["approvals"][0]["used"] is True
    assert "token" not in json.dumps(report).lower()


def test_verify_event_does_not_move_head(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    head = workspace.current_head()
    session = AgentSession(workspace, autonomy="review", run_id="run_verify")
    session.verify([{"kind": "row_count_leq", "value": 10}])
    assert workspace.current_head() == head
    assert any(event.get("event") == "VERIFY" for event in workspace.events())


def test_free_text_with_two_numbers_is_not_an_ambiguous_numeric_column(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, 'id,note\nA,hello\nB,"line1\nline2"\n')
    report = AgentSession(workspace, autonomy="review", run_id="run_detect").detect()
    assert not [issue for issue in report["issues"] if issue["issue"] == "ambiguous_numeric_text"]
