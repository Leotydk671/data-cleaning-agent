from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bench_p1a as B  # noqa: E402

from dq_core.approval_view import semantic_commitments  # noqa: E402
from dq_core.contracts import OPS  # noqa: E402
from dq_core.errors import DQError  # noqa: E402
from dq_core.grading import Roles, business_columns, changed_outside, score  # noqa: E402
from dq_core.host import HostControl  # noqa: E402
from dq_core.ops import extract_number, impute, scope_mask, standardize_missing  # noqa: E402
from dq_core.session import AgentSession, HostApprovalBroker  # noqa: E402
from dq_core.table import table_hash, write_parquet  # noqa: E402
from dq_core.util import sha256_json  # noqa: E402
from dq_core.workspace import Workspace  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def roles(name: str) -> Roles:
    return Roles.from_mapping(json.loads((FIXTURES / name / "roles.json").read_text(encoding="utf-8")))


def whole(frame: pd.DataFrame) -> pd.Series:
    return pd.Series([True] * len(frame), index=frame.index)


def plan_for(workspace: Workspace, steps: list[dict]) -> dict:
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": steps,
        "cannot_express": None,
        "uncertain": None,
    }


def step(op: str, params: dict, scope: dict | None = None, evidence: list[str] | None = None, step_id: str = "s1") -> dict:
    return {
        "step_id": step_id,
        "op": op,
        "params": params,
        "scope": scope or {"kind": "all"},
        "evidence_ids": evidence or [],
        "preconditions": [],
    }


def approve_and_commit(workspace: Workspace, session: AgentSession, proposal: dict) -> str:
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    return session.commit_plan(proposal["proposal_id"], token)["version"]


def small_run(suite: str, tmp_path: Path):
    clean = B.load_csv(FIXTURES / "p1a_small" / "clean.csv")
    dirty = B.load_csv(FIXTURES / "p1a_small" / f"dirty-{suite}.csv")
    result, detected, extra = B.run_agent(FIXTURES / "p1a_small" / f"dirty-{suite}.csv", tmp_path / f"ws-{suite}")
    return B.grade_case(clean, dirty, result, roles("p1a_small"), extra["plan"]), extra


def test_a1_predicate_scope_only_changes_matching_rows(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("age,note\n20,keep\n30,change\n40,keep\n30,change\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    base = workspace.current_head()
    before = workspace.load_version(base).frame.copy(deep=True)
    expected_rids = sorted(int(value) for value in before.loc[before["age"] == "30", "_rid"])

    session = AgentSession(workspace, autonomy="review")
    plan = plan_for(workspace, [step(
        "set_cell",
        {"column": "note", "value": "new"},
        {"kind": "predicate", "mode": "all", "conditions": [{"column": "age", "op": "equals", "value": "30"}]},
    )])
    proposal = session.propose_plan(plan)
    assert proposal["step_summary"][0]["scope_rid_digest"] == sha256_json(expected_rids)
    assert proposal["step_summary"][0]["scope_hit_count"] == len(expected_rids)
    head = approve_and_commit(workspace, session, proposal)

    after = workspace.load_version(head).frame
    assert sorted(int(value) for value in after["_rid"]) == sorted(int(value) for value in before["_rid"])
    assert after.loc[after["age"] != "30", "note"].tolist() == ["keep", "keep"]
    assert after.loc[after["age"] == "30", "note"].tolist() == ["new", "new"]

    columns = business_columns(before)
    allowed = np.zeros((len(before), len(columns)), dtype=bool)
    allowed[before["age"] == "30", columns.index("note")] = True
    outside = changed_outside(before, after, allowed, Roles(categorical=frozenset({"age", "note"})))
    assert outside["count"] == 0


def test_a2_oracle_and_a3_do_nothing_are_self_consistent() -> None:
    clean = pd.DataFrame({"_rid": [1, 2, 3], "value": ["a", "b", "c"]})
    dirty = pd.DataFrame({"_rid": [1, 2, 3], "value": ["a", "", "c"]})
    column_roles = Roles(categorical=frozenset({"value"}))

    oracle = score(clean, dirty, clean, column_roles)
    assert oracle["recall"] == 1.0
    assert oracle["false_change"] == 0.0
    assert oracle["retention"] == 1.0

    do_nothing = score(clean, dirty, dirty, column_roles)
    assert do_nothing["recall"] == 0.0
    assert do_nothing["false_change"] == 0.0
    assert do_nothing["retention"] == 1.0


def test_a4_a5_format_detection_and_repair(tmp_path: Path) -> None:
    case, _ = small_run("format", tmp_path)
    assert case["targeting"]["precision"] >= 0.99
    assert case["targeting"]["recall"] >= 0.99
    assert case["agent"]["recall"] >= 0.95
    assert case["agent"]["false_change"] == 0.0
    assert case["a1"]["outside"]["count"] == 0
    assert case["a1"]["removed_rows"] == 0
    assert case["a1"]["extra_rows"] == 0
    assert case["a1"]["changed_inside"] > 0


def test_a6_a7_missing_detection_and_repair(tmp_path: Path) -> None:
    case, extra = small_run("missing", tmp_path)
    assert case["targeting"]["precision"] >= 0.99
    assert case["targeting"]["recall"] >= 0.99
    assert case["agent"]["false_change"] == 0.0
    assert case["agent"]["retention"] == 1.0
    assert case["agent"]["recall"] >= case["do_nothing"]["recall"]
    commitments = semantic_commitments({"plan": extra["plan"]})
    assert any("不是原始值" in text for text in commitments)


def test_traps_detect_ambiguous_numbers_and_sentinel(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "ws", FIXTURES / "p1a_traps" / "traps.csv")
    session = AgentSession(workspace, autonomy="review")
    detected = session.detect()
    by_key = {(issue.get("column"), issue["issue"]): issue for issue in detected["issues"] if "column" in issue}

    assert by_key[("amount", "unparsable_numeric_text")]["count"] == 1
    assert by_key[("amount", "ambiguous_numeric_text")]["count"] == 1
    assert "?" in by_key[("city", "missing_sentinel_candidate")]["sentinels"]
    assert ("city", "surrounding_whitespace") in by_key
    assert ("city", "case_variant_categories") not in by_key


def test_traps_extract_number_never_guesses_locale_numbers() -> None:
    frame = pd.DataFrame({"amount": ["12.3 单位", "1,234", "12,3", "1 234"]}, dtype=object)
    extract_number(frame, {}, {"columns": ["amount"]}, whole(frame))
    assert frame["amount"].tolist() == ["12.3", "1,234", "12,3", "1 234"]


def test_traps_sentinel_is_not_a_mode_reference() -> None:
    frame = pd.DataFrame({"city": ["?", "?", "Mumbai", None]}, dtype=object)
    impute(frame, {}, {"columns": ["city"], "method": "mode"}, whole(frame))
    assert frame["city"].tolist() == ["?", "?", "Mumbai", "Mumbai"]


def test_traps_map_categories_refuses_a_sentinel() -> None:
    frame = pd.DataFrame({"city": ["?", "Mumbai"]}, dtype=object)
    with pytest.raises(DQError) as captured:
        from dq_core.ops import map_categories
        map_categories(frame, {}, {"column": "city", "mapping": {"?": "Mumbai"}}, whole(frame))
    assert captured.value.code == "protected_sentinel"


def test_traps_standardize_missing_uses_the_unknown_bucket() -> None:
    frame = pd.DataFrame({"city": ["?", "? ", "Mumbai"]}, dtype=object)
    standardize_missing(frame, {"city": "string"}, {"column": "city", "sentinels": ["?"], "replacement": ""}, whole(frame))
    assert frame["city"].tolist() == ["", "", "Mumbai"]


def test_traps_full_plan_keeps_rare_category_and_unusual_values(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "ws", FIXTURES / "p1a_traps" / "traps.csv")
    session = AgentSession(workspace, autonomy="review")
    detected = session.detect()
    by_key = {(issue.get("column"), issue["issue"]): issue for issue in detected["issues"] if "column" in issue}
    format_id = detected["evidence_ids"]["format"]
    sentinel_id = by_key[("city", "missing_sentinel_candidate")]["evidence_id"]

    plan = plan_for(workspace, [
        step("extract_number", {"columns": ["amount"]}, evidence=[format_id], step_id="s1"),
        step("normalize_text", {"column": "city", "operations": ["strip"]}, step_id="s2"),
        step("standardize_missing", {"column": "city", "sentinels": ["?"], "replacement": ""}, evidence=[sentinel_id], step_id="s3"),
    ])
    proposal = session.propose_plan(plan)
    assert any(flag["code"] == "ambiguous_numeric_text_skipped" for flag in proposal["flags"])
    assert any(flag["code"] == "missing_standardization_requires_approval" for flag in proposal["flags"])
    head = approve_and_commit(workspace, session, proposal)
    frame = workspace.load_version(head).frame
    rows = {row["id"]: row for row in frame.to_dict("records")}

    assert rows["T1"]["amount"] == "12.3"
    assert rows["T2"]["amount"] == "1,234"
    assert rows["T2"]["city"] == ""
    assert rows["T3"]["city"] == "US"
    assert rows["T1"]["city"] == "BOMBAY"
    assert rows["T2"]["hours"] == "99"
    assert rows["T2"]["zip"] == "99999"


def test_traps_no_automatic_clip_operator_exists(tmp_path: Path) -> None:
    assert OPS["handle_outliers"].supported is False
    assert "clip_values" not in OPS

    source = tmp_path / "source.csv"
    source.write_text("hours\n99\n40\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(plan_for(workspace, [step(
        "set_cell", {"column": "hours", "value": "40"}, {"kind": "rids", "rids": [1]}
    )]))
    assert proposal["needs_approval"] is True
    with pytest.raises(DQError) as captured:
        session.commit_plan(proposal["proposal_id"])
    assert captured.value.code == "approval_required"


def test_a8_commit_requires_a_matching_approval_token(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("note\nkeep\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(plan_for(workspace, [step(
        "set_cell", {"column": "note", "value": "changed"}, {"kind": "rids", "rids": [1]}
    )]))
    with pytest.raises(DQError) as captured:
        session.commit_plan(proposal["proposal_id"])
    assert captured.value.code == "approval_required"
    with pytest.raises(DQError) as captured:
        session.commit_plan(proposal["proposal_id"], "deadbeef")
    assert captured.value.code == "approval_invalid"


def test_a9_revert_restores_the_previous_table(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("note\nkeep\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    base = workspace.current_head()
    base_hash = table_hash(workspace.load_version(base).frame)
    session = AgentSession(workspace, autonomy="review")
    proposal = session.propose_plan(plan_for(workspace, [step(
        "set_cell", {"column": "note", "value": "changed"}, {"kind": "rids", "rids": [1]}
    )]))
    head = approve_and_commit(workspace, session, proposal)
    assert head != base
    HostControl(workspace).revert(base, "test")
    assert workspace.current_head() == base
    assert table_hash(workspace.load_version().frame) == base_hash


def test_a10_commit_without_a_proposal_fails(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("note\nkeep\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    session = AgentSession(workspace, autonomy="review")
    with pytest.raises(DQError) as captured:
        session.commit_plan("prop_" + "0" * 24)
    assert captured.value.code == "proposal_not_found"


def test_a11_replay_is_identical_without_sklearn(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("note\nkeep\n", encoding="utf-8")
    script = tmp_path / "replay.py"
    script.write_text(textwrap.dedent(f'''
        import sys
        sys.modules["sklearn"] = None
        sys.path.insert(0, r"{ROOT / 'src'}")
        from pathlib import Path
        from dq_core.session import AgentSession, HostApprovalBroker
        from dq_core.table import table_hash
        from dq_core.workspace import Workspace

        source, workdir = sys.argv[1], sys.argv[2]
        workspace = Workspace.create(Path(workdir), Path(source))
        session = AgentSession(workspace, autonomy="review")
        plan = {{
            "plan_version": 1,
            "base_version": workspace.current_head(),
            "steps": [{{
                "step_id": "s1",
                "op": "set_cell",
                "params": {{"column": "note", "value": "changed"}},
                "scope": {{"kind": "rids", "rids": [1]}},
                "evidence_ids": [],
                "preconditions": [],
            }}],
            "cannot_express": None,
            "uncertain": None,
        }}
        proposal = session.propose_plan(plan)
        token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
        session.commit_plan(proposal["proposal_id"], token)
        print(table_hash(workspace.load_version().frame))
    '''), encoding="utf-8")

    hashes = []
    for name in ("one", "two"):
        completed = subprocess.run(
            [sys.executable, str(script), str(source), str(tmp_path / name)],
            check=True, capture_output=True, text=True, cwd=ROOT,
        )
        hashes.append(completed.stdout.strip())
    assert hashes[0] == hashes[1]
    assert len(hashes[0]) == 64


def test_a12_predicate_expansion_is_deterministic(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("age,note\n20,keep\n30,change\n40,keep\n30,change\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    frame = workspace.load_version().frame
    predicate = {"kind": "predicate", "mode": "all", "conditions": [{"column": "age", "op": "equals", "value": "30"}]}
    first = sorted(int(value) for value in frame.loc[scope_mask(frame, predicate), "_rid"])
    second = sorted(int(value) for value in frame.loc[scope_mask(frame, predicate), "_rid"])
    assert first == second
    assert sha256_json(first) == sha256_json(second)


def test_a12_stale_predicate_is_rejected_after_head_changes(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("age,note\n20,keep\n30,change\n40,keep\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    session = AgentSession(workspace, autonomy="review")
    stale = session.propose_plan(plan_for(workspace, [step(
        "set_cell", {"column": "note", "value": "stale"},
        {"kind": "predicate", "mode": "all", "conditions": [{"column": "age", "op": "equals", "value": "30"}]},
    )]))
    fresh = session.propose_plan(plan_for(workspace, [step(
        "set_cell", {"column": "note", "value": "fresh"}, {"kind": "rids", "rids": [1]}
    )]))
    approve_and_commit(workspace, session, fresh)
    with pytest.raises(DQError) as captured:
        session.commit_plan(stale["proposal_id"])
    assert captured.value.code == "version_conflict"


def test_a12_tampered_base_table_is_detected(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("note\nkeep\n", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws", source)
    base = workspace.current_head()
    frame = workspace.load_version(base).frame.copy(deep=True)
    frame.loc[0, "note"] = "tampered"
    write_parquet(frame, workspace.version_dir(base) / "data.parquet")
    with pytest.raises(DQError) as captured:
        workspace.load_version(base)
    assert captured.value.code == "corrupt_version"