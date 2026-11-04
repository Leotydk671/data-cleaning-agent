from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .errors import fail
from .export import export_dataset as write_export
from .patch import PATCH_FILE, read_patch_bytes
from .session import AgentSession, HostApprovalBroker
from .table import table_hash
from .util import atomic_write_bytes, file_lock, read_json, safe_join, sha256_bytes, sha256_json
from .workspace import Workspace


@dataclass(frozen=True)
class ValidatedPreview:
    proposal: dict[str, Any]
    artifacts: dict[str, str]
    summary: dict[str, Any]
    diff_rows: list[dict[str, Any]]
    data_hash: str


class HostControl:
    """Trusted host-side operations that are never exposed to the model."""

    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def status(self) -> dict[str, Any]:
        """Read-only workspace state for a human-facing shell, never a model tool."""
        versions = [
            {
                "version": item["version_id"],
                "kind": item.get("kind"),
                "parent": item.get("parent_version"),
            }
            for item in self.workspace.list_versions()
        ]
        return {
            "workspace": str(self.workspace.root),
            "dataset_id": self.workspace.dataset_id(),
            "head": self.workspace.current_head(),
            "versions": versions,
            "event_count": len(self.workspace.events()),
        }

    def _validated_preview(self, session: AgentSession, proposal_id: str) -> ValidatedPreview:
        proposal = session._proposal(proposal_id)
        preview_dir = safe_join(session.run_dir, f"previews/{proposal_id}")
        complete_path = safe_join(preview_dir, "complete.json")
        if not complete_path.exists():
            fail("preview_incomplete", "proposal has no complete preview", proposal_id=proposal_id)
        try:
            complete = read_json(complete_path)
        except (OSError, ValueError) as error:
            fail("preview_incomplete", "preview marker cannot be read", proposal_id=proposal_id, error=str(error)[:200])
        if (
            not isinstance(complete, dict)
            or complete.get("complete") is not True
            or complete.get("proposal_id") != proposal_id
            or complete.get("preview_hash") != proposal["preview_hash"]
        ):
            fail("preview_incomplete", "preview marker does not match the proposal", proposal_id=proposal_id)
        names = {"data.parquet", "diff.parquet", "summary.json", PATCH_FILE}
        artifacts = complete.get("artifacts")
        if not isinstance(artifacts, dict) or set(artifacts) != names:
            fail("preview_incomplete", "preview marker has no complete artifact hash set", proposal_id=proposal_id)
        verified: dict[str, str] = {}
        summary_payload: dict[str, Any] | None = None
        diff_rows: list[dict[str, Any]] = []
        data_hash = ""
        for name in sorted(names):
            path = safe_join(preview_dir, name)
            if not path.is_file():
                fail("preview_incomplete", "preview artifact is missing", proposal_id=proposal_id, artifact=name)
            try:
                payload = path.read_bytes()
            except OSError as error:
                fail("preview_incomplete", "preview artifact cannot be read", proposal_id=proposal_id, artifact=name, error=str(error)[:200])
            actual = sha256_bytes(payload)
            if not isinstance(artifacts[name], str) or actual != artifacts[name]:
                fail("preview_incomplete", "preview artifact content does not match its recorded hash", proposal_id=proposal_id, artifact=name)
            if name == "summary.json":
                try:
                    summary_payload = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as error:
                    fail("preview_incomplete", "preview summary is not valid JSON", proposal_id=proposal_id, error=str(error)[:200])
                expected_summary = {
                    "diff_summary": proposal["diff_summary"],
                    "step_stats": proposal["step_summary"],
                    "flags": proposal["flags"],
                    "risk": proposal["risk"],
                    "impact": proposal["impact"],
                }
                if summary_payload != expected_summary:
                    fail("preview_incomplete", "preview summary differs from the validated proposal", proposal_id=proposal_id)
            elif name == "data.parquet":
                frame = pq.read_table(pa.BufferReader(payload)).to_pandas()
                data_hash = table_hash(frame)
                if data_hash != proposal["preview_data_sha256"]:
                    fail("preview_incomplete", "preview data does not match the approved table content", proposal_id=proposal_id)
            elif name == "diff.parquet":
                diff_rows = pq.read_table(pa.BufferReader(payload)).to_pylist()
                if sha256_json(diff_rows) != proposal["preview_diff_sha256"]:
                    fail("preview_incomplete", "preview diff does not match the approved diff content", proposal_id=proposal_id)
            elif name == PATCH_FILE:
                artifact = read_patch_bytes(payload)
                if artifact.sha256 != proposal.get("patch_sha256"):
                    fail("preview_incomplete", "preview patch does not match the approved patch hash", proposal_id=proposal_id)
                header = artifact.header
                if (
                    header.get("base_version") != proposal["base_version"]
                    or header.get("plan_hash") != proposal["plan_hash"]
                    or header.get("result_data_sha256") != proposal["preview_data_sha256"]
                ):
                    fail("preview_incomplete", "preview patch is not bound to this proposal", proposal_id=proposal_id)
                if artifact.cell_count != proposal.get("patch_cell_count"):
                    fail("preview_incomplete", "preview patch cell count differs from the proposal", proposal_id=proposal_id)
            verified[name] = actual
        if summary_payload is None:
            fail("preview_incomplete", "preview summary was not loaded", proposal_id=proposal_id)
        return ValidatedPreview(
            proposal=proposal,
            artifacts=verified,
            summary=summary_payload,
            diff_rows=diff_rows,
            data_hash=data_hash,
        )

    def proposal_summary(self, session: AgentSession, proposal_id: str) -> dict[str, Any]:
        preview = self._validated_preview(session, proposal_id)
        summary = HostApprovalBroker(self.workspace).summary(preview.proposal)
        summary["preview_artifacts"] = preview.artifacts
        summary["preview_artifacts_verified"] = True
        return summary

    def diff_view(self, session: AgentSession, proposal_id: str) -> dict[str, Any]:
        preview = self._validated_preview(session, proposal_id)
        summary = HostApprovalBroker(self.workspace).summary(preview.proposal)
        return {
            "summary": summary,
            "preview_hash": preview.proposal["preview_hash"],
            "preview_artifacts": preview.artifacts,
            "preview_artifacts_verified": True,
            "data_hash": preview.data_hash,
            "diff_rows": preview.diff_rows,
            "diff_row_count": len(preview.diff_rows),
        }

    def export_preview_diff(
        self,
        session: AgentSession,
        proposal_id: str,
        expected_preview_hash: str,
    ) -> dict[str, Any]:
        if (
            not isinstance(expected_preview_hash, str)
            or len(expected_preview_hash) != 64
            or any(character not in "0123456789abcdef" for character in expected_preview_hash)
        ):
            fail("invalid_preview_hash", "expected_preview_hash must be a full 64-character lowercase hash")
        preview = self._validated_preview(session, proposal_id)
        self._check_expected_preview(preview, expected_preview_hash)
        lines = [
            "# dq preview diff v1",
            f"# proposal_id: {preview.proposal['proposal_id']}",
            f"# preview_hash: {preview.proposal['preview_hash']}",
            "# Values below are JSON-quoted so control characters cannot alter this file's structure.",
        ]
        for row in preview.diff_rows:
            kind = str(row.get("kind"))
            rid = row.get("rid")
            column = row.get("column")
            location = f"row={rid}" if rid is not None else f"column={json.dumps(column, ensure_ascii=False)}"
            lines.append("")
            lines.append(f"@@ {kind} {location} @@")
            if row.get("before") is not None:
                lines.append("- " + json.dumps(row.get("before"), ensure_ascii=False))
            if row.get("after") is not None:
                lines.append("+ " + json.dumps(row.get("after"), ensure_ascii=False))
        text = "\n".join(lines) + "\n"
        relative = f".state/previews/preview-{proposal_id}-{expected_preview_hash[:12]}.diff.txt"
        path = safe_join(self.workspace.root, relative)
        atomic_write_bytes(path, text.encode("utf-8"))
        return {
            "ok": True,
            "path": str(path),
            "preview_hash": preview.proposal["preview_hash"],
            "file_sha256": sha256_bytes(text.encode("utf-8")),
            "bytes": len(text.encode("utf-8")),
            "lines": len(text.splitlines()),
        }

    def _check_expected_preview(self, preview: ValidatedPreview, expected_preview_hash: str | None) -> None:
        if expected_preview_hash is not None and expected_preview_hash != preview.proposal["preview_hash"]:
            fail("preview_changed", "preview changed after it was displayed", proposal_id=preview.proposal["proposal_id"])

    def _check_expected_summary(self, preview: ValidatedPreview, expected_proposal_summary_sha256: str | None) -> None:
        if expected_proposal_summary_sha256 is None:
            return
        actual = sha256_json(HostApprovalBroker(self.workspace).summary(preview.proposal))
        if expected_proposal_summary_sha256 != actual:
            fail(
                "approval_view_stale",
                "the displayed approval summary no longer matches the proposal",
                proposal_id=preview.proposal["proposal_id"],
            )

    def approve(self, session: AgentSession, proposal_id: str, approver: str = "user", ttl_seconds: int | None = None, expected_preview_hash: str | None = None, expected_proposal_summary_sha256: str | None = None) -> str:
        preview = self._validated_preview(session, proposal_id)
        self._check_expected_preview(preview, expected_preview_hash)
        self._check_expected_summary(preview, expected_proposal_summary_sha256)
        return HostApprovalBroker(self.workspace).approve(
            preview.proposal,
            approver=approver,
            ttl_seconds=session.policy.approval_ttl_seconds if ttl_seconds is None else ttl_seconds,
            preview_artifacts=preview.artifacts,
        )

    def approve_and_commit(self, session: AgentSession, proposal_id: str, approver: str = "user", ttl_seconds: int | None = None, expected_preview_hash: str | None = None, expected_proposal_summary_sha256: str | None = None) -> dict[str, Any]:
        preview = self._validated_preview(session, proposal_id)
        self._check_expected_preview(preview, expected_preview_hash)
        self._check_expected_summary(preview, expected_proposal_summary_sha256)
        if not preview.proposal["needs_approval"]:
            return session.commit_plan(proposal_id)
        token = HostApprovalBroker(self.workspace).approve(
            preview.proposal,
            approver=approver,
            ttl_seconds=session.policy.approval_ttl_seconds if ttl_seconds is None else ttl_seconds,
            preview_artifacts=preview.artifacts,
        )
        return session.commit_plan(proposal_id, token)

    def commit(self, session: AgentSession, proposal_id: str, expected_preview_hash: str | None = None) -> dict[str, Any]:
        preview = self._validated_preview(session, proposal_id)
        self._check_expected_preview(preview, expected_preview_hash)
        if preview.proposal["needs_approval"]:
            fail("approval_required", "proposal requires human approval; use the approve command", proposal_id=proposal_id)
        return session.commit_plan(proposal_id)

    def patch_summary(self, version: str | None = None) -> dict[str, Any]:
        artifact = self.workspace.patch(version)
        header = artifact.header
        return {
            "ok": True,
            "version": version or self.workspace.current_head(),
            "sha256": artifact.sha256,
            "cell_count": artifact.cell_count,
            "schema_version": header.get("patch_schema_version"),
            "canon_version": header.get("canon_version"),
            "base_version": header.get("base_version"),
            "plan_hash": header.get("plan_hash"),
            "result_data_sha256": header.get("result_data_sha256"),
            "steps": header.get("steps"),
        }

    def export_dataset(
        self,
        output: str | Path,
        *,
        report: str | Path | None = None,
        waivers: list[str] | None = None,
        waiver_reason: str | None = None,
    ) -> dict[str, Any]:
        """Write a transport export after the host-side gate. Never a model tool."""
        return write_export(self.workspace, output, report=report, waivers=waivers, waiver_reason=waiver_reason)

    def revert(self, target_version: str, reason: str = "user requested", actor: str = "user") -> dict[str, Any]:
        if actor == "agent":
            fail("host_required", "agent cannot move HEAD directly")
        with file_lock(self.workspace.root / ".state" / "commit.lock"):
            event = self.workspace.revert(target_version, reason, actor)
        return {"ok": True, "event": event, "version": target_version}
