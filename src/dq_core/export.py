from __future__ import annotations

import csv
import getpass
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd

from .contracts import ENGINE_VERSION, OPSET_VERSION
from .errors import DQError, fail
from .patch import PATCH_FILE, read_patch
from .session import AgentSession
from .table import canonical_cell, from_csv, table_hash
from .util import atomic_write_json, canonical_json, sha256_file, sha256_json, utc_now_iso
from .workspace import Workspace


EXPORT_KIND = "transport"
CERTIFICATION = "none"
WAIVABLE_CHECKS = frozenset({"VERIFY_MISSING", "VERIFY_FAILED", "UNRESOLVED_FINDINGS"})
CHECK_STATUSES = frozenset({"pass", "fail", "waived", "not_checked"})
FINGERPRINT_LENGTH = 12
MIN_WAIVER_REASON = 8
MAX_WAIVER_REASON = 500


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _operator() -> str:
    try:
        return getpass.getuser() or "human"
    except (KeyError, OSError):
        return "human"


def _fingerprint(payload: dict[str, Any]) -> str:
    return sha256_json(payload)[:FINGERPRINT_LENGTH]


def _csv_cell(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    rendered = canonical_cell(value)
    return "" if rendered is None else rendered


def _normalized_cell(value: Any) -> str:
    # CSV cannot distinguish a null from an empty string. Normalize both for
    # round-trip and column-hash comparisons, and say so in the report.
    if value is None or pd.isna(value):
        return ""
    rendered = canonical_cell(value)
    return "" if rendered is None else rendered


def _content_sha256(frame: pd.DataFrame, columns: list[str]) -> str:
    digest = hashlib.sha256()
    digest.update(canonical_json(columns).encode("utf-8"))
    for row in frame[columns].itertuples(index=False, name=None):
        digest.update(canonical_json([_normalized_cell(value) for value in row]).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _column_sha256(series: pd.Series) -> str:
    digest = hashlib.sha256()
    for value in series.tolist():
        digest.update(canonical_json(_normalized_cell(value)).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _check(
    code: str,
    status: str,
    basis: str,
    *,
    detail: dict[str, Any] | None = None,
    fingerprint: str | None = None,
    waivable: bool = False,
) -> dict[str, Any]:
    if status not in CHECK_STATUSES:
        raise ValueError(f"unknown check status: {status}")
    item: dict[str, Any] = {
        "code": code,
        "status": status,
        "basis": basis,
        "waivable": waivable,
    }
    if detail is not None:
        item["detail"] = detail
    if fingerprint is not None:
        item["fingerprint"] = fingerprint
    return item


def _parse_waivers(values: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw in values:
        if not isinstance(raw, str) or raw.count(":") != 1:
            fail("invalid_waiver", "each --waive value must be CHECK_CODE:fingerprint", value=str(raw)[:120])
        code, fingerprint = raw.split(":", 1)
        code = code.strip().upper()
        fingerprint = fingerprint.strip().lower()
        if code not in WAIVABLE_CHECKS:
            fail(
                "invalid_waiver",
                "this check cannot be waived",
                check=code,
                waivable=sorted(WAIVABLE_CHECKS),
            )
        if len(fingerprint) != FINGERPRINT_LENGTH or any(character not in "0123456789abcdef" for character in fingerprint):
            fail("invalid_waiver", "waiver fingerprint must be 12 lowercase hex characters", check=code)
        if code in parsed:
            fail("invalid_waiver", "the same check was waived more than once", check=code)
        parsed[code] = fingerprint
    return parsed


def _resolved_path(value: str | Path, label: str, workspace: Workspace) -> Path:
    path = Path(value).expanduser().resolve()
    if _is_within(path, workspace.root):
        fail(
            "export_path_inside_workspace",
            f"{label} must be outside the workspace; the workspace holds private safety state",
            path=str(path),
            workspace=str(workspace.root),
        )
    return path


def _proposal_status(workspace: Workspace, proposal: dict[str, Any], head: str) -> tuple[str, str | None]:
    proposal_id = proposal.get("proposal_id")
    if not isinstance(proposal_id, str) or not proposal_id:
        return "unknown", "proposal_id is missing"
    base = proposal.get("base_version")
    committed = proposal.get("committed_version")
    if committed is not None:
        if not isinstance(committed, str):
            return "unknown", "committed_version is not a string"
        try:
            if workspace.is_ancestor(committed, head):
                return "committed", None
            return "rolled_back", None
        except DQError as error:
            return "unknown", f"committed_version is not a known version: {error.code}"
    if not isinstance(base, str):
        return "unknown", "base_version is missing"
    try:
        if base == head:
            if proposal.get("input_sha256") != workspace.source_sha256():
                return "unknown", "proposal input hash differs from the current raw input"
            return "open", None
        if workspace.is_ancestor(base, head):
            return "stale", None
        return "unknown", "base_version is not an ancestor of HEAD"
    except DQError as error:
        return "unknown", f"base_version is not a known version: {error.code}"


def _scan_proposals(workspace: Workspace, head: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {
        "open": [],
        "stale": [],
        "committed": [],
        "rolled_back": [],
        "unknown": [],
    }
    proposals_dir = workspace.root / "runs"
    seen: dict[str, dict[str, Any]] = {}
    for path in sorted(proposals_dir.glob("*/proposals/*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            groups["unknown"].append({
                "run_id": path.parent.parent.name,
                "path": str(path),
                "reason": f"cannot read proposal: {type(error).__name__}",
            })
            continue
        if not isinstance(proposal, dict):
            groups["unknown"].append({
                "run_id": path.parent.parent.name,
                "path": str(path),
                "reason": "proposal is not an object",
            })
            continue
        proposal_id = proposal.get("proposal_id")
        if isinstance(proposal_id, str) and proposal_id in seen:
            if seen[proposal_id] != proposal:
                groups["unknown"].append({
                    "proposal_id": proposal_id,
                    "run_id": path.parent.parent.name,
                    "path": str(path),
                    "reason": "two different proposals share one identifier",
                })
            continue
        status, reason = _proposal_status(workspace, proposal, head)
        summary = {
            "proposal_id": proposal_id,
            "run_id": path.parent.parent.name,
            "base_version": proposal.get("base_version"),
            "committed_version": proposal.get("committed_version"),
            "risk": proposal.get("risk"),
            "plan_hash": proposal.get("plan_hash"),
        }
        if reason:
            summary["reason"] = reason
        groups[status].append(summary)
        if isinstance(proposal_id, str):
            seen[proposal_id] = proposal
    for values in groups.values():
        values.sort(key=lambda item: (str(item.get("proposal_id")), str(item.get("run_id"))))
    return groups


def _verify_summary(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "seq": record.get("seq"),
            "at": record.get("at"),
            "ok": record.get("ok"),
            "assertion_count": record.get("assertion_count"),
            "failed_count": record.get("failed_count"),
            "assertions_sha256": record.get("assertions_sha256"),
            "data_sha256": record.get("data_sha256"),
            "run_id": record.get("run_id"),
        }
        for record in records
    ]


def _commit_chain(workspace: Workspace, head: str, base_version: str, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_plan = {
        (proposal.get("plan_hash"), proposal.get("base_version"), proposal.get("committed_version")): proposal
        for proposal in proposals
        if proposal.get("plan_hash")
    }
    chain: list[dict[str, Any]] = []
    current: str | None = head
    seen: set[str] = set()
    while current is not None and current != base_version:
        if current in seen:
            fail("export_blocked", "version chain contains a cycle", version=current)
        seen.add(current)
        manifest = workspace.manifest(current)
        parent = manifest.get("parent_version")
        proposal = by_plan.get((manifest.get("plan_hash"), parent, current))
        item: dict[str, Any] = {
            "version": current,
            "parent_version": parent,
            "plan_hash": manifest.get("plan_hash"),
            "data_sha256": manifest.get("data_sha256"),
            "row_count": manifest.get("row_count"),
            "proposal_id": proposal.get("proposal_id") if proposal else None,
        }
        if proposal is not None:
            plan = proposal.get("plan") if isinstance(proposal.get("plan"), dict) else {}
            steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
            item["steps"] = [
                {
                    "step_id": step.get("step_id"),
                    "op": step.get("op"),
                    "change_class": step.get("change_class"),
                    "scope": step.get("scope"),
                    "params": step.get("params"),
                    "evidence_ids": step.get("evidence_ids"),
                }
                for step in steps
                if isinstance(step, dict)
            ]
            item["plan_source"] = "model_proposed_and_host_validated"
        chain.append(item)
        current = parent
    if current != base_version:
        fail("export_blocked", "HEAD is not descended from the workspace base version", head=head, base=base_version)
    chain.reverse()
    return chain


def _approval_history(workspace: Workspace, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    wanted = {
        proposal.get("proposal_id")
        for proposal in proposals
        if isinstance(proposal.get("proposal_id"), str) and proposal.get("committed_version")
    }
    if not wanted:
        return []
    records = []
    for path in sorted((workspace.root / ".state" / "approvals").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("proposal_id") not in wanted:
            continue
        records.append({
            "proposal_id": record.get("proposal_id"),
            "approver": record.get("approver"),
            "approved_at": record.get("approved_at"),
            "used": record.get("used"),
            "used_at": record.get("used_at"),
            "preview_hash": record.get("preview_hash"),
        })
    records.sort(key=lambda item: (str(item.get("proposal_id")), str(item.get("approved_at"))))
    return records


def _write_csv(path: Path, frame: pd.DataFrame, columns: list[str]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
            writer.writerow(columns)
            for row in frame[columns].itertuples(index=False, name=None):
                writer.writerow([_csv_cell(value) for value in row])
            handle.flush()
            os.fsync(handle.fileno())
        csv_sha256 = sha256_file(temp_path)
        byte_count = temp_path.stat().st_size
        parsed = from_csv(temp_path)
        parsed_columns = [column for column in parsed.columns if column != "_rid"]
        if parsed_columns != columns:
            fail("export_roundtrip_failed", "CSV header does not match the exported columns")
        if len(parsed.frame) != len(frame):
            fail("export_roundtrip_failed", "CSV row count changed during the round trip")
        for column in columns:
            left = frame[column].tolist()
            right = parsed.frame[column].tolist()
            if len(left) != len(right):
                fail("export_roundtrip_failed", "CSV column length changed during the round trip", column=column)
            for index, (before, after) in enumerate(zip(left, right, strict=True), start=1):
                if _normalized_cell(before) != _normalized_cell(after):
                    fail(
                        "export_roundtrip_failed",
                        "CSV round trip changed a cell",
                        column=column,
                        row=index,
                        before=_normalized_cell(before),
                        after=_normalized_cell(after),
                    )
        if path.exists():
            fail("output_exists", "output file already exists", path=str(path))
        os.replace(temp_path, path)
        return {
            "csv_sha256": csv_sha256,
            "bytes": byte_count,
            "roundtrip_ok": True,
        }
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def export_dataset(
    workspace: Workspace,
    output: str | Path,
    *,
    report: str | Path | None = None,
    waivers: list[str] | None = None,
    waiver_reason: str | None = None,
) -> dict[str, Any]:
    output_path = _resolved_path(output, "output", workspace)
    report_value = Path(report) if report is not None else output_path.parent / "report.json"
    report_path = _resolved_path(report_value, "report", workspace)
    if output_path == report_path:
        fail("invalid_export_path", "output and report must be different files")
    if output_path.exists():
        fail("output_exists", "output file already exists", path=str(output_path))
    if report_path.exists():
        fail("report_exists", "report file already exists", path=str(report_path))
    if output_path.is_dir() or report_path.is_dir():
        fail("invalid_export_path", "output and report must be files, not directories")

    waiver_values = list(waivers or [])
    requested_waivers = _parse_waivers(waiver_values)
    if requested_waivers:
        if not isinstance(waiver_reason, str) or len(waiver_reason.strip()) < MIN_WAIVER_REASON:
            fail(
                "invalid_waiver",
                f"--waiver-reason must contain at least {MIN_WAIVER_REASON} non-space characters",
            )
        if len(waiver_reason) > MAX_WAIVER_REASON:
            fail("invalid_waiver", f"--waiver-reason must be at most {MAX_WAIVER_REASON} characters")
    elif waiver_reason is not None:
        fail("invalid_waiver", "--waiver-reason is only valid together with --waive")

    head = workspace.current_head()
    manifest = workspace.manifest(head)
    state = workspace.load_version(head)
    frame = state.frame
    recomputed_data_sha256 = table_hash(frame)
    source_sha256 = workspace.source_sha256()
    base_version = str(workspace.meta().get("base_version"))
    checks: list[dict[str, Any]] = []

    columns = [column for column in frame.columns if column != "_rid"]
    manifest_columns = [column for column in manifest.get("columns", []) if column != "_rid"]
    checks.append(_check(
        "DATA_INTEGRITY",
        "pass" if recomputed_data_sha256 == manifest.get("data_sha256") else "fail",
        "host recomputed the table hash from the version store and compared it with manifest.json",
        detail={
            "manifest_data_sha256": manifest.get("data_sha256"),
            "recomputed_data_sha256": recomputed_data_sha256,
            "manifest_row_count": manifest.get("row_count"),
            "actual_row_count": len(frame),
        },
    ))
    checks.append(_check(
        "COLUMN_SET",
        "pass" if columns == manifest_columns else "fail",
        "exported columns are compared with the manifest column list",
        detail={"manifest_columns": manifest_columns, "actual_columns": columns},
    ))
    rid_ok = "_rid" in frame.columns and frame["_rid"].notna().all() and not frame["_rid"].duplicated().any()
    checks.append(_check(
        "INTERNAL_RID",
        "pass" if rid_ok else "fail",
        "internal _rid must be present, non-null, and unique; it is not exported",
        detail={"present": "_rid" in frame.columns, "exported": False},
    ))

    patch_meta = manifest.get("patch")
    patch_detail: dict[str, Any] = {"present": bool(patch_meta)}
    if patch_meta:
        try:
            patch_artifact = read_patch(workspace.version_dir(head) / PATCH_FILE)
            patch_ok = patch_artifact.sha256 == patch_meta.get("sha256") and patch_artifact.cell_count == patch_meta.get("cell_count")
            patch_detail.update({
                "sha256": patch_artifact.sha256,
                "cell_count": patch_artifact.cell_count,
                "steps": patch_artifact.header.get("steps"),
                "verified": patch_ok,
            })
            checks.append(_check(
                "PATCH_INTEGRITY",
                "pass" if patch_ok else "fail",
                "the host re-read the version patch and compared its logical hash and cell count with the manifest",
                detail=patch_detail,
            ))
        except DQError as error:
            patch_detail.update({"verified": False, "error": error.payload()})
            checks.append(_check(
                "PATCH_INTEGRITY",
                "fail",
                "the version patch cannot be read or does not match the manifest",
                detail=patch_detail,
            ))
    else:
        patch_detail.update({
            "verified": False,
            "reason": "this version has no patch artifact (base version or pre-patch version)",
        })
        checks.append(_check(
            "PATCH_INTEGRITY",
            "not_checked",
            "no patch artifact is attached to this version",
            detail=patch_detail,
        ))

    proposal_groups = _scan_proposals(workspace, head)
    open_or_unknown = proposal_groups["open"] + proposal_groups["unknown"]
    checks.append(_check(
        "PROPOSALS",
        "fail" if open_or_unknown else "pass",
        "a proposal based on HEAD and not committed is an undecided change; unreadable proposals fail closed",
        detail=proposal_groups,
        fingerprint=_fingerprint({
            "code": "PROPOSALS",
            "version": head,
            "proposals": open_or_unknown,
        }) if open_or_unknown else None,
    ))

    verify_records = [
        record
        for record in workspace.verify_records(head)
        if record.get("data_sha256") == recomputed_data_sha256
    ]
    verify_records.sort(key=lambda record: int(record.get("seq", 0)))
    verify_payload = _verify_summary(verify_records)
    if not verify_records:
        checks.append(_check(
            "VERIFY_MISSING",
            "fail",
            "export requires a verify record bound to this exact version and data hash",
            detail={"version": head, "data_sha256": recomputed_data_sha256},
            fingerprint=_fingerprint({"code": "VERIFY_MISSING", "version": head, "data_sha256": recomputed_data_sha256}),
            waivable=True,
        ))
        latest_verify = None
    else:
        latest_verify = verify_records[-1]
        if latest_verify.get("ok") is True:
            checks.append(_check(
                "VERIFY",
                "pass",
                "the latest verify record for this exact version and data hash passed",
                detail={"latest": verify_payload[-1], "failure_count": sum(1 for item in verify_records if item.get("ok") is not True)},
            ))
        else:
            checks.append(_check(
                "VERIFY_FAILED",
                "fail",
                "the latest verify record for this exact version and data hash failed",
                detail={"latest": verify_payload[-1], "failure_count": sum(1 for item in verify_records if item.get("ok") is not True)},
                fingerprint=_fingerprint({
                    "code": "VERIFY_FAILED",
                    "version": head,
                    "data_sha256": recomputed_data_sha256,
                    "seq": latest_verify.get("seq"),
                    "assertions_sha256": latest_verify.get("assertions_sha256"),
                }),
                waivable=True,
            ))

    try:
        detected = AgentSession(workspace, autonomy="review", run_id="run_export_gate", persist_run=True).detect()
    except DQError as error:
        fail("export_detect_failed", "the host-side detection pass failed", error=error.payload())
    issues = detected.get("issues", [])
    unresolved = [
        issue
        for issue in issues
        if issue.get("disposition") != "informational"
    ]
    issue_counts: dict[str, int] = {}
    for issue in issues:
        kind = str(issue.get("issue"))
        issue_counts[kind] = issue_counts.get(kind, 0) + 1
    blocking_payload = [
        {
            "issue": issue.get("issue"),
            "column": issue.get("column"),
            "count": issue.get("count"),
            "reasons": issue.get("reasons"),
        }
        for issue in unresolved
    ]
    checks.append(_check(
        "UNRESOLVED_FINDINGS",
        "fail" if unresolved else "pass",
        "the host reran detection on this version; only findings the detector cannot decide block export",
        detail={
            "detection_scope": detected.get("detection_scope"),
            "issue_counts": dict(sorted(issue_counts.items())),
            "unresolved": blocking_payload,
        },
        fingerprint=_fingerprint({
            "code": "UNRESOLVED_FINDINGS",
            "version": head,
            "data_sha256": recomputed_data_sha256,
            "issues": blocking_payload,
        }) if unresolved else None,
        waivable=bool(unresolved),
    ))

    checks.extend([
        _check("ROLE_LABEL", "not_checked", "no role metadata is present, so the label column cannot be identified without guessing"),
        _check("ROLE_PROTECTED", "not_checked", "no role metadata is present, so protected columns cannot be identified without guessing"),
        _check("TYPE_NUMERIC", "not_checked", "no role metadata is present; see the per-column hashes for manual review"),
        _check("TYPE_CATEGORICAL", "not_checked", "no role metadata is present; see the per-column hashes for manual review"),
        _check("RID_MAPPING", "not_checked", "the internal _rid is not exported and no external row-id mapping exists"),
    ])

    waived: list[dict[str, Any]] = []
    used_waivers: set[str] = set()
    blocking: list[dict[str, Any]] = []
    for check in checks:
        if check["status"] != "fail":
            continue
        code = check["code"]
        if check["waivable"] and code in requested_waivers:
            expected = check.get("fingerprint")
            if requested_waivers[code] == expected:
                check["status"] = "waived"
                used_waivers.add(code)
                waived.append({
                    "check": code,
                    "fingerprint": expected,
                    "reason": waiver_reason,
                    "operator": _operator(),
                    "human_asserted": True,
                    "waived_at": utc_now_iso(),
                })
                continue
        blocking.append(check)

    unused = sorted(set(requested_waivers) - used_waivers)
    if unused:
        fail(
            "waiver_unused",
            "a waiver was supplied for a check that did not currently fail, or its fingerprint did not match",
            unused=unused,
            checks=[{key: check.get(key) for key in ("code", "status", "fingerprint")} for check in checks if check.get("fingerprint")],
        )
    if blocking:
        fail(
            "export_blocked",
            "the export gate refused to write a dataset",
            version=head,
            checks=blocking,
            guidance="fix the named checks, then rerun export; a waivable check needs --waive CODE:fingerprint together with --waiver-reason",
        )

    input_state = workspace.load_version(base_version)
    input_columns = [column for column in input_state.frame.columns if column != "_rid"]
    column_hashes: dict[str, dict[str, Any]] = {}
    for column in sorted(set(input_columns) | set(columns)):
        before = _column_sha256(input_state.frame[column]) if column in input_state.frame.columns else None
        after = _column_sha256(frame[column]) if column in frame.columns else None
        column_hashes[column] = {"input": before, "export": after, "changed": before != after}

    content_sha256 = _content_sha256(frame, columns)
    write_result = _write_csv(output_path, frame, columns)
    csv_sha256 = write_result["csv_sha256"]
    checks.append(_check(
        "EXPORT_ROUNDTRIP",
        "pass",
        "the emitted CSV was parsed back and every cell was compared with the version store",
        detail={
            "csv_sha256": csv_sha256,
            "bytes": write_result["bytes"],
            "row_count": len(frame),
            "column_count": len(columns),
            "content_sha256": content_sha256,
            "nulls_as_empty_cells": True,
        },
    ))
    exported_at = utc_now_iso()
    commits = _commit_chain(workspace, head, base_version, proposal_groups["committed"] + proposal_groups["rolled_back"] + proposal_groups["stale"])
    report_payload = {
        "report_schema_version": 1,
        "export_kind": EXPORT_KIND,
        "certification": CERTIFICATION,
        "export_id": "exp_" + sha256_json({
            "version": head,
            "data_sha256": recomputed_data_sha256,
            "csv_sha256": csv_sha256,
            "exported_at": exported_at,
        })[:24],
        "exported_at": exported_at,
        "operator": _operator(),
        "dataset_id": workspace.dataset_id(),
        "version_id": head,
        "base_version": base_version,
        "engine_version": ENGINE_VERSION,
        "opset_version": OPSET_VERSION,
        "source_sha256": source_sha256,
        "manifest": {
            "data_sha256": manifest.get("data_sha256"),
            "row_count": manifest.get("row_count"),
            "columns": manifest_columns,
            "plan_hash": manifest.get("plan_hash"),
        },
        "export": {
            "path": str(output_path),
            "csv_sha256": csv_sha256,
            "bytes": write_result["bytes"],
            "row_count": len(frame),
            "columns": columns,
            "content_sha256": content_sha256,
            "nulls_as_empty_cells": True,
        },
        "roundtrip": {
            "ok": True,
            "content_sha256": content_sha256,
            "csv_sha256": csv_sha256,
        },
        "columns": {
            "input": input_columns,
            "export": columns,
            "added": sorted(set(columns) - set(input_columns)),
            "removed": sorted(set(input_columns) - set(columns)),
            "hashes": column_hashes,
        },
        "checks": checks,
        "verify": {
            "version": head,
            "records": verify_payload,
            "latest": verify_payload[-1] if verify_payload else None,
            "failure_count": sum(1 for item in verify_records if item.get("ok") is not True),
        },
        "detect": {
            "run_id": "run_export_gate",
            "detection_scope": detected.get("detection_scope"),
            "issue_counts": dict(sorted(issue_counts.items())),
            "unresolved": blocking_payload,
            "issues": issues[:200],
            "issues_truncated": len(issues) > 200,
        },
        "proposals": proposal_groups,
        "commits": commits,
        "approvals": _approval_history(workspace, proposal_groups["committed"] + proposal_groups["rolled_back"]),
        "waivers": waived,
        "patch": {
            "present": bool(patch_meta),
            "verified": bool(patch_meta) and patch_detail.get("verified") is True,
            "sha256": patch_detail.get("sha256"),
            "cell_count": patch_detail.get("cell_count"),
            "steps": patch_detail.get("steps"),
            "location": f"store/versions/{head}/{PATCH_FILE}" if patch_meta else None,
            "note": "the per-version patch is kept in the workspace version store; export does not copy it",
        },
        "absent": {
            "cleaned.columns.json": "not emitted: no label/protected/numeric/categorical role metadata is available",
            **({} if patch_meta else {"patch.parquet": "not emitted: this version has no patch artifact"}),
        },
        "limitations": [
            "This is a transport export, not a certified clean dataset.",
            "No role metadata is present, so role-dependent checks were not performed and are marked not_checked.",
            "The internal _rid is not exported and no external row-id mapping exists.",
            "CSV represents both null and empty string as an empty cell.",
            "A passing verify only satisfies the assertions supplied to it; it is not a cleanliness certificate.",
            "Detection covers only the issue kinds and rules listed in detect.detection_scope; absence of a finding is not cleanliness.",
            "The patch artifact is an audit and replay aid; it is not a certification that the table is clean.",
        ],
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        fail("report_exists", "report file already exists", path=str(report_path))
    atomic_write_json(report_path, report_payload)
    return {
        "ok": True,
        "export_kind": EXPORT_KIND,
        "certification": CERTIFICATION,
        "path": str(output_path),
        "report_path": str(report_path),
        "version": head,
        "dataset_id": workspace.dataset_id(),
        "row_count": len(frame),
        "columns": columns,
        "csv_sha256": csv_sha256,
        "data_sha256": recomputed_data_sha256,
        "checks": checks,
        "waivers": waived,
        "limitations": report_payload["limitations"],
    }
