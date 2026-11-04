from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from dataclasses import replace

from dq_core import ops as ops_module
from dq_core.contracts import OPS
from dq_core.errors import DQError
from dq_core.host import HostApprovalBroker, HostControl
from dq_core.patch import (
    PATCH_FILE,
    PatchArtifact,
    apply_step_patch,
    cell_hash,
    patch_logical_sha256,
    read_patch,
    write_patch,
)
from dq_core.session import AgentSession
from dq_core.table import table_hash
from dq_core.workspace import Workspace


def make_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text("id,note,score\nA,x,1.5\nB,y,2.5\nC,z,3.5\n", encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def set_cells_plan(workspace: Workspace) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "set_cell",
            "params": {"column": "note", "value": "changed"},
            "scope": {"kind": "rids", "rids": [1, 3]},
            "evidence_ids": [],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def error_code(callback) -> str:
    with pytest.raises(DQError) as caught:
        callback()
    return caught.value.code


def preview_patch(session: AgentSession, proposal_id: str):
    return read_patch(session.run_dir / "previews" / proposal_id / PATCH_FILE)


def test_cell_hash_is_dtype_aware_and_distinguishes_null_and_empty() -> None:
    assert cell_hash(None, "string") != cell_hash("", "string")
    assert cell_hash(None, "string") != cell_hash("None", "string")
    assert cell_hash(1, "float") == cell_hash(1.0, "float")
    assert cell_hash(-0.0, "float") != cell_hash(0.0, "float")
    assert cell_hash("1", "string") != cell_hash(1, "int64")
    assert cell_hash(True, "bool") != cell_hash("true", "string")


def test_proposal_patch_replays_to_the_approved_table_hash(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_patch")
    plan = set_cells_plan(workspace)
    proposal = session.propose_plan(plan)
    artifact = preview_patch(session, proposal["proposal_id"])
    record = json.loads((session.run_dir / "proposals" / f"{proposal['proposal_id']}.json").read_text(encoding="utf-8"))

    assert artifact.cell_count == 2
    assert artifact.header["base_version"] == workspace.current_head()
    assert artifact.header["plan_hash"] == proposal["plan_hash"]
    assert artifact.header["result_data_sha256"] == record["preview_data_sha256"]
    assert artifact.header["cell_count"] == 2

    base = workspace.load_version()
    rows = artifact.table.to_pylist()
    replayed = apply_step_patch(base.frame.copy(), plan["steps"][0], rows, 0)
    assert table_hash(replayed) == record["preview_data_sha256"]
    assert replayed.loc[replayed["_rid"] == 1, "note"].item() == "changed"
    assert replayed.loc[replayed["_rid"] == 2, "note"].item() == "y"


def test_patch_roundtrip_and_logical_hash(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_roundtrip")
    proposal = session.propose_plan(set_cells_plan(workspace))
    artifact = preview_patch(session, proposal["proposal_id"])

    path = tmp_path / "copy.parquet"
    write_patch(path, artifact)
    loaded = read_patch(path)
    assert loaded.sha256 == artifact.sha256
    assert loaded.header == artifact.header
    assert loaded.table.to_pylist() == artifact.table.to_pylist()


def test_commit_writes_a_manifest_bound_version_patch(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_commit_patch")
    proposal = session.propose_plan(set_cells_plan(workspace))
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])

    manifest = workspace.manifest(committed["version"])
    assert manifest["patch"]["cell_count"] == 2
    assert manifest["patch"]["sha256"] == proposal["patch_sha256"]
    assert (workspace.version_dir(committed["version"]) / PATCH_FILE).is_file()
    artifact = workspace.patch(committed["version"])
    assert artifact.sha256 == proposal["patch_sha256"]


def test_tampered_patch_file_is_rejected_by_version_validation(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_tamper_file")
    proposal = session.propose_plan(set_cells_plan(workspace))
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    path = workspace.version_dir(committed["version"]) / PATCH_FILE
    path.write_bytes(path.read_bytes() + b"tamper")

    assert error_code(lambda: workspace.validate_version(committed["version"])) == "corrupt_version"


def test_tampered_patch_content_fails_the_logical_hash(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_tamper_content")
    proposal = session.propose_plan(set_cells_plan(workspace))
    artifact = preview_patch(session, proposal["proposal_id"])

    rows = artifact.table.to_pylist()
    rows[0]["after_repr"] = "tampered"
    modified = pa.Table.from_pylist(rows, schema=artifact.table.schema).replace_schema_metadata(artifact.table.schema.metadata)
    path = tmp_path / "tampered.parquet"
    pq.write_table(modified, path)

    assert error_code(lambda: read_patch(path)) == "patch_hash_mismatch"


def test_patch_cannot_be_applied_twice(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_twice")
    plan = set_cells_plan(workspace)
    proposal = session.propose_plan(plan)
    artifact = preview_patch(session, proposal["proposal_id"])
    rows = artifact.table.to_pylist()
    once = apply_step_patch(workspace.load_version().frame.copy(), plan["steps"][0], rows, 0)

    assert error_code(lambda: apply_step_patch(once, plan["steps"][0], rows, 0)) == "patch_before_mismatch"


def test_patch_must_cover_every_changed_cell(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_incomplete")
    plan = set_cells_plan(workspace)
    proposal = session.propose_plan(plan)
    artifact = preview_patch(session, proposal["proposal_id"])
    rows = artifact.table.to_pylist()
    expected = artifact.header["steps"][0]["cell_count"]

    assert error_code(lambda: apply_step_patch(workspace.load_version().frame.copy(), plan["steps"][0], rows[:1], 0, expected_cell_count=expected)) == "patch_incomplete"


def test_patch_outside_the_frozen_scope_is_rejected(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_scope")
    plan = set_cells_plan(workspace)
    proposal = session.propose_plan(plan)
    rows = preview_patch(session, proposal["proposal_id"]).table.to_pylist()
    rows[0]["rid"] = 2

    assert error_code(lambda: apply_step_patch(workspace.load_version().frame.copy(), plan["steps"][0], rows, 0)) == "patch_outside_target"


def test_non_cell_step_cannot_be_replayed_from_a_cell_patch() -> None:
    import pandas as pd

    frame = pd.DataFrame({"_rid": [1], "x": ["a"]})
    step = {"step_id": "s1", "op": "drop_rows", "params": {}, "scope": {"kind": "all"}}
    rows = [{"step_idx": 0, "step_id": "s1", "op": "drop_rows", "rid": 1, "column": "x", "dtype": "string", "before_hash": "a", "after_is_null": True, "after_repr": None, "after_hash": "b"}]
    assert error_code(lambda: apply_step_patch(frame, step, rows, 0)) == "patch_step_not_cell_only"


def test_export_reports_and_verifies_the_version_patch(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_export_patch")
    proposal = session.propose_plan(set_cells_plan(workspace))
    committed = HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    session.verify([{"kind": "row_count_leq", "value": 10}])

    result = HostControl(workspace).export_dataset(tmp_path / "out" / "cleaned.csv")
    report = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
    assert report["patch"]["present"] is True
    assert report["patch"]["verified"] is True
    assert report["patch"]["sha256"] == proposal["patch_sha256"]
    assert report["patch"]["cell_count"] == 2
    statuses = {check["code"]: check["status"] for check in report["checks"]}
    assert statuses["PATCH_INTEGRITY"] == "pass"
    assert "patch.parquet" not in report["absent"]
    assert committed["version"] == report["version_id"]

def make_impute_workspace(tmp_path: Path) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text("id,score\nA,1\nB,\nC,3\nD,4\n", encoding="utf-8")
    return Workspace.create(tmp_path / "workspace", source)


def impute_plan(session: AgentSession, workspace: Workspace) -> dict:
    detected = session.detect()
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "impute",
            "params": {"columns": ["score"], "method": "median"},
            "scope": {"kind": "all"},
            "evidence_ids": [detected["evidence_ids"]["missingness"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


def approve_proposal(session: AgentSession, workspace: Workspace, proposal_id: str) -> str:
    return HostApprovalBroker(workspace).approve(session._proposal(proposal_id))


def test_patch_mode_commits_without_calling_the_statistical_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_impute_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_patch_mode")
    monkeypatch.setitem(OPS, "impute", replace(OPS["impute"], replay_mode="patch"))

    proposal = session.propose_plan(impute_plan(session, workspace))
    assert proposal["patch_steps"][0]["replay_mode"] == "patch"
    token = approve_proposal(session, workspace, proposal["proposal_id"])

    class BackendUnavailable(RuntimeError):
        pass

    def unavailable(*args, **kwargs):
        raise BackendUnavailable("the statistical backend is disabled")

    monkeypatch.setattr(ops_module, "impute", unavailable)
    committed = session.commit_plan(proposal["proposal_id"], token)

    version = workspace.load_version(committed["version"])
    record = json.loads((session.run_dir / "proposals" / f"{proposal['proposal_id']}.json").read_text(encoding="utf-8"))
    assert table_hash(version.frame) == record["preview_data_sha256"]
    assert workspace.patch(committed["version"]).sha256 == proposal["patch_sha256"]
    assert str(version.frame.loc[version.frame["_rid"] == 2, "score"].item()) == "3"
    assert workspace.manifest(committed["version"])["patch"]["steps"][0]["replay_mode"] == "patch"


def test_recompute_mode_still_calls_the_backend_and_fails_when_it_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_impute_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_recompute_control")
    proposal = session.propose_plan(impute_plan(session, workspace))
    token = approve_proposal(session, workspace, proposal["proposal_id"])

    class BackendUnavailable(RuntimeError):
        pass

    def unavailable(*args, **kwargs):
        raise BackendUnavailable("the statistical backend is disabled")

    monkeypatch.setattr(ops_module, "impute", unavailable)
    with pytest.raises(BackendUnavailable):
        session.commit_plan(proposal["proposal_id"], token)


def test_replay_mode_drift_is_rejected_after_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_impute_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_mode_drift")
    monkeypatch.setitem(OPS, "impute", replace(OPS["impute"], replay_mode="patch"))
    proposal = session.propose_plan(impute_plan(session, workspace))
    token = approve_proposal(session, workspace, proposal["proposal_id"])

    monkeypatch.setitem(OPS, "impute", replace(OPS["impute"], replay_mode="recompute"))
    assert error_code(lambda: session.commit_plan(proposal["proposal_id"], token)) == "replay_mode_drift"


def test_tampered_patch_content_with_a_valid_hash_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_impute_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_patch_tamper")
    monkeypatch.setitem(OPS, "impute", replace(OPS["impute"], replay_mode="patch"))
    proposal = session.propose_plan(impute_plan(session, workspace))
    token = approve_proposal(session, workspace, proposal["proposal_id"])

    path = session.run_dir / "previews" / proposal["proposal_id"] / PATCH_FILE
    artifact = read_patch(path)
    rows = artifact.table.to_pylist()
    rows[0]["after_repr"] = "4"
    table = pa.Table.from_pylist(rows, schema=artifact.table.schema)
    tampered = PatchArtifact(
        table=table,
        header=artifact.header,
        sha256=patch_logical_sha256(artifact.header, rows),
        cell_count=len(rows),
    )
    write_patch(path, tampered)

    assert error_code(lambda: session.commit_plan(proposal["proposal_id"], token)) == "patch_hash_mismatch"


def test_commit_requires_the_approved_patch_even_for_recompute_plans(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_missing_patch")
    proposal = session.propose_plan(set_cells_plan(workspace))
    token = approve_proposal(session, workspace, proposal["proposal_id"])
    (session.run_dir / "previews" / proposal["proposal_id"] / PATCH_FILE).unlink()

    assert error_code(lambda: session.commit_plan(proposal["proposal_id"], token)) == "patch_missing"


def test_mixed_plan_replays_the_patch_step_and_recomputes_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_impute_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_mixed_patch")
    monkeypatch.setitem(OPS, "impute", replace(OPS["impute"], replay_mode="patch"))
    plan = impute_plan(session, workspace)
    plan["steps"].append({
        "step_id": "s2",
        "op": "set_cell",
        "params": {"column": "id", "value": "Z"},
        "scope": {"kind": "rids", "rids": [1]},
        "evidence_ids": [],
        "preconditions": [],
    })
    proposal = session.propose_plan(plan)
    token = approve_proposal(session, workspace, proposal["proposal_id"])

    def unavailable(*args, **kwargs):
        raise AssertionError("the patch step must not call impute again")

    monkeypatch.setattr(ops_module, "impute", unavailable)
    committed = session.commit_plan(proposal["proposal_id"], token)
    record = json.loads((session.run_dir / "proposals" / f"{proposal['proposal_id']}.json").read_text(encoding="utf-8"))
    assert table_hash(workspace.load_version(committed["version"]).frame) == record["preview_data_sha256"]

