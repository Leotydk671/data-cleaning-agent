from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from dq_core.approval_view import build_approval_view
from dq_core import knn as knn_core
from dq_core.errors import DQError
from dq_core.host import HostApprovalBroker, HostControl
from dq_core.session import AgentSession
from dq_core.workspace import Workspace

NAN = float("nan")


def error_code(callback) -> str:
    with pytest.raises(DQError) as caught:
        callback()
    return caught.value.code


def make_workspace(tmp_path: Path, protected: list[str] | None = None) -> Workspace:
    source = tmp_path / "source.csv"
    source.write_text(
        "id,age,edu,income\n"
        "1,20,10,3.0\n"
        "2,22,12,4.0\n"
        "3,24,12,\n"
        "4,50,18,9.0\n"
        "5,52,18,10.0\n",
        encoding="utf-8",
    )
    return Workspace.create(tmp_path / "workspace", source, protected_columns=protected)


def make_wide_workspace(tmp_path: Path) -> Workspace:
    rows = ["id,age,edu,income"]
    for index in range(1, 61):
        age = 20 + index
        edu = 8 + (index % 5)
        income = "" if index % 7 == 0 else f"{100 + index * 3}.0"
        rows.append(f"{index},{age},{edu},{income}")
    source = tmp_path / "wide.csv"
    source.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return Workspace.create(tmp_path / "wide-workspace", source)


def knn_plan(session: AgentSession, workspace: Workspace, **overrides) -> dict:
    detection = session.detect()
    params = {
        "column": "income",
        "feature_columns": ["age", "edu"],
        "n_neighbors": 1,
        "standardize": "none",
        "min_overlap": 1,
    }
    params.update(overrides)
    return {
        "plan_version": 1,
        "base_version": workspace.current_head(),
        "steps": [{
            "step_id": "s1",
            "op": "impute_knn",
            "params": params,
            "scope": {"kind": "all"},
            "evidence_ids": [detection["evidence_ids"]["missingness"]],
            "preconditions": [],
        }],
        "cannot_express": None,
        "uncertain": None,
    }


# --- core -----------------------------------------------------------------

def test_core_matches_hand_computation() -> None:
    features = np.array([[1.0, 2.0, NAN], [1.0, 5.0, 7.0], [NAN, 2.0, 3.0]])
    target = np.array([NAN, 10.0, 20.0])
    fit = np.array([False, True, True])
    apply = np.array([True, False, False])
    ids = np.array([30, 10, 20], dtype=np.int64)

    filled, stats = knn_core.impute(features, target, fit, apply, ids, n_neighbors=1, standardize="none", min_overlap=1)
    assert filled[0] == 20.0
    assert stats["filled_count"] == 1
    assert stats["donor_count"] == 2

    filled, _ = knn_core.impute(features, target, fit, apply, ids, n_neighbors=2, standardize="none", min_overlap=1)
    assert filled[0] == 15.0

    filled, stats = knn_core.impute(features, target, fit, apply, ids, n_neighbors=2, standardize="none", min_overlap=2)
    assert np.isnan(filled[0])
    assert stats["unfilled_insufficient_donors_count"] == 1


def test_core_tie_break_follows_stable_row_id_not_position() -> None:
    features = np.array([[0.0], [0.0], [1.0]])
    target = np.array([100.0, 200.0, NAN])
    fit = np.array([True, True, True])
    apply = np.array([False, False, True])
    ids = np.array([5, 9, 1], dtype=np.int64)

    filled, _ = knn_core.impute(features, target, fit, apply, ids, n_neighbors=1, standardize="none", min_overlap=1)
    assert filled[2] == 100.0

    order = np.array([2, 1, 0])
    filled, _ = knn_core.impute(
        features[order], target[order], fit[order], apply[order], ids[order],
        n_neighbors=1, standardize="none", min_overlap=1,
    )
    assert filled[0] == 100.0


def test_core_zero_overlap_donor_is_ineligible() -> None:
    features = np.array([[NAN, NAN], [1.0, 2.0]])
    target = np.array([NAN, 10.0])
    fit = np.array([True, True])
    apply = np.array([True, False])
    ids = np.array([1, 2], dtype=np.int64)

    filled, stats = knn_core.impute(features, target, fit, apply, ids, n_neighbors=1, standardize="none", min_overlap=1)
    assert np.isnan(filled[0])
    assert stats["unfilled_no_overlap_count"] == 1
    assert stats["filled_count"] == 0


def test_core_zscore_ignores_constant_feature() -> None:
    features = np.array([[7.0, 1.0], [7.0, 2.0], [7.0, 3.0]])
    target = np.array([1.0, 2.0, NAN])
    fit = np.array([True, True, True])
    apply = np.array([False, False, True])
    ids = np.array([1, 2, 3], dtype=np.int64)

    filled, stats = knn_core.impute(features, target, fit, apply, ids, n_neighbors=1, standardize="zscore", min_overlap=1)
    assert stats["zero_variance_features"] == 1
    assert filled[2] == 2.0


def test_core_block_size_does_not_change_results() -> None:
    rng = np.random.default_rng(7)
    features = rng.normal(size=(120, 4))
    features[rng.random(size=features.shape) < 0.15] = NAN
    target = rng.normal(size=120)
    target[rng.random(size=120) < 0.2] = NAN
    fit = np.ones(120, dtype=bool)
    apply = np.ones(120, dtype=bool)
    ids = np.arange(1, 121, dtype=np.int64)

    small = knn_core._impute_impl(features, target, fit, apply, ids, 3, "zscore", 1, 1)
    large = knn_core._impute_impl(features, target, fit, apply, ids, 3, "zscore", 1, 512)
    assert np.array_equal(small[0], large[0], equal_nan=True)
    assert small[1] == large[1]


def test_core_holdout_is_deterministic() -> None:
    rng = np.random.default_rng(3)
    features = rng.normal(size=(80, 3))
    target = rng.normal(size=80)
    fit = np.ones(80, dtype=bool)
    apply = np.ones(80, dtype=bool)
    ids = np.arange(1, 81, dtype=np.int64)

    first = knn_core.holdout_error(features, target, fit, apply, ids, n_neighbors=3, standardize="zscore", min_overlap=1, holdout_percent=5, seed_text="seed")
    second = knn_core.holdout_error(features, target, fit, apply, ids, n_neighbors=3, standardize="zscore", min_overlap=1, holdout_percent=5, seed_text="seed")
    assert first == second
    assert first["holdout_count"] >= 1


# --- integration ----------------------------------------------------------

def test_impute_knn_fills_only_missing_cells_and_keeps_the_column_type(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_knn")
    proposal = session.propose_plan(knn_plan(session, workspace, n_neighbors=1))

    assert proposal["step_details"]["s1"]["column"] == "income"
    assert proposal["step_summary"][0]["diff"]["changed_cells"] == 1
    assert proposal["patch_steps"][0]["replay_mode"] == "patch"

    state = workspace.load_version()
    assert state.schema["income"] == "string"

    HostControl(workspace).approve_and_commit(session, proposal["proposal_id"])
    committed = workspace.load_version()
    assert committed.frame.loc[committed.frame["_rid"] == 3, "income"].iloc[0] == "4.0"
    assert committed.schema["income"] == "string"


def test_impute_knn_is_replayable_without_recomputing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_knn_replay")
    proposal = session.propose_plan(knn_plan(session, workspace, n_neighbors=1))
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))

    def explode(*args, **kwargs):
        raise AssertionError("the KNN backend must not run at commit time")

    monkeypatch.setattr("dq_core.ops.knn_core.impute", explode)
    committed = session.commit_plan(proposal["proposal_id"], token)
    assert committed["version"] is not None
    assert workspace.load_version().frame.loc[workspace.load_version().frame["_rid"] == 3, "income"].iloc[0] == "4.0"


def test_impute_knn_rejects_a_protected_target_column(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path, protected=["income"])
    session = AgentSession(workspace, autonomy="review", run_id="run_knn_protected")
    plan = knn_plan(session, workspace)
    assert error_code(lambda: session.propose_plan(plan)) == "protected_column_write"


def test_impute_knn_rejects_the_target_as_a_feature(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_knn_overlap")
    plan = knn_plan(session, workspace, feature_columns=["age", "income"])
    assert error_code(lambda: session.propose_plan(plan)) == "invalid_params"


def test_impute_knn_requires_standardize(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_knn_std")
    plan = knn_plan(session, workspace)
    del plan["steps"][0]["params"]["standardize"]
    assert error_code(lambda: session.propose_plan(plan)) == "invalid_params"


def test_impute_knn_card_reports_the_holdout_backtest(tmp_path: Path) -> None:
    workspace = make_wide_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="review", run_id="run_knn_card")
    proposal = session.propose_plan(knn_plan(session, workspace, n_neighbors=3, standardize="zscore"))
    holdout = proposal["step_details"]["s1"]["holdout"]
    assert holdout["skipped"] is None
    assert holdout["scored_count"] >= 1

    view = build_approval_view(
        session._proposal(proposal["proposal_id"]),
        run_id=session.run_id,
        dataset_id=workspace.dataset_id(),
        proposal_summary_sha256="a" * 64,
    )
    commitments = " ".join(view["semantic_commitments"])
    assert "留出回测" in commitments
    assert "KNN" in commitments
    assert "不是观测值" in commitments
    assert "拟合使用全表所有行" in commitments


def test_impute_knn_flags_model_based_writes(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    session = AgentSession(workspace, autonomy="guarded", run_id="run_knn_flag")
    proposal = session.propose_plan(knn_plan(session, workspace))
    codes = {flag["code"] for flag in proposal["flags"]}
    assert "model_based_imputation" in codes
    assert proposal["needs_approval"] is True

def test_holdout_numbers_do_not_depend_on_when_the_workspace_was_created(tmp_path: Path) -> None:
    first = make_wide_workspace(tmp_path)
    session_a = AgentSession(first, autonomy="review", run_id="run_det_a")
    proposal_a = session_a.propose_plan(knn_plan(session_a, first, n_neighbors=3, standardize="zscore"))

    other = tmp_path / "second"
    other.mkdir()
    second = make_wide_workspace(other)
    session_b = AgentSession(second, autonomy="review", run_id="run_det_b")
    proposal_b = session_b.propose_plan(knn_plan(session_b, second, n_neighbors=3, standardize="zscore"))

    holdout_a = proposal_a["step_details"]["s1"]["holdout"]
    holdout_b = proposal_b["step_details"]["s1"]["holdout"]
    assert holdout_a["holdout_count"] == holdout_b["holdout_count"]
    assert holdout_a["knn_mae"] == holdout_b["knn_mae"]
    assert holdout_a["median_mae"] == holdout_b["median_mae"]
