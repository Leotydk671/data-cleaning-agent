from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .approval_view import build_approval_view
from .contracts import EVIDENCE_ID, ENGINE_VERSION, GENERATED_EVIDENCE_KINDS, OPS, OPSET_VERSION, PROPOSAL_ID, PROTOCOL_VERSION, require_exact_keys, validate_plan
from .cell_text import classify_numeric_text, sentinel_key
from .column_contract import audit_column, audit_columns, infer_contract, infer_contracts, sentinel_with_suffix
from .dates import analyze_date_format
from .errors import fail
from .model_view import build_model_view
from .near_duplicate import detect_near_duplicates
from .ops import run_plan, scope_mask, written_columns
from .outlier_guard import candidate_cells, evaluate_outlier_writes
from .outliers import detect_outlier_candidates
from .patch import PATCH_FILE, PatchCapture, read_patch_bytes, write_patch
from .table import DataState, canonical_cell, diff_frames, table_hash, write_parquet
from .util import atomic_write_json, file_lock, read_json, safe_join, safe_text, sha256_file, sha256_json, sha256_text, utc_now, utc_now_iso
from .workspace import Workspace


RISK_RANK = {"R0": 0, "R1": 1, "R2": 2, "R3": 3, "R4": 4, "R5": 5}

DETECTED_ISSUE_KINDS = (
    "missing_or_empty",
    "surrounding_whitespace",
    "leading_zero_identifier",
    "unparsable_numeric_text",
    "ambiguous_numeric_text",
    "case_variant_categories",
    "missing_sentinel_candidate",
    "sentinel_with_suffix",
    "numeric_residual",
    "numeric_format_mixed",
    "duplicate_rows",
    "near_duplicate_rows",
    "near_duplicate_unresolved",
    "outlier_candidates",
)

DETECTOR_LIMITS = (
    "Near-duplicate detection needs unchanged invariant columns and at least two numeric columns sharing one nonzero factor.",
    "Noise-like perturbations, corrupted labels, and near duplicates whose comparable values were later altered are outside this detector pass.",
    "Case-variant category scanning stops at columns with more than 200 distinct values.",
    "MAD outlier candidates are statistical flags, not anomalies, errors, or domain bounds. Absence of candidates is not evidence that a column is clean.",
    "MAD is blind to in-range noise and can miss bimodal data when the median falls in the gap between the modes.",
    "A zero MAD, fewer than 20 finite values, an identifier-like column or a discrete code is reported as not applicable; it is not guessed at.",
    "Absence of an issue means that no covered rule matched; it is not a clean-data certificate.",
)

# Every finding carries a disposition for the export gate. Informational findings
# are facts a human may accept (missing values, duplicates, whitespace). Unresolved
# findings mean the detector itself cannot decide safely, so export must stop.
INFORMATIONAL_ISSUE_KINDS = frozenset({
    "missing_or_empty",
    "surrounding_whitespace",
    "leading_zero_identifier",
    "unparsable_numeric_text",
    "case_variant_categories",
    "missing_sentinel_candidate",
    "sentinel_with_suffix",
    "numeric_format_mixed",
    "duplicate_rows",
    "near_duplicate_rows",
    "outlier_candidates",
})
UNRESOLVED_ISSUE_KINDS = frozenset({
    "numeric_residual",
    "ambiguous_numeric_text",
    "near_duplicate_unresolved",
})


@dataclass(frozen=True)
class Policy:
    autonomy: str = "review"
    approval_ttl_seconds: int = 1800
    max_auto_changed_cells: int = 200
    max_cumulative_changed_cells: int = 2000
    max_cumulative_removed_rows: int = 0
    max_cumulative_removed_columns: int = 0
    protected_columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.autonomy not in {"review", "guarded"}:
            fail("autonomy_unavailable", "this safety core only enables review and guarded", autonomy=self.autonomy)
        for name in self.protected_columns:
            if not isinstance(name, str) or not name:
                fail("invalid_protected_column", "protected column names must be non-empty strings")

    def version(self) -> str:
        return sha256_json({
            "autonomy": self.autonomy,
            "approval_ttl_seconds": self.approval_ttl_seconds,
            "max_auto_changed_cells": self.max_auto_changed_cells,
            "max_cumulative_changed_cells": self.max_cumulative_changed_cells,
            "max_cumulative_removed_rows": self.max_cumulative_removed_rows,
            "max_cumulative_removed_columns": self.max_cumulative_removed_columns,
            "protected_columns": list(self.protected_columns),
            "engine_version": ENGINE_VERSION,
            "opset_version": OPSET_VERSION,
        })


def _blank_text(series: pd.Series) -> pd.Series:
    return series.map(lambda value: isinstance(value, str) and value.strip() == "")


def _manifest_hash(manifest: dict[str, Any]) -> str:
    return sha256_json(manifest)


def _approval_hash(token: str) -> str:
    return sha256_text(token)


class HostApprovalBroker:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.directory = workspace.root / ".state" / "approvals"
        self.directory.mkdir(parents=True, exist_ok=True)

    def _record_path(self, token: str) -> Path:
        return safe_join(self.directory, f"{_approval_hash(token)}.json")

    def summary(self, proposal: dict[str, Any]) -> dict[str, Any]:
        diff_sample = proposal["diff_summary"].get("sample", [])[:20]
        return {
            "proposal_id": proposal["proposal_id"],
            "base_version": proposal["base_version"],
            "input_sha256_prefix": proposal["input_sha256"][:16],
            "policy_version": proposal["policy_version"],
            "risk": proposal["risk"],
            "needs_approval": proposal["needs_approval"],
            "impact": proposal["impact"],
            "steps": proposal["step_summary"],
            "diff_sample": diff_sample,
            "diff_truncated": bool(proposal["diff_summary"].get("truncated", False)),
            "diff_sample_count": len(diff_sample),
            "flags": proposal.get("flags", []),
            "change_inventory": proposal["diff_summary"].get("change_inventory", [])[:200],
            "change_inventory_pairs": proposal["diff_summary"].get("change_inventory_pairs", 0),
            "change_inventory_total": proposal["diff_summary"].get("change_inventory_total", 0),
            "change_inventory_truncated": bool(proposal["diff_summary"].get("change_inventory_truncated", False)),
            "notice": "This summary is generated by dq_core, not by the model. The full diff is in the run preview directory.",
        }

    def _summary_hash(self, proposal: dict[str, Any], preview_artifacts: dict[str, str] | None = None) -> str:
        summary = self.summary(proposal)
        if preview_artifacts is not None:
            summary["preview_artifacts"] = dict(preview_artifacts)
            summary["preview_artifacts_verified"] = True
        return sha256_json(summary)

    def approve(self, proposal: dict[str, Any], approver: str = "user", ttl_seconds: int = 1800, preview_artifacts: dict[str, str] | None = None) -> str:
        if not proposal.get("needs_approval", True):
            fail("approval_not_needed", "proposal does not require approval")
        token = "apr_" + secrets.token_hex(24)
        expires_at = (utc_now() + dt.timedelta(seconds=ttl_seconds)).isoformat()
        record = {
            "token_hash": _approval_hash(token),
            "proposal_id": proposal["proposal_id"],
            "proposal_hash": proposal["proposal_hash"],
            "preview_hash": proposal["preview_hash"],
            "base_version": proposal["base_version"],
            "base_manifest_sha256": proposal["base_manifest_sha256"],
            "input_sha256": proposal["input_sha256"],
            "patch_sha256": proposal["patch_sha256"],
            "policy_version": proposal["policy_version"],
            "engine_version": proposal["engine_version"],
            "opset_version": proposal["opset_version"],
            "approval_summary_sha256": self._summary_hash(proposal, preview_artifacts),
            "approver": approver,
            "approved_at": utc_now_iso(),
            "expires_at": expires_at,
            "used": False,
        }
        if preview_artifacts is not None:
            record["preview_artifacts"] = dict(preview_artifacts)
        atomic_write_json(self._record_path(token), record)
        return token

    def validate(self, token: str, proposal: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(token, str) or not token.startswith("apr_"):
            fail("approval_invalid", "approval token is invalid")
        path = self._record_path(token)
        if not path.exists():
            fail("approval_invalid", "approval token is unknown")
        record = read_json(path)
        checks = {
            "proposal_id": proposal["proposal_id"],
            "proposal_hash": proposal["proposal_hash"],
            "preview_hash": proposal["preview_hash"],
            "base_version": proposal["base_version"],
            "base_manifest_sha256": proposal["base_manifest_sha256"],
            "input_sha256": proposal["input_sha256"],
            "patch_sha256": proposal["patch_sha256"],
            "policy_version": proposal["policy_version"],
            "engine_version": proposal["engine_version"],
            "opset_version": proposal["opset_version"],
        }
        for key, expected in checks.items():
            if record.get(key) != expected:
                fail("approval_stale", "approval does not match the current proposal", field=key)
        recorded_artifacts = record.get("preview_artifacts")
        if not isinstance(recorded_artifacts, dict):
            recorded_artifacts = None
        if record.get("approval_summary_sha256") != self._summary_hash(proposal, recorded_artifacts):
            fail("approval_stale", "approval summary does not match the current proposal")
        if record.get("used"):
            fail("approval_used", "approval token has already been used")
        if dt.datetime.fromisoformat(record["expires_at"]) <= utc_now():
            fail("approval_expired", "approval token has expired")
        return record

    def consume(self, token: str) -> None:
        path = self._record_path(token)
        record = read_json(path)
        record["used"] = True
        record["used_at"] = utc_now_iso()
        atomic_write_json(path, record)


class AgentSession:
    def __init__(self, workspace: Workspace, autonomy: str = "review", run_id: str | None = None, policy: Policy | None = None, persist_run: bool = True):
        self.workspace = workspace
        self.policy = policy or Policy(autonomy=autonomy, protected_columns=tuple(workspace.protected_columns()))
        if self.policy.autonomy != autonomy:
            fail("policy_mismatch", "autonomy and policy disagree")
        self.run_id = run_id or f"run_{utc_now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        self.run_dir = safe_join(workspace.root, f"runs/{self.run_id}")
        if persist_run:
            for relative in ("evidence", "proposals", "previews"):
                (self.run_dir / relative).mkdir(parents=True, exist_ok=True)

    @property
    def ledger(self) -> dict[str, int]:
        totals = {"changed_cells": 0, "removed_rows": 0, "removed_columns": 0, "commits": 0}
        proposals_dir = self.run_dir / "proposals"
        if not proposals_dir.exists():
            return totals
        for path in sorted(proposals_dir.glob("*.json")):
            try:
                proposal = read_json(path)
            except (OSError, ValueError):
                continue
            applied = proposal.get("applied_impact")
            if not isinstance(applied, dict):
                continue
            for key in ("changed_cells", "removed_rows", "removed_columns"):
                value = applied.get(key, 0)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    totals[key] += value
            totals["commits"] += 1
        return totals

    def _head_snapshot(self) -> tuple[str, str, DataState]:
        head = self.workspace.current_head()
        manifest = self.workspace.manifest(head)
        manifest_hash = _manifest_hash(manifest)
        state = self.workspace.load_version(head)
        if self.workspace.current_head() != head:
            fail("version_conflict", "HEAD changed while the snapshot was being read")
        return head, manifest_hash, state

    def _state(self, version: str | None = None) -> DataState:
        return self.workspace.load_version(version or self.workspace.current_head())

    def dataset_view(self, version: str | None = None) -> dict[str, Any]:
        state = self._state(version)
        return {
            "dataset_id": self.workspace.dataset_id(),
            "format": self.workspace.meta()["format"],
            "source_sha256": self.workspace.source_sha256(),
            "row_id": "_rid",
            "columns": [{"name": column, "logical_type": state.schema.get(column, "string")} for column in state.columns if column != "_rid"],
            "readonly": True,
            "oracle_visible": False,
            "untrusted_content": True,
        }

    def inspect(self, columns: list[str] | None = None, limit: int = 5) -> dict[str, Any]:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 50:
            fail("invalid_limit", "limit must be from 1 to 50")
        head, _manifest_hash_value, state = self._head_snapshot()
        selected = state.columns if columns is None else columns
        if not isinstance(selected, list) or any(column not in state.columns for column in selected):
            fail("missing_column", "inspect requested an unknown column")
        frame = state.frame[[column for column in selected if column in state.frame.columns]].head(limit)
        rows = []
        for _, row in frame.iterrows():
            rows.append({column: safe_text(row[column], 160) if not pd.isna(row[column]) else "<null>" for column in frame.columns})
        return {"view": self.dataset_view(head), "version": head, "sample": rows, "untrusted_content": True}

    def _add_evidence(self, kind: str, payload: dict[str, Any], head: str, manifest_hash: str, input_hash: str) -> str:
        content = {
            "kind": kind,
            "payload": payload,
            "base_version": head,
            "base_manifest_sha256": manifest_hash,
            "input_sha256": input_hash,
        }
        evidence_id = "ev_" + sha256_json(content)[:24]
        path = safe_join(self.run_dir, f"evidence/{evidence_id}.json")
        record = {"evidence_id": evidence_id, **content, "created_at": utc_now_iso()}
        if path.exists():
            existing = read_json(path)
            if {key: existing.get(key) for key in ("evidence_id", *content)} != {"evidence_id": evidence_id, **content}:
                fail("evidence_collision", "evidence identifier is already used by different content", evidence_id=evidence_id)
            return evidence_id
        atomic_write_json(path, record)
        return evidence_id

    def _evidence(self, evidence_ids: list[str]) -> dict[str, dict[str, Any]]:
        result = {}
        for evidence_id in evidence_ids:
            if not isinstance(evidence_id, str) or not EVIDENCE_ID.match(evidence_id):
                fail("invalid_evidence", "evidence identifier is invalid", evidence_id=str(evidence_id)[:80])
            path = safe_join(self.run_dir, f"evidence/{evidence_id}.json")
            if not path.exists():
                fail("evidence_not_found", "evidence id is not registered in this run", evidence_id=evidence_id)
            record = read_json(path)
            expected_keys = {"evidence_id", "kind", "payload", "base_version", "base_manifest_sha256", "input_sha256", "created_at"}
            if set(record) != expected_keys:
                fail("evidence_corrupt", "evidence record has an unexpected shape", evidence_id=evidence_id)
            content = {
                "kind": record["kind"],
                "payload": record["payload"],
                "base_version": record["base_version"],
                "base_manifest_sha256": record["base_manifest_sha256"],
                "input_sha256": record["input_sha256"],
            }
            if record.get("evidence_id") != evidence_id or "ev_" + sha256_json(content)[:24] != evidence_id:
                fail("evidence_corrupt", "evidence content does not match its identifier", evidence_id=evidence_id)
            result[evidence_id] = record
        return result

    def _outlier_records(self, head: str, manifest_hash: str, input_hash: str) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        directory = self.run_dir / "evidence"
        if not directory.exists():
            return records
        for path in sorted(directory.glob("ev_*.json")):
            evidence_id = path.stem
            if not EVIDENCE_ID.match(evidence_id):
                continue
            try:
                probe = read_json(path)
            except (OSError, ValueError):
                continue
            if not isinstance(probe, dict) or probe.get("kind") != "outlier_candidate_set":
                continue
            record = self._evidence([evidence_id])[evidence_id]
            if (
                record.get("base_version") == head
                and record.get("base_manifest_sha256") == manifest_hash
                and record.get("input_sha256") == input_hash
            ):
                records[evidence_id] = record
        return records

    def record_user_decision(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            fail("invalid_user_decision", "user decision must be an object")
        allowed = {
            "question_id", "question", "answer_text", "option_index", "option_label",
            "option_effect", "column", "kind", "lower", "upper", "replacement", "source",
        }
        require_exact_keys(payload, allowed, "user decision")
        question_id = payload.get("question_id")
        if not isinstance(question_id, str) or not question_id or len(question_id) > 80:
            fail("invalid_user_decision", "question_id is invalid")
        if payload.get("source") != "user":
            fail("invalid_user_decision", "only a user-selected option can create a decision")
        column = payload.get("column")
        if not isinstance(column, str) or not column:
            fail("invalid_user_decision", "column is required")
        head, manifest_hash, state = self._head_snapshot()
        if column not in state.columns or column == "_rid":
            fail("missing_column", "user decision names an unknown column", column=column)
        kind = payload.get("kind")
        if kind not in {"domain_bound", "approve_modify"}:
            fail("invalid_user_decision", "kind must be domain_bound or approve_modify")
        option_index = payload.get("option_index")
        if not isinstance(option_index, int) or isinstance(option_index, bool) or not 1 <= option_index <= 10:
            fail("invalid_user_decision", "option_index is invalid")

        decision: dict[str, Any] = {
            "question_id": safe_text(question_id, 80),
            "question": safe_text(payload.get("question", ""), 2000),
            "answer_text": safe_text(payload.get("answer_text", ""), 500),
            "option_index": option_index,
            "option_label": safe_text(payload.get("option_label", ""), 120),
            "option_effect": safe_text(payload.get("option_effect", ""), 240),
            "column": column,
            "kind": kind,
            "source": "user",
        }
        if kind == "domain_bound":
            if "replacement" in payload:
                fail("invalid_user_decision", "domain_bound does not take replacement")
            if "lower" not in payload and "upper" not in payload:
                fail("invalid_user_decision", "domain_bound needs a lower or upper value")
            lower = payload.get("lower")
            upper = payload.get("upper")
            for name, value in (("lower", lower), ("upper", upper)):
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
                    fail("invalid_user_decision", f"{name} must be a finite number")
                decision[name] = value
            if "lower" in decision and "upper" in decision and decision["lower"] > decision["upper"]:
                fail("invalid_user_decision", "lower must not exceed upper")
        else:
            if "lower" in payload or "upper" in payload:
                fail("invalid_user_decision", "approve_modify does not take lower or upper")
            if "replacement" not in payload:
                fail("invalid_user_decision", "approve_modify needs a replacement value")
            replacement = payload.get("replacement")
            if isinstance(replacement, float) and not (replacement == replacement and abs(replacement) != float("inf")):
                fail("invalid_user_decision", "replacement must be a finite scalar")
            if replacement is not None and not isinstance(replacement, (str, bool, int, float)):
                fail("invalid_user_decision", "replacement must be a scalar or null")
            decision["replacement"] = replacement

        decision["decision_id"] = "ud_" + sha256_json(decision)[:24]
        evidence_id = self._add_evidence("user_decision", decision, head, manifest_hash, self._input_hash())
        return {"evidence_id": evidence_id, "decision_id": decision["decision_id"], "base_version": head}

    def profile(self, column: str | None = None, keys: list[str] | None = None, date_column: str | None = None, date_format: str | None = None, alternative_format: str | None = None, category_column: str | None = None, sentinels: list[str] | None = None) -> dict[str, Any]:
        head, manifest_hash, state = self._head_snapshot()
        input_hash = self._input_hash()
        frame = state.frame
        for label, value in (("column", column), ("date_column", date_column), ("date_format", date_format), ("alternative_format", alternative_format), ("category_column", category_column)):
            if value is not None and not isinstance(value, str):
                fail("invalid_profile", f"{label} must be a string")
        if column is not None and column not in frame.columns:
            fail("missing_column", "profile requested an unknown column", column=column)
        if keys is not None:
            if not isinstance(keys, list) or not keys or len(keys) > 20 or any(not isinstance(key, str) for key in keys):
                fail("invalid_profile", "keys must be a non-empty string list of at most 20 columns")
        if sentinels is not None:
            if not isinstance(sentinels, list) or not sentinels or len(sentinels) > 100 or any(not isinstance(item, str) or len(item) > 200 for item in sentinels):
                fail("invalid_profile", "sentinels must be a non-empty string list of at most 100 items")
        columns = [column] if column else [name for name in frame.columns if name != "_rid"]
        stats = {}
        for name in columns:
            series = frame[name]
            non_null = series[series.notna()]
            stats[name] = {
                "logical_type": state.schema.get(name, "string"),
                "row_count": int(len(series)),
                "null_count": int(series.isna().sum()),
                "empty_count": int((non_null == "").sum()),
                "distinct_count": int(non_null.astype(str).nunique()),
                "samples": [safe_text(value, 120) for value in non_null.head(8).tolist()],
            }
        evidence_ids: dict[str, str] = {}
        if keys:
            for key in keys:
                if key not in frame.columns:
                    fail("missing_column", "duplicate analysis refers to an unknown column", column=key)
            counts = frame.groupby(keys, dropna=False).size()
            duplicate_groups = int((counts > 1).sum())
            duplicate_rows = int(counts[counts > 1].sum())
            first_keep_removals = int(duplicate_rows - duplicate_groups)
            evidence_ids["duplicates"] = self._add_evidence("duplicate_key_analysis", {
                "keys": keys,
                "row_count": int(len(frame)),
                "duplicate_groups": duplicate_groups,
                "duplicate_rows": duplicate_rows,
                "rows_to_remove_first": first_keep_removals,
                "coverage": 1.0,
            }, head, manifest_hash, input_hash)
        if date_column:
            if date_column not in frame.columns or not date_format:
                fail("invalid_profile", "date analysis needs an existing column and format")
            values = frame[date_column].dropna().astype(str)
            assessment = analyze_date_format(date_format)
            derived = assessment.alternative_format
            if alternative_format is not None:
                if not isinstance(alternative_format, str) or not alternative_format:
                    fail("invalid_profile", "alternative_format must be a non-empty string")
                alternative_assessment = analyze_date_format(alternative_format)
                if derived is not None and alternative_format != derived:
                    fail("invalid_profile", "alternative_format must be the kernel-derived day/month swap", expected=derived)
                origin = "provided"
                issues = tuple(dict.fromkeys((*assessment.issues, *alternative_assessment.issues)))
            elif derived is None:
                alternative_format = None
                origin = "not_applicable"
                issues = assessment.issues
            else:
                alternative_format = derived
                origin = "kernel_derived"
                issues = assessment.issues
            parsed_count = 0
            ambiguous_count = 0
            primary_only_count = 0
            alternative_only_count = 0
            unparsed_count = 0
            ambiguous_examples: list[str] = []
            primary_only_examples: list[str] = []
            alternative_only_examples: list[str] = []
            unparsed_examples: list[str] = []
            for value in values:
                try:
                    dt.datetime.strptime(value, date_format)
                    primary_ok = True
                except ValueError:
                    primary_ok = False
                alternative_ok = False
                if alternative_format is not None:
                    try:
                        dt.datetime.strptime(value, alternative_format)
                        alternative_ok = True
                    except ValueError:
                        alternative_ok = False
                if primary_ok:
                    parsed_count += 1
                if primary_ok and alternative_ok:
                    ambiguous_count += 1
                    if len(ambiguous_examples) < 8:
                        ambiguous_examples.append(safe_text(value, 60))
                elif primary_ok:
                    primary_only_count += 1
                    if len(primary_only_examples) < 8:
                        primary_only_examples.append(safe_text(value, 60))
                elif alternative_ok:
                    alternative_only_count += 1
                    if len(alternative_only_examples) < 8:
                        alternative_only_examples.append(safe_text(value, 60))
                else:
                    unparsed_count += 1
                    if len(unparsed_examples) < 8:
                        unparsed_examples.append(safe_text(value, 60))
            total = int(len(values))
            coverage = (parsed_count / total) if total else 1.0
            disambiguating = primary_only_count + alternative_only_count
            format_uncertain = bool(issues)
            evidence_ids["date_format"] = self._add_evidence("date_format_analysis", {
                "column": date_column,
                "format": date_format,
                "alternative_format": alternative_format,
                "format_origin": origin,
                "format_issues": list(issues),
                "format_uncertain": format_uncertain,
                "format_canonical": assessment.canonical,
                "user_asserted": True,
                "parsed_count": parsed_count,
                "ambiguous_count": ambiguous_count,
                "primary_only_count": primary_only_count,
                "alternative_only_count": alternative_only_count,
                "unparsed_count": unparsed_count,
                "ambiguous_ratio": (ambiguous_count / total) if total else 0.0,
                "counterexamples_checked": (not format_uncertain) and ((ambiguous_count == 0) or (disambiguating > 0)),
                "disambiguating_examples": disambiguating,
                "examples": ambiguous_examples,
                "primary_only_examples": primary_only_examples,
                "alternative_only_examples": alternative_only_examples,
                "unparsed_examples": unparsed_examples,
                "coverage": coverage,
            }, head, manifest_hash, input_hash)
        if category_column:
            if category_column not in frame.columns:
                fail("missing_column", "category analysis refers to an unknown column", column=category_column)
            counts = frame[category_column].fillna("<null>").astype(str).value_counts(dropna=False)
            evidence_ids["categories"] = self._add_evidence("category_distribution_analysis", {
                "column": category_column,
                "values": {str(key): int(value) for key, value in counts.items()},
                "coverage": 1.0,
            }, head, manifest_hash, input_hash)
        if sentinels:
            target = column or (columns[0] if columns else None)
            if target is None:
                fail("invalid_profile", "sentinel analysis needs a column")
            values = frame[target].fillna("<null>").astype(str)
            counts = {str(item): int((values == item).sum()) for item in sentinels}
            evidence_ids["missing_sentinels"] = self._add_evidence("missing_sentinel_analysis", {"column": target, "sentinels": counts, "coverage": 1.0}, head, manifest_hash, input_hash)
        return {"version": head, "columns": stats, "evidence_ids": evidence_ids, "untrusted_content": True}

    def detect(self, k: float | None = None) -> dict[str, Any]:
        head, manifest_hash, state = self._head_snapshot()
        input_hash = self._input_hash()
        frame = state.frame
        trailing_text = re.compile(r"^\s*[-+]?\d+(?:\.\d+)?\s+\S")
        issues: list[dict[str, Any]] = []
        missing_stats: dict[str, dict[str, Any]] = {}
        format_stats: dict[str, dict[str, Any]] = {}
        for column in frame.columns:
            if column == "_rid":
                continue
            series = frame[column]
            blank = _blank_text(series)
            null_count = int(series.isna().sum())
            empty_count = int(blank.sum())
            present = series[~series.isna()]
            present = present[~blank.loc[present.index]]
            values = present.astype(str)
            total = int(len(values))
            missing_stats[column] = {
                "row_count": int(len(series)),
                "null_count": null_count,
                "empty_count": empty_count,
                "missing_rate": round((null_count + empty_count) / len(series), 6) if len(series) else 0.0,
            }
            kinds = values.map(classify_numeric_text)
            kind_counts = {
                kind: int((kinds == kind).sum())
                for kind in ("clean", "extractable", "ambiguous", "date_like", "identifier", "not_numeric")
            }
            parseable = kind_counts["clean"]
            numeric_like = (
                parseable
                + kind_counts["extractable"]
                + kind_counts["ambiguous"]
                + kind_counts["date_like"]
            )
            numeric_share = (numeric_like / total) if total else 1.0
            # Ambiguous cells are evidence of a dangerous column only when the
            # rest of the column independently looks numeric.  Counting the
            # ambiguous cells themselves would let free text with two numbers
            # (for example "line1\nline2") look like a numeric column.
            numeric_signal_share = (
                (parseable + kind_counts["extractable"] + kind_counts["date_like"]) / total
                if total
                else 1.0
            )
            parse_rate = (parseable / total) if total else 1.0
            extractable_values = values[kinds == "extractable"]
            ambiguous_values = values[kinds.isin(["ambiguous", "date_like"])]
            format_stats[column] = {
                "non_null": total,
                "parseable": parseable,
                "unparsable": int(total - parseable),
                "extractable": int(len(extractable_values)),
                "ambiguous": int((kinds == "ambiguous").sum()),
                "date_like": int((kinds == "date_like").sum()),
                "identifier": int((kinds == "identifier").sum()),
                "not_numeric": int((kinds == "not_numeric").sum()),
                "numeric_share": round(numeric_share, 6),
                "numeric_signal_share": round(numeric_signal_share, 6),
                "parse_rate": round(parse_rate, 6),
                "trailing_text": int(values.map(lambda value: bool(trailing_text.match(value))).sum()),
                "samples": [safe_text(item, 60) for item in values[kinds.isin(["extractable", "ambiguous", "date_like"])].head(3)],
            }
            if null_count or empty_count:
                issues.append({"column": column, "issue": "missing_or_empty", "null_count": null_count, "empty_count": empty_count})
            raw_values = series.dropna().astype(str)
            if len(raw_values) and bool((raw_values != raw_values.str.strip()).any()):
                issues.append({"column": column, "issue": "surrounding_whitespace"})
            if len(raw_values) and raw_values.map(lambda value: bool(re.fullmatch(r"0\d+", value))).any():
                issues.append({"column": column, "issue": "leading_zero_identifier"})
            sentinel_counts: dict[str, int] = {}
            sentinel_cells = 0
            for item in values:
                key = sentinel_key(item)
                if key is not None:
                    sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
                    sentinel_cells += 1
            # A numeric column can hide sentinel+unit cells ("nan 单位") that
            # carry no digits at all.  They are invisible to every
            # digit-oriented rule, so scan for the shape directly.
            suffixed = sentinel_with_suffix(series)
            if suffixed:
                issues.append({
                    "column": column,
                    "issue": "sentinel_with_suffix",
                    "count": len(suffixed),
                    "samples": [safe_text(text, 60) for _, text in suffixed[:3]],
                })
            data_total = total - sentinel_cells
            clean_cells = kind_counts["clean"]
            if data_total and (clean_cells + kind_counts["extractable"]) / data_total >= 0.9 and clean_cells < data_total:
                residual_values = []
                for item, kind in zip(values, kinds):
                    if kind == "clean" or sentinel_key(item) is not None:
                        continue
                    residual_values.append(item)
                if residual_values:
                    residual_kinds: dict[str, int] = {}
                    for kind in ("extractable", "ambiguous", "date_like", "identifier", "not_numeric"):
                        found = int((kinds == kind).sum())
                        if found:
                            residual_kinds[kind] = found
                    issues.append({
                        "column": column,
                        "issue": "numeric_residual",
                        "count": len(residual_values),
                        "parse_rate": round(clean_cells / data_total, 6),
                        "residual_kinds": residual_kinds,
                        "samples": [safe_text(item, 60) for item in residual_values[:3]],
                    })
            integer_cells = int(
                values[kinds == "clean"].map(lambda value: bool(re.fullmatch(r"[+-]?\d+", value))).sum()
            )
            decimal_cells = int(
                values[kinds == "clean"].map(lambda value: bool(re.fullmatch(r"[+-]?\d+\.\d+", value))).sum()
            )
            if integer_cells and decimal_cells:
                issues.append({
                    "column": column,
                    "issue": "numeric_format_mixed",
                    "count": integer_cells + decimal_cells,
                    "integer_cells": integer_cells,
                    "decimal_cells": decimal_cells,
                })
            if total and numeric_share >= 0.5 and len(extractable_values):
                issues.append({
                    "column": column,
                    "issue": "unparsable_numeric_text",
                    "count": int(len(extractable_values)),
                    "parse_rate": round(parse_rate, 6),
                    "samples": [safe_text(item, 60) for item in extractable_values.head(3)],
                })
            if total and numeric_signal_share >= 0.5 and len(ambiguous_values):
                issues.append({
                    "column": column,
                    "issue": "ambiguous_numeric_text",
                    "count": int(len(ambiguous_values)),
                    "date_like_count": int((kinds == "date_like").sum()),
                    "samples": [safe_text(item, 60) for item in ambiguous_values.head(3)],
                })
            if total and numeric_share < 0.5 and int(values.nunique()) <= 200:
                folded = values.map(lambda value: re.sub(r"\s+", " ", value.strip()).casefold())
                variants: dict[str, list[str]] = {}
                minority = 0
                for key, group in values.groupby(folded):
                    real = group[group.map(lambda item: sentinel_key(item) is None)]
                    distinct = sorted(set(real.astype(str)))
                    if len(distinct) <= 1:
                        continue
                    # P1a's format suite marks a value by lowercasing it and
                    # adding surrounding whitespace.  Without that signature,
                    # BOMBAY and Bombay may simply be two legitimate
                    # categories; do not merge them on case alone.
                    if not any(value != value.strip() for value in distinct):
                        continue
                    variants[str(key)] = distinct[:5]
                    minority += int(len(real) - int(real.value_counts().max()))
                if variants:
                    counts = values.value_counts()
                    evidence_id = self._add_evidence("category_distribution_analysis", {
                        "column": column,
                        "values": {str(key): int(value) for key, value in counts.head(200).items()},
                        "variants": variants,
                        "coverage": 1.0,
                    }, head, manifest_hash, input_hash)
                    issues.append({
                        "column": column,
                        "issue": "case_variant_categories",
                        "count": minority,
                        "groups": variants,
                        "evidence_id": evidence_id,
                    })
            if total and sentinel_counts:
                evidence_id = self._add_evidence("missing_sentinel_analysis", {
                    "column": column,
                    "sentinels": sentinel_counts,
                    "coverage": 1.0,
                }, head, manifest_hash, input_hash)
                issues.append({
                    "column": column,
                    "issue": "missing_sentinel_candidate",
                    "count": sum(sentinel_counts.values()),
                    "sentinels": sorted(sentinel_counts),
                    "evidence_id": evidence_id,
                })
        counts = frame.drop(columns=["_rid"]).value_counts(dropna=False)
        duplicate_groups = int((counts > 1).sum())
        duplicate_rows = int(counts[counts > 1].sum())
        if duplicate_rows:
            evidence_id = self._add_evidence("duplicate_key_analysis", {
                "keys": [column for column in frame.columns if column != "_rid"],
                "row_count": int(len(frame)),
                "duplicate_groups": duplicate_groups,
                "duplicate_rows": duplicate_rows,
                "rows_to_remove_first": duplicate_rows - duplicate_groups,
                "coverage": 1.0,
            }, head, manifest_hash, input_hash)
            issues.append({"issue": "duplicate_rows", "count": duplicate_rows, "evidence_id": evidence_id})
        scan = detect_near_duplicates(frame)
        if scan.pairs:
            evidence_id = self._add_evidence("near_duplicate_analysis", {
                "factor": round(float(scan.factor), 9) if scan.factor is not None else None,
                "invariant_columns": scan.invariant_columns,
                "scaled_columns": scan.scaled_columns,
                "row_count": scan.row_count,
                "pair_count": len(scan.pairs),
                "pairs": [[base, copy] for base, copy in scan.pairs],
                "suspect_digest": scan.digest(),
                "suspect_rate": round(scan.suspect_rate, 6),
                "unresolved": scan.unresolved,
                "examples": scan.examples,
                "coverage": 1.0,
            }, head, manifest_hash, input_hash)
            issues.append({
                "issue": "near_duplicate_rows",
                "count": len(scan.pairs),
                "factor": scan.factor,
                "scaled_columns": scan.scaled_columns,
                "invariant_columns": scan.invariant_columns,
                "suspect_rate": round(scan.suspect_rate, 6),
                "examples": scan.examples[:3],
                "evidence_id": evidence_id,
            })
        if scan.unresolved:
            issues.append({
                "issue": "near_duplicate_unresolved",
                "count": sum(scan.unresolved.values()),
                "reasons": dict(sorted(scan.unresolved.items())),
            })
        outlier_scan = detect_outlier_candidates(frame, k=k)
        outlier_evidence_id = self._add_evidence("outlier_candidate_set", outlier_scan, head, manifest_hash, input_hash)
        for result in outlier_scan["columns"]:
            if result["status"] != "candidates" and not result["warnings"]:
                continue
            issues.append({
                "issue": "outlier_candidates",
                "column": result["column"],
                "status": result["status"],
                "reason": result.get("reason"),
                "count": int(result.get("candidate_count", 0)),
                "count_low": int(result.get("count_low", 0)),
                "count_high": int(result.get("count_high", 0)),
                "rate": result.get("rate", 0.0),
                "method": result.get("method"),
                "scale_constant": result.get("scale_constant"),
                "k": result.get("k"),
                "k_source": result.get("k_source"),
                "flag_lower": result.get("flag_lower"),
                "flag_upper": result.get("flag_upper"),
                "is_domain_bound": False,
                "median": result.get("median"),
                "mad": result.get("mad"),
                "sigma": result.get("sigma"),
                "expected_if_normal": result.get("expected_if_normal"),
                "n_valid": result.get("n_valid"),
                "n_missing": result.get("n_missing"),
                "n_nonfinite": result.get("n_nonfinite"),
                "n_non_numeric": result.get("n_non_numeric"),
                "frac_equal_median": result.get("frac_equal_median"),
                "warnings": result.get("warnings", []),
                "examples": result.get("examples", []),
                "examples_omitted": result.get("examples_omitted", False),
                "evidence_id": outlier_evidence_id,
            })
        missing_id = self._add_evidence("missingness_analysis", {"columns": missing_stats, "coverage": 1.0}, head, manifest_hash, input_hash)
        format_id = self._add_evidence("format_parse_analysis", {"columns": format_stats, "coverage": 1.0}, head, manifest_hash, input_hash)
        for issue in issues:
            kind = issue.get("issue")
            issue["disposition"] = (
                "unresolved"
                if kind in UNRESOLVED_ISSUE_KINDS or kind not in INFORMATIONAL_ISSUE_KINDS
                else "informational"
            )
            if issue.get("evidence_id") is not None:
                continue
            if issue["issue"] == "missing_or_empty":
                issue["evidence_id"] = missing_id
            elif issue["issue"] in {"unparsable_numeric_text", "ambiguous_numeric_text", "surrounding_whitespace", "numeric_residual", "numeric_format_mixed"}:
                issue["evidence_id"] = format_id
        unresolved_count = sum(1 for issue in issues if issue["disposition"] == "unresolved")
        return {
            "version": head,
            "issues": issues,
            "evidence_ids": {"missingness": missing_id, "format": format_id},
            "detection_scope": {
                "basis": "all rows and all non-internal columns in this version",
                "finding_count": len(issues),
                "unresolved_finding_count": unresolved_count,
                "unresolved_issue_kinds": sorted(
                    {issue["issue"] for issue in issues if issue["disposition"] == "unresolved"}
                ),
                "covered_issue_kinds": list(DETECTED_ISSUE_KINDS),
                "outlier_scan": outlier_scan["summary"],
                "absence_is_not_cleanliness": True,
                "limits": list(DETECTOR_LIMITS),
            },
            "untrusted_content": True,
        }

    def _input_hash(self) -> str:
        return self.workspace.source_sha256()

    def _risk(self, steps: list[dict[str, Any]], final_summary: dict[str, Any], flags: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        base_rank = max(RISK_RANK[OPS[step["op"]].risk] for step in steps)
        changed_cells = int(final_summary["changed_cells"])
        removed_rows = int(final_summary["rows_removed"])
        removed_columns = len(final_summary["columns_removed"])
        impact_rank = 2 if changed_cells else 0
        if removed_rows:
            impact_rank = max(impact_rank, 4)
        if removed_columns:
            impact_rank = max(impact_rank, 5)
        if changed_cells > self.policy.max_auto_changed_cells:
            impact_rank = max(impact_rank, 3)
        if any(step["op"] in {"parse_datetime", "map_categories", "convert_unit", "standardize_missing"} for step in steps) and changed_cells:
            impact_rank = max(impact_rank, 3)
        cumulative = self.ledger
        cumulative_changed = cumulative["changed_cells"] + changed_cells
        cumulative_removed_rows = cumulative["removed_rows"] + removed_rows
        cumulative_removed_columns = cumulative["removed_columns"] + removed_columns
        if cumulative_changed > self.policy.max_cumulative_changed_cells:
            impact_rank = max(impact_rank, 3)
        if cumulative_removed_rows > self.policy.max_cumulative_removed_rows:
            impact_rank = max(impact_rank, 4)
        if cumulative_removed_columns > self.policy.max_cumulative_removed_columns:
            impact_rank = max(impact_rank, 5)
        final_rank = max(base_rank, impact_rank, 3 if flags else 0)
        impact = {
            "changed_cells": changed_cells,
            "removed_rows": removed_rows,
            "removed_columns": removed_columns,
            "rows_before": final_summary["rows_before"],
            "rows_after": final_summary["rows_after"],
            "cumulative_changed_cells": cumulative_changed,
            "cumulative_removed_rows": cumulative_removed_rows,
            "cumulative_removed_columns": cumulative_removed_columns,
            "thresholds": {
                "max_auto_changed_cells": self.policy.max_auto_changed_cells,
                "max_cumulative_changed_cells": self.policy.max_cumulative_changed_cells,
                "max_cumulative_removed_rows": self.policy.max_cumulative_removed_rows,
                "max_cumulative_removed_columns": self.policy.max_cumulative_removed_columns,
            },
        }
        cells_before = int(final_summary.get("cells_before", 0))
        impact["cells_before"] = cells_before
        impact["changed_cells_ratio"] = (changed_cells / cells_before) if cells_before else 0.0
        return f"R{final_rank}", impact

    def _needs_approval(self, risk: str, impact: dict[str, Any], uncertain: Any) -> bool:
        return (
            self.policy.autonomy == "review"
            or risk in {"R4", "R5"}
            or (risk == "R3" and (
                impact["changed_cells"] > self.policy.max_auto_changed_cells
                or impact["cumulative_changed_cells"] > self.policy.max_cumulative_changed_cells
                or bool(impact.get("flags"))
            ))
            or bool(uncertain)
        )

    def _plan_audit(self, before: pd.DataFrame, after: pd.DataFrame, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Residual audit for the columns this plan wrote.

        The contract is inferred from the *base* column so the audit measures
        the result against the shape the data had, not against the model's
        description of it.
        """
        changed: list[str] = []
        for step in steps:
            for column in written_columns(step):
                if column in after.columns and column not in changed:
                    changed.append(column)
        contracts = infer_contracts(before, changed)
        audit = audit_columns(after, contracts, changed)
        audit["scope"] = "changed_columns_after_plan"
        return audit

    def _complete_plan_flags(
        self,
        flags: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        evidence: dict[str, dict[str, Any]],
        patch_rows: list[dict[str, Any]],
        plan_audit: dict[str, Any],
        base_version: str,
        base_manifest_hash: str,
        input_hash: str,
    ) -> list[dict[str, Any]]:
        completed = list(flags)
        outlier_records = self._outlier_records(base_version, base_manifest_hash, input_hash)
        outlier_cell_set, outlier_bounds = candidate_cells(outlier_records)
        outlier_flag = evaluate_outlier_writes(
            patch_rows,
            steps,
            evidence,
            outlier_cell_set,
            outlier_bounds,
            base_version,
            input_hash,
        )
        if outlier_flag is not None:
            completed.append(outlier_flag)
        if plan_audit["residual_total"]:
            completed.append({
                "code": "column_contract_residual",
                "message": "a written column still contains cells the engine cannot read under its contract",
                "residual_columns": plan_audit["residual_columns"],
                "residual_total": plan_audit["residual_total"],
                "waiver_required": True,
            })
        return completed

    def propose_plan(self, plan: Any) -> dict[str, Any]:
        normalized = validate_plan(plan)
        head, base_manifest_hash, base_state = self._head_snapshot()
        if normalized["base_version"] != head:
            fail("version_conflict", "plan is based on a stale version", expected=head, got=normalized["base_version"])
        input_hash = self._input_hash()
        for step in normalized["steps"]:
            if not OPS[step["op"]].supported:
                fail("op_unavailable", "operation is not implemented in this safety core", op=step["op"])
            missing_generators = [kind for kind in OPS[step["op"]].evidence_kinds if kind not in GENERATED_EVIDENCE_KINDS]
            if missing_generators:
                fail(
                    "evidence_generator_missing",
                    "operation is declared but its evidence generator is not implemented",
                    op=step["op"],
                    kinds=missing_generators,
                )
        protected = set(self.policy.protected_columns)
        if protected:
            for step in normalized["steps"]:
                blocked = sorted(written_columns(step) & protected)
                if blocked:
                    fail(
                        "protected_column_write",
                        "a protected column cannot be modified by an agent plan",
                        step_id=step["step_id"],
                        columns=blocked,
                    )
        evidence_ids = sorted({evidence_id for step in normalized["steps"] for evidence_id in step["evidence_ids"]})
        evidence = self._evidence(evidence_ids)
        plan_hash = sha256_json(normalized)
        patch_capture = PatchCapture(plan_hash=plan_hash)
        final_state, step_stats, flags = run_plan(
            base_state,
            normalized["steps"],
            evidence,
            base_manifest_hash,
            head,
            patch_capture=patch_capture,
        )
        step_details: dict[str, Any] = {}
        for entry in step_stats:
            detail = entry.pop("details", None)
            if detail is not None:
                step_details[str(entry["step_id"])] = detail
        diff_table, diff_summary = diff_frames(base_state.frame, final_state.frame)
        plan_audit = self._plan_audit(base_state.frame, final_state.frame, normalized["steps"])
        flags = self._complete_plan_flags(
            flags,
            normalized["steps"],
            evidence,
            patch_capture.rows,
            plan_audit,
            head,
            base_manifest_hash,
            input_hash,
        )
        risk, impact = self._risk(normalized["steps"], diff_summary, flags)
        needs_approval = self._needs_approval(risk, {**impact, "flags": flags}, normalized.get("uncertain"))
        data_sha256 = table_hash(final_state.frame)
        patch_artifact = patch_capture.finalize(
            base_version=head,
            base_data_sha256=table_hash(base_state.frame),
            result_data_sha256=data_sha256,
        )
        proposal_hash = sha256_json({
            "plan_hash": plan_hash,
            "base_version": head,
            "base_manifest_sha256": base_manifest_hash,
            "input_sha256": input_hash,
            "patch_sha256": patch_artifact.sha256,
            "policy_version": self.policy.version(),
            "engine_version": ENGINE_VERSION,
            "opset_version": OPSET_VERSION,
        })
        diff_sha256 = sha256_json(diff_table.to_pylist())
        preview_hash = sha256_json({
            "proposal_hash": proposal_hash,
            "data_sha256": data_sha256,
            "diff_sha256": diff_sha256,
            "patch_sha256": patch_artifact.sha256,
            "step_stats": step_stats,
            "diff_summary": diff_summary,
            "flags": flags,
            "risk": risk,
            "impact": impact,
            "needs_approval": needs_approval,
            "audit": plan_audit,
        })
        proposal_id = "prop_" + preview_hash[:24]
        proposal = {
            "protocol_version": PROTOCOL_VERSION,
            "proposal_id": proposal_id,
            "plan": normalized,
            "plan_hash": plan_hash,
            "proposal_hash": proposal_hash,
            "preview_hash": preview_hash,
            "preview_data_sha256": data_sha256,
            "preview_diff_sha256": diff_sha256,
            "base_version": head,
            "base_manifest_sha256": base_manifest_hash,
            "input_sha256": input_hash,
            "policy_version": self.policy.version(),
            "autonomy": self.policy.autonomy,
            "engine_version": ENGINE_VERSION,
            "opset_version": OPSET_VERSION,
            "risk": risk,
            "impact": impact,
            "step_summary": step_stats,
            "step_details": step_details,
            "diff_summary": diff_summary,
            "audit": plan_audit,
            "flags": flags,
            "needs_approval": needs_approval,
            "patch_sha256": patch_artifact.sha256,
            "patch_cell_count": patch_artifact.cell_count,
            "patch_schema_version": patch_artifact.header["patch_schema_version"],
            "patch_steps": list(patch_artifact.header["steps"]),
            "created_at": utc_now_iso(),
        }
        preview_root = self.run_dir / "previews"
        preview_dir = preview_root / proposal_id
        temp_dir = preview_root / f".tmp-{proposal_id}-{secrets.token_hex(4)}"
        temp_dir.mkdir(parents=True)
        try:
            write_parquet(final_state.frame, temp_dir / "data.parquet")
            pq.write_table(diff_table, temp_dir / "diff.parquet", compression="zstd")
            atomic_write_json(temp_dir / "summary.json", {"diff_summary": diff_summary, "step_stats": step_stats, "flags": flags, "risk": risk, "impact": impact})
            write_patch(temp_dir / PATCH_FILE, patch_artifact)
            artifacts = {
                name: sha256_file(temp_dir / name)
                for name in ("data.parquet", "diff.parquet", "summary.json", PATCH_FILE)
            }
            atomic_write_json(temp_dir / "complete.json", {
                "complete": True,
                "proposal_id": proposal_id,
                "preview_hash": preview_hash,
                "artifacts": artifacts,
            })
            with file_lock(preview_root / ".preview.lock"):
                if preview_dir.exists():
                    complete_path = preview_dir / "complete.json"
                    existing_complete = read_json(complete_path) if complete_path.exists() else {}
                    if (
                        isinstance(existing_complete, dict)
                        and existing_complete.get("preview_hash") == preview_hash
                        and isinstance(existing_complete.get("artifacts"), dict)
                        and set(existing_complete["artifacts"]) == {"data.parquet", "diff.parquet", "summary.json", PATCH_FILE}
                    ):
                        shutil.rmtree(temp_dir, ignore_errors=True)
                    else:
                        shutil.rmtree(preview_dir, ignore_errors=True)
                        os.replace(temp_dir, preview_dir)
                else:
                    os.replace(temp_dir, preview_dir)
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
        atomic_write_json(self.run_dir / "proposals" / f"{proposal_id}.json", proposal)
        approval_summary = HostApprovalBroker(self.workspace).summary(proposal)
        proposal_summary_sha256 = sha256_json(approval_summary)
        approval_view = build_approval_view(
            proposal,
            run_id=self.run_id,
            dataset_id=self.workspace.dataset_id(),
            proposal_summary_sha256=proposal_summary_sha256,
        )
        return {
            "proposal_id": proposal_id,
            "plan_hash": plan_hash,
            "preview_hash": preview_hash,
            "base_version": head,
            "dataset_id": self.workspace.dataset_id(),
            "proposal_summary_sha256": proposal_summary_sha256,
            "risk": risk,
            "needs_approval": needs_approval,
            "impact": impact,
            "step_summary": step_stats,
            "step_details": step_details,
            "diff_summary": diff_summary,
            "audit": plan_audit,
            "flags": flags,
            "patch_sha256": patch_artifact.sha256,
            "patch_cell_count": patch_artifact.cell_count,
            "patch_steps": list(patch_artifact.header["steps"]),
            "approval_summary": approval_summary,
            "approval_view": approval_view,
            "model_view": build_model_view(proposal, approval_view),
            "untrusted_content": True,
        }

    def estimate_effect(self, spec: Any) -> dict[str, Any]:
        """Engine-side arithmetic for an approval option.

        The model says *what* it intends (drop duplicates on these keys, keep
        the first).  The host computes *how many rows* that touches.  A model
        that does the arithmetic itself is guessing at row counts it cannot
        see exactly.
        """
        if not isinstance(spec, dict):
            fail("invalid_effect_request", "effect spec must be an object")
        op = spec.get("op")
        head, _manifest_hash, state = self._head_snapshot()
        frame = state.frame
        if op == "drop_duplicates":
            require_exact_keys(spec, {"op", "keys", "keep"}, "effect spec")
            keys = spec.get("keys")
            if not isinstance(keys, list) or not keys or any(not isinstance(item, str) for item in keys):
                fail("invalid_effect_request", "keys must be a non-empty string list")
            missing = [item for item in keys if item not in frame.columns]
            if missing:
                fail("missing_column", "effect spec refers to missing columns", columns=missing)
            keep = spec.get("keep", "first")
            if keep not in {"first", "last"}:
                fail("invalid_effect_request", "keep must be first or last")
            counts = frame[keys].value_counts(dropna=False)
            groups = int((counts > 1).sum())
            rows = int(counts[counts > 1].sum())
            to_remove = rows - groups if groups else 0
            return {
                "kind": "drop_duplicates",
                "version": head,
                "rows_before": int(len(frame)),
                "duplicate_groups": groups,
                "duplicate_rows": rows,
                "rows_to_remove": to_remove,
                "rows_after": int(len(frame)) - to_remove,
                "keep": keep,
                "keys": list(keys),
                "computed_by": "engine",
            }
        if op == "rows_matching":
            require_exact_keys(spec, {"op", "scope"}, "effect spec")
            mask = scope_mask(frame, spec.get("scope"))
            matched = int(mask.sum())
            return {
                "kind": "rows_matching",
                "version": head,
                "rows_before": int(len(frame)),
                "matched_rows": matched,
                "rows_after": int(len(frame)) - matched,
                "computed_by": "engine",
            }
        fail("invalid_effect_request", "supported effect kinds are drop_duplicates and rows_matching", op=str(op)[:40])

    def _proposal(self, proposal_id: str) -> dict[str, Any]:
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.match(proposal_id):
            fail("invalid_proposal_id", "proposal identifier is invalid", proposal_id=str(proposal_id)[:80])
        path = safe_join(self.run_dir, f"proposals/{proposal_id}.json")
        if not path.exists():
            fail("proposal_not_found", "proposal is not registered in this run", proposal_id=proposal_id)
        proposal = read_json(path)
        required = {
            "protocol_version", "proposal_id", "plan", "plan_hash", "proposal_hash", "preview_hash",
            "preview_data_sha256", "preview_diff_sha256",
            "base_version", "base_manifest_sha256", "input_sha256", "policy_version", "autonomy",
            "engine_version", "opset_version", "risk", "impact", "step_summary", "diff_summary",
            "flags", "needs_approval", "patch_sha256", "patch_cell_count", "patch_schema_version",
            "patch_steps", "created_at",
        }
        optional = {"committed_version", "committed_at", "applied_impact", "step_details", "audit"}
        if not isinstance(proposal, dict) or not required.issubset(proposal) or set(proposal) - required - optional:
            fail("proposal_corrupt", "proposal record has an unexpected shape", proposal_id=proposal_id)
        normalized = validate_plan(proposal["plan"])
        if normalized != proposal["plan"] or proposal["base_version"] != normalized["base_version"]:
            fail("proposal_corrupt", "proposal plan is not in canonical form", proposal_id=proposal_id)
        if proposal.get("proposal_id") != proposal_id or proposal.get("protocol_version") != PROTOCOL_VERSION:
            fail("proposal_corrupt", "proposal identity does not match", proposal_id=proposal_id)
        if proposal.get("plan_hash") != sha256_json(normalized):
            fail("proposal_corrupt", "plan hash does not match", proposal_id=proposal_id)
        expected_proposal_hash = sha256_json({
            "plan_hash": proposal["plan_hash"],
            "base_version": proposal["base_version"],
            "base_manifest_sha256": proposal["base_manifest_sha256"],
            "input_sha256": proposal["input_sha256"],
            "patch_sha256": proposal["patch_sha256"],
            "policy_version": proposal["policy_version"],
            "engine_version": proposal["engine_version"],
            "opset_version": proposal["opset_version"],
        })
        if proposal.get("proposal_hash") != expected_proposal_hash:
            fail("proposal_corrupt", "proposal hash does not match", proposal_id=proposal_id)
        if not isinstance(proposal.get("preview_hash"), str) or len(proposal["preview_hash"]) != 64 or "prop_" + proposal["preview_hash"][:24] != proposal_id:
            fail("proposal_corrupt", "proposal identifier is not derived from the preview hash", proposal_id=proposal_id)
        if (
            not isinstance(proposal.get("preview_data_sha256"), str)
            or len(proposal["preview_data_sha256"]) != 64
            or not isinstance(proposal.get("preview_diff_sha256"), str)
            or len(proposal["preview_diff_sha256"]) != 64
            or not isinstance(proposal.get("patch_sha256"), str)
            or len(proposal["patch_sha256"]) != 64
            or not isinstance(proposal.get("patch_cell_count"), int)
            or not isinstance(proposal.get("patch_schema_version"), int)
            or not isinstance(proposal.get("patch_steps"), list)
        ):
            fail("proposal_corrupt", "preview content hashes or patch metadata are invalid", proposal_id=proposal_id)
        preview_payload = {
            "proposal_hash": proposal["proposal_hash"],
            "data_sha256": proposal["preview_data_sha256"],
            "diff_sha256": proposal["preview_diff_sha256"],
            "patch_sha256": proposal["patch_sha256"],
            "step_stats": proposal["step_summary"],
            "diff_summary": proposal["diff_summary"],
            "flags": proposal["flags"],
            "risk": proposal["risk"],
            "impact": proposal["impact"],
            "needs_approval": proposal["needs_approval"],
        }
        # Proposals written before the residual audit existed have no `audit`
        # key and were hashed without it.  Keep those verifiable instead of
        # declaring every historical run corrupt.
        if "audit" in proposal:
            preview_payload["audit"] = proposal["audit"]
        expected_preview_hash = sha256_json(preview_payload)
        if proposal["preview_hash"] != expected_preview_hash:
            fail("proposal_corrupt", "proposal preview content does not match its preview hash", proposal_id=proposal_id)
        if proposal["base_manifest_sha256"] != _manifest_hash(self.workspace.manifest(proposal["base_version"])):
            fail("proposal_corrupt", "base manifest hash does not match", proposal_id=proposal_id)
        if proposal["input_sha256"] != self.workspace.source_sha256():
            fail("raw_modified", "input hash differs from the proposal")
        if proposal["policy_version"] != self.policy.version() or proposal["autonomy"] != self.policy.autonomy:
            fail("policy_changed", "proposal was created under a different policy", proposal_id=proposal_id)
        if proposal["engine_version"] != ENGINE_VERSION or proposal["opset_version"] != OPSET_VERSION:
            fail("version_mismatch", "proposal was created by a different engine or operator set", proposal_id=proposal_id)
        if not isinstance(proposal["needs_approval"], bool) or not isinstance(proposal["flags"], list):
            fail("proposal_corrupt", "proposal flags or approval flag has the wrong type", proposal_id=proposal_id)
        if proposal.get("risk") not in RISK_RANK or not isinstance(proposal.get("impact"), dict):
            fail("proposal_corrupt", "proposal risk or impact has the wrong type", proposal_id=proposal_id)
        if proposal["needs_approval"] != self._needs_approval(proposal["risk"], {**proposal["impact"], "flags": proposal["flags"]}, normalized.get("uncertain")):
            fail("proposal_corrupt", "proposal approval decision is inconsistent", proposal_id=proposal_id)
        if "committed_version" in proposal:
            if not isinstance(proposal["committed_version"], str) or not proposal["committed_version"].startswith("v_"):
                fail("proposal_corrupt", "committed version is invalid", proposal_id=proposal_id)
            applied = proposal.get("applied_impact")
            if applied is not None and (not isinstance(applied, dict) or applied.get("version") != proposal["committed_version"]):
                fail("proposal_corrupt", "committed proposal has no matching applied impact", proposal_id=proposal_id)
        return proposal

    def _find_committed(self, proposal: dict[str, Any]) -> str | None:
        head = self.workspace.current_head()
        matches = [
            manifest["version_id"]
            for manifest in self.workspace.list_versions()
            if manifest.get("kind") == "commit"
            and manifest.get("plan_hash") == proposal["plan_hash"]
            and manifest.get("parent_version") == proposal["base_version"]
            and manifest.get("input_sha256") == proposal["input_sha256"]
            and self.workspace.is_ancestor(manifest["version_id"], head)
        ]
        if len(matches) > 1:
            fail("ambiguous_commit", "multiple versions match the same proposal")
        return matches[0] if matches else None

    def commit_plan(self, proposal_id: str, approval_token: str | None = None) -> dict[str, Any]:
        with file_lock(self.workspace.root / ".state" / "commit.lock"):
            return self._commit_plan_locked(proposal_id, approval_token)

    def _commit_plan_locked(self, proposal_id: str, approval_token: str | None = None) -> dict[str, Any]:
        proposal = self._proposal(proposal_id)
        existing = self._find_committed(proposal)
        if existing:
            if not proposal.get("committed_version"):
                proposal["committed_version"] = existing
            if not proposal.get("applied_impact"):
                proposal["applied_impact"] = {
                    "changed_cells": proposal["impact"]["changed_cells"],
                    "removed_rows": proposal["impact"]["removed_rows"],
                    "removed_columns": proposal["impact"]["removed_columns"],
                    "risk": proposal["risk"],
                    "version": existing,
                }
            atomic_write_json(self.run_dir / "proposals" / f"{proposal_id}.json", proposal)
            return {"proposal_id": proposal_id, "version": existing, "already_committed": True}
        if self.workspace.source_sha256() != proposal["input_sha256"]:
            fail("raw_modified", "input hash differs from the proposal")
        if self.workspace.current_head() != proposal["base_version"]:
            fail("version_conflict", "HEAD changed after preview", expected=proposal["base_version"], actual=self.workspace.current_head())
        base_manifest = self.workspace.manifest(proposal["base_version"])
        base_manifest_hash = _manifest_hash(base_manifest)
        if base_manifest_hash != proposal["base_manifest_sha256"]:
            fail("version_conflict", "base manifest changed")
        base_state = self.workspace.load_version(proposal["base_version"])
        preview_patch_path = Path(safe_join(self.run_dir, f"previews/{proposal_id}/{PATCH_FILE}"))
        if not preview_patch_path.is_file():
            fail("patch_missing", "the approved preview has no patch", proposal_id=proposal_id)
        try:
            preview_patch_bytes = preview_patch_path.read_bytes()
        except OSError as error:
            fail("patch_unreadable", "the approved preview patch cannot be read", proposal_id=proposal_id, error=str(error)[:200])
        approved_patch = read_patch_bytes(preview_patch_bytes)
        if approved_patch.sha256 != proposal.get("patch_sha256"):
            fail("patch_hash_mismatch", "the preview patch differs from the approved patch hash", proposal_id=proposal_id)
        patch_header = approved_patch.header
        base_data_sha256 = table_hash(base_state.frame)
        if (
            patch_header.get("base_version") != proposal["base_version"]
            or patch_header.get("plan_hash") != proposal["plan_hash"]
            or patch_header.get("base_data_sha256") != base_data_sha256
            or patch_header.get("result_data_sha256") != proposal["preview_data_sha256"]
        ):
            fail("patch_binding_mismatch", "the approved patch is not bound to this base, plan and preview", proposal_id=proposal_id)
        evidence_ids = sorted({evidence_id for step in proposal["plan"]["steps"] for evidence_id in step["evidence_ids"]})
        evidence = self._evidence(evidence_ids)
        patch_capture = PatchCapture(plan_hash=proposal["plan_hash"])
        final_state, step_stats, flags = run_plan(
            base_state,
            proposal["plan"]["steps"],
            evidence,
            base_manifest_hash,
            proposal["base_version"],
            patch_capture=patch_capture,
            replay_patch=approved_patch,
        )
        diff_table, diff_summary = diff_frames(base_state.frame, final_state.frame)
        plan_audit = self._plan_audit(base_state.frame, final_state.frame, proposal["plan"]["steps"])
        if "audit" in proposal and plan_audit != proposal["audit"]:
            fail(
                "audit_mismatch",
                "re-executed column contracts differ from the approved preview",
                expected=proposal["audit"].get("residual_columns"),
                actual=plan_audit.get("residual_columns"),
            )
        flags = self._complete_plan_flags(
            flags,
            proposal["plan"]["steps"],
            evidence,
            patch_capture.rows,
            plan_audit,
            proposal["base_version"],
            base_manifest_hash,
            proposal["input_sha256"],
        )
        risk, impact = self._risk(proposal["plan"]["steps"], diff_summary, flags)
        needs_approval_now = self._needs_approval(risk, {**impact, "flags": flags}, proposal["plan"].get("uncertain"))
        data_sha256 = table_hash(final_state.frame)
        patch_artifact = patch_capture.finalize(
            base_version=proposal["base_version"],
            base_data_sha256=table_hash(base_state.frame),
            result_data_sha256=data_sha256,
        )
        if patch_artifact.sha256 != proposal.get("patch_sha256"):
            fail("patch_mismatch", "the re-executed patch differs from the approved patch")
        preview_step_stats = []
        for entry in step_stats:
            sanitized = dict(entry)
            sanitized.pop("details", None)
            preview_step_stats.append(sanitized)
        commit_preview_payload = {
            "proposal_hash": proposal["proposal_hash"],
            "data_sha256": data_sha256,
            "diff_sha256": sha256_json(diff_table.to_pylist()),
            "patch_sha256": patch_artifact.sha256,
            "step_stats": preview_step_stats,
            "diff_summary": diff_summary,
            "flags": flags,
            "risk": risk,
            "impact": impact,
            "needs_approval": needs_approval_now,
        }
        if "audit" in proposal:
            commit_preview_payload["audit"] = plan_audit
        preview_hash = sha256_json(commit_preview_payload)
        if preview_hash != proposal["preview_hash"]:
            fail("preview_mismatch", "re-executed preview differs from the approved preview")
        if proposal["needs_approval"] or needs_approval_now:
            if not approval_token:
                fail("approval_required", "human approval is required before commit")
            HostApprovalBroker(self.workspace).validate(approval_token, proposal)
        version_manifest = self.workspace.write_commit(final_state, proposal["base_version"], proposal["plan_hash"], diff_table, proposal["input_sha256"], expected_head=proposal["base_version"], patch_artifact=patch_artifact)
        proposal["committed_version"] = version_manifest["version_id"]
        proposal["committed_at"] = utc_now_iso()
        proposal["applied_impact"] = {
            "changed_cells": impact["changed_cells"],
            "removed_rows": impact["removed_rows"],
            "removed_columns": impact["removed_columns"],
            "risk": risk,
            "version": version_manifest["version_id"],
        }
        atomic_write_json(self.run_dir / "proposals" / f"{proposal_id}.json", proposal)
        if approval_token:
            HostApprovalBroker(self.workspace).consume(approval_token)
        return {"proposal_id": proposal_id, "version": version_manifest["version_id"], "already_committed": False, "risk": risk, "impact": impact}

    def verify(self, assertions: list[dict[str, Any]] | None = None, version: str | None = None) -> dict[str, Any]:
        assertions = assertions or []
        if not isinstance(assertions, list) or len(assertions) > 100:
            fail("invalid_assertion", "assertions must be a list of at most 100 items")
        if not assertions:
            fail(
                "invalid_assertion",
                "verify requires at least one assertion; an empty call checks no data",
            )
        target_version = version or self.workspace.current_head()
        state = self._state(target_version)
        frame = state.frame
        results = []
        versions = self.workspace.list_versions()
        import_version = next(
            (
                item["version_id"]
                for item in versions
                if item.get("kind") in {"import", "base"}
            ),
            versions[0]["version_id"] if versions else None,
        )
        for assertion in assertions:
            if not isinstance(assertion, dict):
                fail("invalid_assertion", "assertion must be an object")
            kind = assertion.get("kind")
            if kind == "row_count_leq":
                require_exact_keys(assertion, {"kind", "value"}, "verify assertion")
                value = assertion.get("value")
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    fail("invalid_assertion", "row_count_leq needs a non-negative integer", assertion=str(assertion)[:100])
                results.append({"kind": kind, "ok": len(frame) <= value, "value": value})
            elif kind in {"unique", "no_nulls", "columns_exist"}:
                require_exact_keys(assertion, {"kind", "columns"}, "verify assertion")
                columns = assertion.get("columns")
                if not isinstance(columns, list) or not columns or len(columns) > 100 or any(not isinstance(column, str) for column in columns):
                    fail("invalid_assertion", "columns must be a non-empty string list", assertion=str(assertion)[:100])
                present = all(column in frame.columns for column in columns)
                if kind == "unique":
                    ok = bool(present and not frame.duplicated(subset=columns).any())
                elif kind == "no_nulls":
                    ok = bool(present and all(frame[column].notna().all() for column in columns))
                else:
                    ok = present
                results.append({"kind": kind, "ok": ok, "columns": columns})
            elif kind in {"numeric_parse_rate", "no_sentinels", "no_case_variants", "dtype_is"}:
                extra = {"min_rate"} if kind == "numeric_parse_rate" else ({"dtype"} if kind == "dtype_is" else set())
                require_exact_keys(assertion, {"kind", "columns"} | extra, "verify assertion")
                columns = assertion.get("columns")
                if not isinstance(columns, list) or not columns or len(columns) > 100 or any(not isinstance(column, str) for column in columns):
                    fail("invalid_assertion", "columns must be a non-empty string list", assertion=str(assertion)[:100])
                missing = [column for column in columns if column not in frame.columns]
                if missing:
                    results.append({"kind": kind, "ok": False, "columns": columns, "error": "missing_columns", "missing": missing})
                    continue
                if kind == "numeric_parse_rate":
                    min_rate = assertion.get("min_rate", 0.99)
                    if not isinstance(min_rate, (int, float)) or isinstance(min_rate, bool) or not 0.0 <= float(min_rate) <= 1.0:
                        fail("invalid_assertion", "min_rate must be a number between 0 and 1", assertion=str(assertion)[:100])
                    rates = {}
                    for column in columns:
                        audit = audit_column(frame, infer_contract(frame[column], column))
                        rates[column] = audit["parse_rate"]
                    ok = all(rate >= float(min_rate) for rate in rates.values())
                    results.append({"kind": kind, "ok": ok, "columns": columns, "parse_rates": rates, "min_rate": float(min_rate)})
                elif kind == "dtype_is":
                    target = assertion.get("dtype")
                    if target not in {"string", "int64", "decimal", "boolean", "datetime"}:
                        fail("invalid_assertion", "dtype must be one of string, int64, decimal, boolean, datetime", assertion=str(assertion)[:100])
                    dtypes = {column: str(frame[column].dtype) for column in columns}
                    checks = {}
                    for column in columns:
                        series = frame[column]
                        if target == "datetime":
                            values = [value for value in series.tolist() if not (value is None or value is pd.NA)]
                            checks[column] = all(isinstance(value, (dt.datetime, pd.Timestamp)) for value in values)
                        elif target == "int64":
                            checks[column] = "Int64" in dtypes[column] or dtypes[column].startswith("int")
                        elif target == "boolean":
                            checks[column] = dtypes[column] == "boolean" or dtypes[column] == "bool"
                        else:
                            checks[column] = dtypes[column] == "object"
                    results.append({"kind": kind, "ok": all(checks.values()), "columns": columns, "dtype": target, "dtypes": dtypes})
                elif kind == "no_sentinels":
                    found = {}
                    for column in columns:
                        values = [value for value in frame[column].tolist() if isinstance(value, str)]
                        count = sum(1 for value in values if sentinel_key(value) is not None)
                        count += len(sentinel_with_suffix(frame[column]))
                        if count:
                            found[column] = count
                    results.append({"kind": kind, "ok": not found, "columns": columns, "found": found})
                else:
                    found = {}
                    for column in columns:
                        groups = {}
                        for value in frame[column].tolist():
                            if not isinstance(value, str) or value.strip() == "":
                                continue
                            key = re.sub(r"\s+", " ", value.strip().casefold())
                            groups.setdefault(key, set()).add(value)
                        variants = {key: sorted(values)[:5] for key, values in groups.items() if len(values) > 1}
                        if variants:
                            found[column] = variants
                    results.append({"kind": kind, "ok": not found, "columns": columns, "variants": found})
            elif kind == "row_delta_eq":
                require_exact_keys(assertion, {"kind", "value"}, "verify assertion")
                value = assertion.get("value")
                if not isinstance(value, int) or isinstance(value, bool):
                    fail("invalid_assertion", "row_delta_eq needs an integer row delta", assertion=str(assertion)[:100])
                if import_version is None:
                    results.append({"kind": kind, "ok": False, "error": "import_version_unavailable"})
                    continue
                baseline = len(self._state(import_version).frame)
                delta = len(frame) - baseline
                results.append({"kind": kind, "ok": delta == value, "value": value, "actual_delta": delta, "baseline_version": import_version})
            elif kind == "protected_unchanged":
                require_exact_keys(assertion, {"kind", "columns"}, "verify assertion")
                columns = assertion.get("columns")
                if not isinstance(columns, list) or not columns or any(not isinstance(column, str) for column in columns):
                    fail("invalid_assertion", "columns must be a non-empty string list", assertion=str(assertion)[:100])
                if import_version is None:
                    results.append({"kind": kind, "ok": False, "error": "import_version_unavailable"})
                    continue
                baseline = self._state(import_version).frame
                changed = []
                for column in columns:
                    if column not in frame.columns or column not in baseline.columns:
                        changed.append(column)
                        continue
                    left = sha256_json([canonical_cell(value) for value in baseline[column].tolist()])
                    right = sha256_json([canonical_cell(value) for value in frame[column].tolist()])
                    if left != right:
                        changed.append(column)
                results.append({"kind": kind, "ok": not changed, "columns": columns, "changed": changed, "baseline_version": import_version})
            else:
                fail(
                    "invalid_assertion",
                    "unsupported verify assertion; supported kinds are "
                    "row_count_leq, unique, no_nulls, columns_exist, numeric_parse_rate, "
                    "no_sentinels, no_case_variants, dtype_is, row_delta_eq, protected_unchanged",
                    assertion=str(assertion)[:100],
                )
        data_sha = table_hash(frame)
        for index, item in enumerate(results):
            item["assertion_id"] = "va_" + sha256_json({
                "version": target_version,
                "data_sha256": data_sha,
                "kind": item.get("kind"),
                "columns": item.get("columns"),
                "value": item.get("value"),
                "index": index,
            })[:16]
        all_passed = all(item["ok"] for item in results)
        self.workspace.append_verify_record(
            version=target_version,
            data_sha256=data_sha,
            assertions_sha256=sha256_json(assertions),
            assertion_count=len(results),
            ok=all_passed,
            failed_count=sum(1 for item in results if not item["ok"]),
            run_id=self.run_id,
        )
        return {
            "version": target_version,
            "ok": all_passed,
            "results": results,
            "verification_scope": {
                "kind": "assertions_only",
                "assertion_count": len(results),
                "does_not_establish": "passing these assertions is not a clean-data certificate; unasserted cells and issues outside the supported assertions are outside this result",
                "not_assertable": [
                    "that a value is correct",
                    "that a distribution is the true one",
                    "that a flagged row is really an error",
                    "that an imputed value is plausible",
                ],
            },
            "content_verified": True,
            "oracle_visible": False,
        }
