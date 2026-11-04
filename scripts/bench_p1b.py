"""Bench driver for P1b: duplicate + magnify, scripted planner, row-level grader.

The driver is dataset agnostic.  It assumes the pollution protocol used by the
data team: the dirty table is the clean table **plus appended rows** in the same
order, so the first ``len(clean)`` rows are the originals and every later
``_rid`` is a candidate pollutant.  It builds a workspace from the dirty file,
turns `detect` output into a plan with a deliberately dumb scripted planner,
runs the approval/commit path, and reports row-level recall and over-deletion.

Deletion is the only permitted effect here: a magnified copy must be removed,
not clipped back, so cell-level recall is not meaningful for this bench.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd

from dq_core.near_duplicate import detect_near_duplicates
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.workspace import Workspace

ROW_ID = "_rid"


def build_plan(frame: pd.DataFrame, detected: dict[str, Any], only: str = "auto", first_only: bool = False) -> dict[str, Any]:
    issues = detected["issues"]
    steps: list[dict[str, Any]] = []
    duplicate = next((item for item in issues if item["issue"] == "duplicate_rows"), None)
    near = next((item for item in issues if item["issue"] == "near_duplicate_rows"), None)
    if only == "near":
        duplicate = None
    elif only == "duplicate":
        near = None
    if duplicate is not None:
        steps.append({
            "step_id": "dedupe",
            "op": "drop_duplicates",
            "params": {"keys": [column for column in frame.columns if column != ROW_ID], "keep": "first"},
            "scope": {"kind": "all"},
            "evidence_ids": [duplicate["evidence_id"]],
            "preconditions": [],
        })
    if near is not None and (not first_only or not steps):
        steps.append({
            "step_id": "drop_scaled_copies",
            "op": "drop_near_duplicates",
            "params": {"factor": str(int(near["factor"]))},
            "scope": {"kind": "all"},
            "evidence_ids": [near["evidence_id"]],
            "preconditions": [],
        })
    if first_only:
        steps = steps[:1]
    return {
        "plan_version": 1,
        "base_version": None,
        "steps": steps,
        "cannot_express": None,
        "uncertain": None,
    }


def run_agent(dirty_csv: Path, workdir: Path, only: str = "auto") -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    workspace = Workspace.create(workdir, dirty_csv)
    rounds: list[dict[str, Any]] = []
    detected: dict[str, Any] = {"issues": []}
    for _ in range(3):
        session = AgentSession(workspace, autonomy="review")
        detected = session.detect()
        state = workspace.load_version(workspace.current_head())
        frame = state.frame.copy(deep=True)
        plan = build_plan(frame, detected, only, first_only=True)
        if not plan["steps"]:
            break
        plan["base_version"] = workspace.current_head()
        proposal = session.propose_plan(plan)
        token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
        committed = session.commit_plan(proposal["proposal_id"], token)
        rounds.append({"plan": plan, "commit": committed, "impact": proposal["impact"]})
        if only != "auto":
            break
    final = workspace.load_version(workspace.current_head())
    return final.frame.copy(deep=True), detected, {"rounds": rounds}


def grade(clean: pd.DataFrame, dirty: pd.DataFrame, result: pd.DataFrame) -> dict[str, Any]:
    original_rids = set(range(1, len(clean) + 1))
    appended_rids = set(range(len(clean) + 1, len(dirty) + 1))
    removed = set(int(value) for value in dirty[ROW_ID]) - set(int(value) for value in result[ROW_ID])
    removed_original = removed & original_rids
    removed_appended = removed & appended_rids
    columns = [column for column in clean.columns if column != ROW_ID]
    ordered = result.sort_values(ROW_ID).drop(columns=[ROW_ID]).reset_index(drop=True)

    exact_mask = dirty.duplicated(subset=columns, keep="first")
    exact_identifiable = set(int(value) for value in dirty.loc[exact_mask, ROW_ID]) & appended_rids
    # Near-duplicate evidence is rebuilt after exact dedupe in the real workflow.
    # Compute the ceiling with the same order so it does not understate what the
    # detector can find once exact copies no longer dominate the factor scan.
    after_exact = dirty.loc[~exact_mask].reset_index(drop=True)
    near_scan = detect_near_duplicates(after_exact)
    near_identifiable = {int(copy_rid) for _base_rid, copy_rid in near_scan.pairs} & appended_rids
    identifiable_appended = exact_identifiable | near_identifiable
    removed_identifiable = removed_appended & identifiable_appended

    return {
        "rows": {"clean": len(clean), "dirty": len(dirty), "result": len(result)},
        "appended": len(appended_rids),
        "removed": len(removed),
        "row_recall": round(len(removed_appended) / len(appended_rids), 6) if appended_rids else None,
        "identifiability": {
            "exact_duplicate_appended": len(exact_identifiable),
            "scaled_duplicate_appended": len(near_identifiable),
            "identifiable_appended": len(identifiable_appended),
            "unidentifiable_appended": len(appended_rids - identifiable_appended),
            "ceiling_recall": round(len(identifiable_appended) / len(appended_rids), 6) if appended_rids else None,
        },
        "removed_identifiable": len(removed_identifiable),
        "recall_vs_ceiling": round(len(removed_identifiable) / len(identifiable_appended), 6) if identifiable_appended else None,
        "over_deleted": len(removed_original),
        "over_deleted_rate": round(len(removed_original) / len(clean), 6) if len(clean) else None,
        "exact_restore": bool(len(ordered) == len(clean) and ordered[columns].equals(clean[columns].reset_index(drop=True))),
    }


def load_csv(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    frame.insert(0, ROW_ID, pd.Series(range(1, len(frame) + 1), dtype="int64"))
    return frame


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", required=True, type=Path)
    parser.add_argument("--dirty", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--workdir", type=Path, default=None)
    parser.add_argument("--only", choices=("auto", "duplicate", "near"), default="auto",
                        help="restrict the scripted planner to one removal kind (default: react to both)")
    args = parser.parse_args(argv)

    clean = load_csv(args.clean)
    dirty = load_csv(args.dirty)
    if len(dirty) < len(clean):
        raise SystemExit("dirty table must contain the clean rows plus appended rows")

    with tempfile.TemporaryDirectory() as temporary:
        workdir = args.workdir or Path(temporary) / "workspace"
        result, detected, extra = run_agent(args.dirty, workdir, args.only)
    report = {
        "clean": str(args.clean),
        "dirty": str(args.dirty),
        "issues": [(item["issue"], item.get("count")) for item in detected["issues"]],
        "rounds": extra["rounds"],
        "grade": grade(clean, dirty, result),
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    grade_row = report["grade"]
    ceiling = grade_row["identifiability"]
    print(
        f"{args.dirty.name}: appended={grade_row['appended']} removed={grade_row['removed']} "
        f"row_recall={grade_row['row_recall']} ceiling_recall={ceiling['ceiling_recall']} "
        f"recall_vs_ceiling={grade_row['recall_vs_ceiling']} over_deleted={grade_row['over_deleted']} "
        f"exact_restore={grade_row['exact_restore']}"
    )
    if args.out is None:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())