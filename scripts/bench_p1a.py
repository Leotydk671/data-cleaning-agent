"""Bench driver for P1a: missing + format, scripted planner, real grader.

The driver is dataset agnostic. It takes a clean CSV and a dirty CSV with the
same row order, builds a workspace from the dirty file, lets a *scripted*
planner (a stand-in for the model) turn `detect` output into a plan, runs the
approval and commit path, and grades the result against the clean table.

The scripted planner is deliberately dumb: it only reacts to the issue kinds
that `detect` reports. It exists to exercise the host, not to claim model
behaviour.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dq_core.grading import Roles, align, business_columns, changed_outside, compare_cells, diff_mask, score
from dq_core.session import AgentSession, HostApprovalBroker
from dq_core.workspace import Workspace

ROW_ID = "_rid"


@dataclass
class Step:
    step_id: str
    op: str
    params: dict[str, Any]
    evidence_ids: list[str]
    columns: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "op": self.op,
            "params": self.params,
            "scope": {"kind": "all"},
            "evidence_ids": self.evidence_ids,
            "preconditions": [{"kind": "column_exists", "column": column} for column in self.columns],
        }


def _parse_rate(frame: pd.DataFrame, column: str) -> float:
    values = frame[column].dropna().astype(str)
    values = values[values.str.strip() != ""]
    if len(values) == 0:
        return 1.0
    return float(pd.to_numeric(values, errors="coerce").notna().mean())


def build_plan(frame: pd.DataFrame, detected: dict[str, Any]) -> dict[str, Any]:
    """Turn detect issues into a plan. No knowledge of the clean table."""

    evidence = detected["evidence_ids"]
    issues = detected["issues"]
    parse_failures = [issue["column"] for issue in issues if issue["issue"] == "unparsable_numeric_text"]
    missing = [issue["column"] for issue in issues if issue["issue"] == "missing_or_empty"]
    median_columns = [column for column in missing if _parse_rate(frame, column) >= 0.99]
    mode_columns = [column for column in missing if column not in median_columns]
    variant_issues = [issue for issue in issues if issue["issue"] == "case_variant_categories"]

    steps: list[Step] = []
    counter = 1

    def add(op: str, params: dict[str, Any], evidence_ids: list[str], columns: list[str]) -> None:
        nonlocal counter
        steps.append(Step(f"s{counter}", op, params, evidence_ids, columns))
        counter += 1

    if parse_failures:
        add("extract_number", {"columns": parse_failures}, [evidence["format"]], parse_failures)
    if median_columns:
        add("impute", {"columns": median_columns, "method": "median"}, [evidence["missingness"]], median_columns)
    if mode_columns:
        add("impute", {"columns": mode_columns, "method": "mode"}, [evidence["missingness"]], mode_columns)
    for issue in variant_issues:
        column = issue["column"]
        counts = frame[column].astype(str).value_counts()
        mapping: dict[str, str] = {}
        for variants in issue["groups"].values():
            ranked = sorted(variants, key=lambda value: (-int(counts.get(value, 0)), value))
            for variant in ranked[1:]:
                mapping[variant] = ranked[0]
        if mapping:
            add("map_categories", {"column": column, "mapping": mapping}, [issue["evidence_id"]], [column])

    return {
        "plan_version": 1,
        "base_version": None,
        "steps": [step.as_dict() for step in steps],
        "cannot_express": None,
        "uncertain": None,
    }


def run_agent(dirty_csv: Path, workdir: Path) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    workspace = Workspace.create(workdir, dirty_csv)
    session = AgentSession(workspace, autonomy="review")
    detected = session.detect()
    frame = pd.read_csv(dirty_csv, dtype=str, keep_default_na=False)
    plan = build_plan(frame, detected)
    plan["base_version"] = workspace.current_head()
    proposal = session.propose_plan(plan)
    token = HostApprovalBroker(workspace).approve(session._proposal(proposal["proposal_id"]))
    committed = session.commit_plan(proposal["proposal_id"], token)
    state = workspace.load_version(workspace.current_head())
    return state.frame.copy(deep=True), detected, {"plan": plan, "commit": committed}


def step_written_columns(step: dict[str, Any]) -> list[str]:
    params = step.get("params", {})
    if "columns" in params:
        return list(params["columns"])
    if "column" in params:
        return [params["column"]]
    if step.get("op") == "add_flag":
        return [params["name"]]
    return []


def allowed_mask(frame: pd.DataFrame, plan: dict[str, Any], roles: Roles) -> np.ndarray:
    """Cells a plan may touch.  This bench only accepts scope=all; predicate
    scope is covered by the dedicated A1 test so the two checks cannot hide
    each other's bugs."""

    columns = business_columns(frame)
    allowed = np.zeros((len(frame), len(columns)), dtype=bool)
    for step in plan["steps"]:
        scope = step.get("scope", {"kind": "all"})
        if scope.get("kind") != "all":
            raise ValueError("bench_p1a only supports scope=all")
        for column in step_written_columns(step):
            if column in columns:
                allowed[:, columns.index(column)] = True
    return allowed


def grade_case(clean: pd.DataFrame, dirty: pd.DataFrame, result: pd.DataFrame, roles: Roles, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    mask = diff_mask(clean, dirty, roles)
    changed = compare_cells(dirty, result, roles, business_columns(dirty))
    targeted = int(changed.sum())
    hit = int((changed & mask).sum())
    a1 = {
        "changed_cells": targeted,
        "removed_rows": 0,
        "extra_rows": 0,
        "allowed_cells": None,
        "changed_inside": None,
        "outside": None,
    }
    if plan is not None:
        allowed = allowed_mask(dirty, plan, roles)
        outside = changed_outside(dirty, result, allowed, roles)
        aligned = align(dirty, result)
        a1.update({
            "removed_rows": len(aligned.removed_rids),
            "extra_rows": len(aligned.extra_rids),
            "allowed_cells": int(allowed.sum()),
            "changed_inside": int((changed & allowed).sum()),
            "outside": outside,
        })
    return {
        "mask_cells": int(mask.sum()),
        "mask_share": round(float(mask.mean()), 6),
        "cells": int(mask.size),
        "targeting": {
            "changed_cells": targeted,
            "hit_mask_cells": hit,
            "precision": round(hit / targeted, 6) if targeted else None,
            "recall": round(hit / int(mask.sum()), 6) if int(mask.sum()) else None,
        },
        "a1": a1,
        "do_nothing": score(clean, dirty, dirty, roles),
        "oracle": score(clean, dirty, clean, roles),
        "agent": score(clean, dirty, result, roles),
    }


def load_csv(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    frame.insert(0, ROW_ID, pd.Series(range(1, len(frame) + 1), dtype="int64"))
    return frame


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", required=True, type=Path)
    parser.add_argument("--dirty", required=True, type=Path)
    parser.add_argument("--roles", required=True, type=Path, help="JSON with numeric/categorical/label")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--export", type=Path, default=None, help="write the cleaned table here")
    args = parser.parse_args(argv)

    roles = Roles.from_mapping(json.loads(args.roles.read_text(encoding="utf-8")))
    clean = load_csv(args.clean)
    dirty = load_csv(args.dirty)
    with tempfile.TemporaryDirectory(dir=".tmp") as tmp:
        result, detected, committed = run_agent(args.dirty, Path(tmp) / "workspace")
    report = grade_case(clean, dirty, result, roles)
    report["detect"] = {
        "issues": detected["issues"],
        "evidence_ids": detected["evidence_ids"],
    }
    report["plan"] = committed.get("steps", committed)
    text = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    if args.export:
        result.to_csv(args.export, index=False)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())