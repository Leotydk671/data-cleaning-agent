from __future__ import annotations

from typing import Any

from .errors import fail
from .patch import cell_hash


WRITE_OPS = frozenset({"set_cell", "fill_constant"})
DECISION_KINDS = frozenset({"domain_bound", "approve_modify"})


def candidate_cells(records: dict[str, dict[str, Any]]) -> tuple[set[tuple[str, int]], dict[str, dict[str, Any]]]:
    cells: set[tuple[str, int]] = set()
    bounds: dict[str, dict[str, Any]] = {}
    for record in records.values():
        if record.get("kind") != "outlier_candidate_set":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        columns = payload.get("columns")
        if not isinstance(columns, list):
            continue
        for column in columns:
            if not isinstance(column, dict) or column.get("status") != "candidates":
                continue
            name = column.get("column")
            if not isinstance(name, str):
                continue
            bounds[name] = {
                "flag_lower": column.get("flag_lower"),
                "flag_upper": column.get("flag_upper"),
            }
            for rid in column.get("candidate_rids", []):
                if isinstance(rid, int) and not isinstance(rid, bool):
                    cells.add((name, rid))
    return cells, bounds


def _decision_records(step: dict[str, Any], records: dict[str, dict[str, Any]], head: str, input_hash: str) -> list[dict[str, Any]]:
    found = []
    for evidence_id in step.get("evidence_ids", []):
        record = records.get(evidence_id)
        if not isinstance(record, dict) or record.get("kind") != "user_decision":
            continue
        if record.get("base_version") != head or record.get("input_sha256") != input_hash:
            continue
        payload = record.get("payload")
        if isinstance(payload, dict) and payload.get("kind") in DECISION_KINDS:
            found.append({"evidence_id": evidence_id, **payload})
    return found


def _allowed_hashes(decision: dict[str, Any], dtype: str) -> set[str]:
    if decision.get("kind") == "domain_bound":
        values = [decision[key] for key in ("lower", "upper") if key in decision]
    else:
        values = [decision.get("replacement")] if "replacement" in decision else []
    return {cell_hash(value, dtype) for value in values}


def _detector_hashes(bounds: dict[str, Any], dtype: str) -> set[str]:
    return {
        cell_hash(bounds[key], dtype)
        for key in ("flag_lower", "flag_upper")
        if bounds.get(key) is not None
    }


def evaluate_outlier_writes(
    rows: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    cells: set[tuple[str, int]],
    bounds: dict[str, dict[str, Any]],
    head: str,
    input_hash: str,
) -> dict[str, Any] | None:
    """Reject writes that overwrite a statistical candidate without a matching user decision.

    The check uses the host-computed patch rows, never the model's description.
    One overlapping cell is enough; splitting a change into smaller steps does
    not bypass the gate.
    """

    step_by_id = {str(step["step_id"]): step for step in steps}
    overlaps: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("op") not in WRITE_OPS:
            continue
        key = (str(row.get("column")), int(row.get("rid")))
        if key not in cells:
            continue
        overlaps.setdefault(str(row.get("step_id")), []).append(row)
    if not overlaps:
        return None

    authorized_cells = 0
    authorized_columns: set[str] = set()
    authorized_steps: list[str] = []
    decision_ids: list[str] = []
    domain_bound_decisions = False

    for step_id, overlap in overlaps.items():
        step = step_by_id.get(step_id)
        if step is None:
            fail("outlier_write_unconfirmed", "a changed cell belongs to an unknown step", step_id=step_id)
        column = str(overlap[0].get("column"))
        if any(str(row.get("column")) != column for row in overlap):
            fail("outlier_write_unconfirmed", "one step wrote several columns; split it so each column has its own decision", step_id=step_id)
        decisions = _decision_records(step, records, head, input_hash)
        if not decisions:
            fail(
                "outlier_write_unconfirmed",
                "this step overwrites statistical outlier candidates but cites no user decision",
                step_id=step_id,
                column=column,
                candidate_cells=len(overlap),
                hint="ask_user with a structured option, then cite the returned user_decision evidence id",
            )
        same_column = [decision for decision in decisions if decision.get("column") == column]
        if not same_column:
            fail(
                "decision_mismatch",
                "the cited user decision is for a different column",
                step_id=step_id,
                column=column,
                cited_columns=sorted({str(decision.get("column")) for decision in decisions}),
            )

        failures: list[str] = []
        chosen: dict[str, Any] | None = None
        for decision in same_column:
            allowed = _allowed_hashes(decision, str(overlap[0].get("dtype")))
            detector = _detector_hashes(bounds.get(column, {}), str(overlap[0].get("dtype")))
            ok = True
            for row in overlap:
                after_hash = str(row.get("after_hash"))
                if after_hash in allowed:
                    continue
                if after_hash in detector:
                    failures.append("stat_bound_as_domain")
                else:
                    failures.append("decision_mismatch")
                ok = False
                break
            if ok:
                chosen = decision
                break
        if chosen is None:
            code = "stat_bound_as_domain" if "stat_bound_as_domain" in failures else "decision_mismatch"
            if code == "stat_bound_as_domain":
                fail(
                    code,
                    "the write value is a statistical flag boundary, not a user-confirmed domain value",
                    step_id=step_id,
                    column=column,
                    candidate_cells=len(overlap),
                )
            fail(
                code,
                "the cited user decision does not authorize the values written to candidates",
                step_id=step_id,
                column=column,
                candidate_cells=len(overlap),
                cited_kinds=sorted({str(decision.get("kind")) for decision in same_column}),
            )

        authorized_cells += len(overlap)
        authorized_columns.add(column)
        authorized_steps.append(step_id)
        decision_ids.append(str(chosen["evidence_id"]))
        if chosen.get("kind") == "domain_bound":
            domain_bound_decisions = True

    return {
        "code": "outlier_candidate_overwrite",
        "message": (
            f"{authorized_cells} statistical outlier candidate cell(s) were overwritten under a user decision. "
            "Candidates are not proof of error and the decision is not a domain validation of the whole column."
        ),
        "count": authorized_cells,
        "columns": sorted(authorized_columns),
        "step_ids": sorted(set(authorized_steps)),
        "decision_ids": sorted(set(decision_ids)),
        "is_domain_bound": domain_bound_decisions,
    }