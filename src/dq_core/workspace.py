from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .contracts import ENGINE_VERSION, OPSET_VERSION, PROTOCOL_VERSION, VERSION_ID
from .errors import fail
from .patch import PATCH_FILE, PatchArtifact, read_patch, write_patch
from .table import DataState, diff_frames, from_csv, read_parquet, table_hash, write_parquet
from .util import atomic_write_json, atomic_write_bytes, file_lock, new_id, read_json, safe_join, sha256_file, sha256_json, utc_now_iso


EMPTY_DIFF_SCHEMA = pa.schema([
    ("kind", pa.string()),
    ("rid", pa.int64()),
    ("column", pa.string()),
    ("before", pa.string()),
    ("after", pa.string()),
])


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.meta_path = safe_join(self.root, "workspace.json")
        self.event_path = safe_join(self.root, "store/events.jsonl")
        self.lock_path = safe_join(self.root, ".state/store.lock")

    @classmethod
    def create(cls, root: Path, source_csv: Path, dataset_id: str | None = None, protected_columns: list[str] | None = None) -> "Workspace":
        root = Path(root).resolve()
        source_csv = Path(source_csv).resolve()
        if root.exists() and any(root.iterdir()):
            fail("workspace_not_empty", "workspace directory must be absent or empty", root=str(root))
        if source_csv == root or root in source_csv.parents:
            fail("invalid_source", "source file must be outside the workspace root")
        workspace = cls(root)
        for relative in ("input", "store/versions", "runs", ".state"):
            safe_join(workspace.root, relative).mkdir(parents=True, exist_ok=True)
        input_path = safe_join(workspace.root, "input/source.csv")
        source_hash = sha256_file(source_csv)
        shutil.copyfile(source_csv, input_path)
        if sha256_file(input_path) != source_hash:
            fail("copy_corrupt", "input copy hash differs from source")
        state = from_csv(input_path)
        empty_table = pa.Table.from_pylist([], schema=EMPTY_DIFF_SCHEMA)
        base_manifest = workspace.write_version(
            state=state,
            kind="base",
            parent_version=None,
            plan_hash="base",
            diff_table=empty_table,
            input_sha256=source_hash,
        )
        dataset_id = dataset_id or f"ds_{source_hash[:12]}"
        protected = []
        for name in (protected_columns or []):
            if not isinstance(name, str) or not name or len(name) > 128:
                fail("invalid_protected_column", "protected column names must be non-empty strings")
            if name not in protected:
                protected.append(name)
        meta = {
            "dataset_id": dataset_id,
            "protected_columns": protected,
            "format": "csv",
            "source_sha256": source_hash,
            "base_version": base_manifest["version_id"],
            "created_at": utc_now_iso(),
            "protocol_version": PROTOCOL_VERSION,
            "engine_version": ENGINE_VERSION,
            "opset_version": OPSET_VERSION,
        }
        atomic_write_json(workspace.meta_path, meta)
        workspace.append_event({
            "event": "INIT",
            "version": base_manifest["version_id"],
            "actor": "system",
            "reason": "ingest",
        })
        return workspace

    @classmethod
    def open(cls, root: Path) -> "Workspace":
        workspace = cls(root)
        if not workspace.meta_path.exists():
            fail("workspace_not_found", "workspace.json is missing", root=str(workspace.root))
        meta = read_json(workspace.meta_path)
        if meta.get("protocol_version") != PROTOCOL_VERSION:
            fail("protocol_mismatch", "workspace protocol version is not supported")
        return workspace

    def meta(self) -> dict[str, Any]:
        return read_json(self.meta_path)

    def dataset_id(self) -> str:
        return str(self.meta()["dataset_id"])

    def protected_columns(self) -> list[str]:
        value = self.meta().get("protected_columns")
        if not isinstance(value, list):
            return []
        return [str(item) for item in value]

    def input_path(self) -> Path:
        return safe_join(self.root, "input/source.csv")

    def source_sha256(self) -> str:
        path = self.input_path()
        if not path.exists():
            fail("raw_missing", "input copy is missing")
        actual = sha256_file(path)
        expected = self.meta()["source_sha256"]
        if actual != expected:
            fail("raw_modified", "input copy hash differs from ingest hash", expected=expected, actual=actual)
        return actual

    def events(self) -> list[dict[str, Any]]:
        if not self.event_path.exists():
            return []
        entries = []
        with self.event_path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError as error:
                    fail("event_log_corrupt", "event log contains invalid JSON", line=line_number, error=str(error))
        self._validate_event_chain(entries)
        return entries

    def _validate_event_chain(self, entries: list[dict[str, Any]]) -> str | None:
        head: str | None = None
        previous_hash = "GENESIS"
        for index, record in enumerate(entries, start=1):
            if record.get("seq") != index:
                fail("event_log_inconsistent", "event sequence is not contiguous", expected=index, actual=record.get("seq"))
            if record.get("prev_hash") != previous_hash:
                fail("event_log_inconsistent", "event hash chain is broken", seq=index)
            body = {key: value for key, value in record.items() if key != "event_hash"}
            if record.get("event_hash") != sha256_json(body):
                fail("event_log_inconsistent", "event hash does not match its content", seq=index)
            previous_hash = record["event_hash"]
            event = record.get("event")
            if event == "INIT":
                version = record.get("version")
                if index != 1 or head is not None:
                    fail("event_log_inconsistent", "INIT must be the first and only initial event")
                manifest = self.validate_version(version)
                if manifest.get("parent_version") is not None or manifest.get("kind") != "base":
                    fail("event_log_inconsistent", "INIT must point to a base version")
                head = version
            elif event == "COMMIT":
                if head is None or record.get("from") != head or record.get("to") != record.get("version"):
                    fail("event_log_inconsistent", "COMMIT does not continue the current HEAD", seq=index)
                version = record.get("to")
                manifest = self.validate_version(version)
                if manifest.get("parent_version") != head or manifest.get("kind") != "commit":
                    fail("event_log_inconsistent", "COMMIT points to a version with the wrong parent or kind", seq=index)
                head = version
            elif event == "HEAD_MOVED":
                if head is None:
                    fail("event_log_inconsistent", "HEAD_MOVED appears before INIT")
                target = record.get("to")
                self.validate_version(target)
                if not self.is_ancestor(target, head):
                    fail("event_log_inconsistent", "HEAD_MOVED target is not an ancestor of the current HEAD", seq=index)
                head = target
            elif event == "VERIFY":
                if head is None:
                    fail("event_log_inconsistent", "VERIFY appears before INIT")
                target = record.get("version")
                target_manifest = self.validate_version(target)
                if not isinstance(record.get("data_sha256"), str) or len(record["data_sha256"]) != 64:
                    fail("event_log_inconsistent", "VERIFY has an invalid data hash", seq=index)
                if record["data_sha256"] != target_manifest.get("data_sha256"):
                    fail("event_log_inconsistent", "VERIFY data hash does not match the target version", seq=index)
                if not isinstance(record.get("assertions_sha256"), str) or len(record["assertions_sha256"]) != 64:
                    fail("event_log_inconsistent", "VERIFY has an invalid assertion hash", seq=index)
                if not isinstance(record.get("assertion_count"), int) or isinstance(record.get("assertion_count"), bool) or record["assertion_count"] < 1:
                    fail("event_log_inconsistent", "VERIFY has an invalid assertion count", seq=index)
                if not isinstance(record.get("failed_count"), int) or isinstance(record.get("failed_count"), bool) or record["failed_count"] < 0:
                    fail("event_log_inconsistent", "VERIFY has an invalid failed count", seq=index)
                if not isinstance(record.get("ok"), bool):
                    fail("event_log_inconsistent", "VERIFY has an invalid result", seq=index)
                if record["failed_count"] > record["assertion_count"]:
                    fail("event_log_inconsistent", "VERIFY failed_count exceeds assertion_count", seq=index)
                if record["ok"] != (record["failed_count"] == 0):
                    fail("event_log_inconsistent", "VERIFY result disagrees with failed_count", seq=index)
            else:
                fail("event_log_inconsistent", "unknown event type", seq=index, event=str(event))
        return head

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        self.validate_version(ancestor)
        self.validate_version(descendant)
        seen: set[str] = set()
        current: str | None = descendant
        while current is not None:
            if current in seen:
                fail("version_cycle", "version parent chain contains a cycle", version=current)
            seen.add(current)
            if current == ancestor:
                return True
            current = self.validate_version(current).get("parent_version")
        return False

    def current_head(self) -> str:
        entries = self.events()
        if not entries:
            fail("missing_head", "workspace has no HEAD event")
        version = None
        for record in reversed(entries):
            event = record.get("event")
            if event == "INIT":
                version = record.get("version")
                break
            if event in {"COMMIT", "HEAD_MOVED"}:
                version = record.get("to")
                break
        if not isinstance(version, str) or not VERSION_ID.match(version):
            fail("invalid_head", "HEAD event does not contain a valid version")
        self.validate_version(version)
        return version

    def append_event(self, event: dict[str, Any]) -> dict[str, Any]:
        with file_lock(self.lock_path):
            return self._append_event_unlocked(event)

    def append_verify_record(
        self,
        version: str,
        data_sha256: str,
        assertions_sha256: str,
        assertion_count: int,
        ok: bool,
        failed_count: int,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        record = {
            "event": "VERIFY",
            "version": version,
            "data_sha256": data_sha256,
            "assertions_sha256": assertions_sha256,
            "assertion_count": assertion_count,
            "ok": ok,
            "failed_count": failed_count,
            "actor": "human" if run_id is None else "agent",
        }
        if run_id is not None:
            record["run_id"] = run_id
        return self.append_event(record)

    def verify_records(self, version: str) -> list[dict[str, Any]]:
        return [
            record
            for record in self.events()
            if record.get("event") == "VERIFY" and record.get("version") == version
        ]

    def _append_event_unlocked(self, event: dict[str, Any]) -> dict[str, Any]:
        entries = self.events()
        record = dict(event)
        record["seq"] = len(entries) + 1
        record["at"] = utc_now_iso()
        record["prev_hash"] = entries[-1]["event_hash"] if entries else "GENESIS"
        record["event_hash"] = sha256_json(record)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.event_path.parent.mkdir(parents=True, exist_ok=True)
        with self.event_path.open("ab") as handle:
            handle.write(line.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        return record

    def version_dir(self, version: str) -> Path:
        if not isinstance(version, str) or not VERSION_ID.match(version):
            fail("invalid_version", "invalid version identifier", version=str(version))
        return safe_join(self.root, f"store/versions/{version}")

    def validate_version(self, version: str) -> dict[str, Any]:
        directory = self.version_dir(version)
        complete_path = directory / "complete.json"
        manifest_path = directory / "manifest.json"
        data_path = directory / "data.parquet"
        diff_path = directory / "diff.parquet"
        if not directory.exists() or not complete_path.exists():
            fail("incomplete_version", "version is missing complete marker", version=version)
        complete = read_json(complete_path)
        manifest = read_json(manifest_path)
        if complete.get("version_id") != version or manifest.get("version_id") != version:
            fail("corrupt_version", "version identifiers disagree")
        if sha256_file(manifest_path) != complete.get("manifest_sha256"):
            fail("corrupt_version", "manifest hash mismatch", version=version)
        if sha256_file(data_path) != complete.get("data_file_sha256"):
            fail("corrupt_version", "data file hash mismatch", version=version)
        if diff_path.exists() and sha256_file(diff_path) != complete.get("diff_file_sha256"):
            fail("corrupt_version", "diff file hash mismatch", version=version)
        patch_meta = manifest.get("patch")
        patch_path = directory / PATCH_FILE
        if patch_meta is not None:
            if not isinstance(patch_meta, dict) or not isinstance(patch_meta.get("sha256"), str):
                fail("corrupt_version", "manifest patch block is invalid", version=version)
            if not patch_path.is_file():
                fail("incomplete_version", "version is missing patch.parquet", version=version)
            if sha256_file(patch_path) != complete.get("patch_file_sha256"):
                fail("corrupt_version", "patch file hash mismatch", version=version)
            try:
                patch_file_meta = pq.read_metadata(patch_path)
            except (OSError, pa.ArrowException, ValueError) as error:
                fail("corrupt_version", "patch file cannot be read", version=version, error=str(error)[:200])
            metadata = patch_file_meta.metadata or {}
            recorded = metadata.get(b"dq_patch_sha256")
            if recorded != patch_meta["sha256"].encode("ascii"):
                fail("corrupt_version", "patch logical hash metadata mismatch", version=version)
            raw_header = metadata.get(b"dq_patch_header")
            if not raw_header:
                fail("corrupt_version", "patch header metadata is missing", version=version)
            try:
                header = json.loads(raw_header.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                fail("corrupt_version", "patch header metadata is not valid JSON", version=version)
            if header.get("cell_count") != patch_file_meta.num_rows:
                fail("corrupt_version", "patch cell count differs from the file", version=version)
        if manifest.get("data_sha256") != complete.get("data_sha256"):
            fail("corrupt_version", "manifest data hash mismatch", version=version)
        return manifest

    def manifest(self, version: str | None = None) -> dict[str, Any]:
        return self.validate_version(version or self.current_head())

    def load_version(self, version: str | None = None) -> DataState:
        version = version or self.current_head()
        manifest = self.validate_version(version)
        frame = read_parquet(self.version_dir(version) / "data.parquet")
        if table_hash(frame) != manifest["data_sha256"]:
            fail("corrupt_version", "loaded table hash differs from manifest", version=version)
        return DataState(frame=frame, schema=dict(manifest["schema"]))

    def patch(self, version: str | None = None) -> PatchArtifact:
        version = version or self.current_head()
        manifest = self.validate_version(version)
        patch_meta = manifest.get("patch")
        if not isinstance(patch_meta, dict) or not isinstance(patch_meta.get("sha256"), str):
            fail("patch_missing", "this version has no patch artifact", version=version)
        artifact = read_patch(self.version_dir(version) / PATCH_FILE)
        if artifact.sha256 != patch_meta["sha256"]:
            fail("patch_hash_mismatch", "patch logical hash differs from the manifest", version=version)
        if artifact.cell_count != patch_meta.get("cell_count"):
            fail("patch_hash_mismatch", "patch cell count differs from the manifest", version=version)
        return artifact

    def _version_id(self, parent_version: str | None, parent_manifest_hash: str | None, input_sha256: str, plan_hash: str, data_sha256: str, kind: str) -> str:
        payload = {
            "kind": kind,
            "protocol_version": PROTOCOL_VERSION,
            "engine_version": ENGINE_VERSION,
            "opset_version": OPSET_VERSION,
            "parent_version": parent_version,
            "parent_manifest_sha256": parent_manifest_hash,
            "input_sha256": input_sha256,
            "plan_hash": plan_hash,
            "data_sha256": data_sha256,
        }
        return "v_" + sha256_json(payload)[:24]

    def write_version(self, state: DataState, kind: str, parent_version: str | None, plan_hash: str, diff_table: pa.Table, input_sha256: str, expected_head: str | None = None, patch_artifact: PatchArtifact | None = None) -> dict[str, Any]:
        data_sha256 = table_hash(state.frame)
        parent_manifest_hash = None
        if parent_version is not None:
            parent_manifest_hash = sha256_file(self.version_dir(parent_version) / "manifest.json")
        version = self._version_id(parent_version, parent_manifest_hash, input_sha256, plan_hash, data_sha256, kind)

        def ensure_commit_event(manifest: dict[str, Any]) -> None:
            if kind == "base":
                return
            if expected_head is None:
                fail("expected_head_required", "commit writes require an expected HEAD")
            if manifest.get("parent_version") != expected_head:
                fail("version_conflict", "existing version has a different parent", expected=expected_head, actual=manifest.get("parent_version"))
            current = self.current_head()
            if current == version:
                return
            if current != expected_head:
                fail("version_conflict", "HEAD changed before the commit event", expected=expected_head, actual=current)
            self._append_event_unlocked({
                "event": "COMMIT",
                "version": version,
                "from": expected_head,
                "to": version,
                "actor": "kernel",
                "reason": kind,
            })

        with file_lock(self.lock_path):
            if expected_head is not None:
                current = self.current_head()
                if current != expected_head:
                    fail("version_conflict", "HEAD changed before the write", expected=expected_head, actual=current)
            directory = self.version_dir(version)
            if directory.exists():
                manifest = self.validate_version(version)
                if patch_artifact is not None and not manifest.get("patch"):
                    fail("version_patch_conflict", "an existing version has no patch artifact", version=version)
                ensure_commit_event(manifest)
                return manifest
            if self.meta_path.exists():
                self.source_sha256()
            elif sha256_file(self.input_path()) != input_sha256:
                fail("raw_modified", "input copy changed during ingest")
            sequence = len([path for path in (self.root / "store" / "versions").iterdir() if path.is_dir() and (path / "complete.json").exists()]) + 1
            temp_dir = self.root / "store" / "versions" / f".tmp-{uuid.uuid4().hex}"
            temp_dir.mkdir(parents=True)
            data_path = temp_dir / "data.parquet"
            diff_path = temp_dir / "diff.parquet"
            manifest_path = temp_dir / "manifest.json"
            complete_path = temp_dir / "complete.json"
            patch_path = temp_dir / PATCH_FILE
            write_parquet(state.frame, data_path)
            pq.write_table(diff_table, diff_path, compression="zstd")
            if patch_artifact is not None:
                write_patch(patch_path, patch_artifact)
            manifest = {
                "protocol_version": PROTOCOL_VERSION,
                "engine_version": ENGINE_VERSION,
                "opset_version": OPSET_VERSION,
                "version_id": version,
                "sequence": sequence,
                "kind": kind,
                "parent_version": parent_version,
                "parent_manifest_sha256": parent_manifest_hash,
                "input_sha256": input_sha256,
                "plan_hash": plan_hash,
                "data_sha256": data_sha256,
                "row_count": state.row_count,
                "columns": state.columns,
                "schema": state.schema,
                "created_at": utc_now_iso(),
            }
            if patch_artifact is not None:
                manifest["patch"] = {
                    "schema_version": patch_artifact.header["patch_schema_version"],
                    "canon_version": patch_artifact.header["canon_version"],
                    "sha256": patch_artifact.sha256,
                    "cell_count": patch_artifact.cell_count,
                    "steps": patch_artifact.header["steps"],
                }
            atomic_write_json(manifest_path, manifest)
            complete = {
                "version_id": version,
                "data_sha256": data_sha256,
                "data_file_sha256": sha256_file(data_path),
                "diff_file_sha256": sha256_file(diff_path),
                "manifest_sha256": sha256_file(manifest_path),
                "completed_at": utc_now_iso(),
            }
            if patch_artifact is not None:
                complete["patch_file_sha256"] = sha256_file(patch_path)
            atomic_write_json(complete_path, complete)
            try:
                os.replace(temp_dir, directory)
            except FileExistsError:
                if not directory.exists():
                    raise
                shutil.rmtree(temp_dir, ignore_errors=True)
                manifest = self.validate_version(version)
                ensure_commit_event(manifest)
                return manifest
            manifest = self.validate_version(version)
            ensure_commit_event(manifest)
            return manifest

    def write_commit(self, state: DataState, parent_version: str, plan_hash: str, diff_table: pa.Table, input_sha256: str, expected_head: str | None = None, patch_artifact: PatchArtifact | None = None) -> dict[str, Any]:
        return self.write_version(state, "commit", parent_version, plan_hash, diff_table, input_sha256, expected_head=expected_head or parent_version, patch_artifact=patch_artifact)

    def revert(self, target_version: str, reason: str, actor: str) -> dict[str, Any]:
        self.validate_version(target_version)
        with file_lock(self.lock_path):
            current = self.current_head()
            if target_version == current:
                fail("revert_noop", "target version is already HEAD")
            if not self.is_ancestor(target_version, current):
                fail("revert_not_ancestor", "revert target is not an ancestor of the current HEAD", target=target_version, current=current)
            return self._append_event_unlocked({
                "event": "HEAD_MOVED",
                "from": current,
                "to": target_version,
                "actor": actor,
                "reason": reason,
            })

    def list_versions(self) -> list[dict[str, Any]]:
        versions_root = self.root / "store" / "versions"
        manifests = []
        for directory in sorted(versions_root.iterdir(), key=lambda path: path.name):
            if not directory.is_dir() or directory.name.startswith(".tmp-"):
                continue
            if not (directory / "complete.json").exists():
                continue
            try:
                manifests.append(self.validate_version(directory.name))
            except Exception:
                continue
        return manifests
