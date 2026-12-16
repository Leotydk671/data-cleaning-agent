"""dq.bridge.v0: one-shot transport between the Node host and dq_core.

Contract:

* one process handles exactly one request;
* the request is one UTF-8 JSON object on stdin;
* exactly one JSON object is written to stdout, followed by a newline;
* exit code 0 means "the bridge ran"; failures are reported inside the
  envelope, so the host must read `ok`, not only the exit code;
* exit code 1 is reserved for a bridge that could not finish at all.

Cross-call state lives on disk and is keyed by run_id, which the host keeps
stable for a whole conversation. Nothing else survives between processes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from .errors import DQError, fail
from .host import HostControl
from .session import AgentSession
from .workspace import Workspace
from .worker import handle_request

BRIDGE_VERSION = "dq.bridge.v0"
RUN_ID_PATTERN = re.compile(r"^run_[A-Za-z0-9_\-]{1,64}$")
REQUEST_KEYS = {"bridge_version", "request_id", "kind", "run_id", "timeout_ms", "trace_id", "payload"}
APPROVAL_KEYS = {"proposal_id", "approver", "expected_preview_hash", "expected_proposal_summary_sha256"}
EXPORT_KEYS = {"proposal_id", "expected_preview_hash"}
EXPORT_DATASET_KEYS = {"output", "report", "waivers", "waiver_reason"}
REVERT_KEYS = {"target_version", "reason", "actor"}
USER_DECISION_KEYS = {"question_id", "question", "answer_text", "option_index", "option_label", "option_effect", "column", "kind", "lower", "upper", "replacement", "source"}


def _exact_keys(value: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        fail("unknown_field", f"unknown field in {where}", fields=sorted(unknown))


def validate_bridge_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        fail("invalid_bridge_request", "bridge request must be an object")
    _exact_keys(payload, REQUEST_KEYS, "bridge request")
    if payload.get("bridge_version") != BRIDGE_VERSION:
        fail("bridge_version_mismatch", "unsupported bridge version", expected=BRIDGE_VERSION)
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
        fail("invalid_request_id", "request_id is invalid")
    kind = payload.get("kind")
    if kind not in {"tool", "host_approve_commit", "host_export_preview_diff", "host_export_dataset", "host_revert", "host_status", "host_record_user_decision", "host_estimate_effect"}:
        fail("invalid_kind", "kind must be tool or a host action", kind=str(kind)[:40])
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not RUN_ID_PATTERN.match(run_id):
        fail("invalid_run_id", "run_id must look like run_<id>", run_id=str(run_id)[:80])
    timeout_ms = payload.get("timeout_ms")
    if timeout_ms is not None and (not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool) or timeout_ms <= 0):
        fail("invalid_timeout", "timeout_ms must be a positive integer")
    body = payload.get("payload")
    if not isinstance(body, dict):
        fail("invalid_payload", "payload must be an object")
    if kind == "tool" and body.get("request_id") != request_id:
        fail("request_id_mismatch", "inner request_id must equal the outer one")
    return payload


def dispatch(request: dict[str, Any], workspace: Workspace, mode: str, allow_host_actions: bool) -> dict[str, Any]:
    if request["kind"] == "tool":
        session = AgentSession(workspace, autonomy=mode, run_id=request["run_id"])
        return handle_request(request["payload"], session)
    if not allow_host_actions:
        fail("host_action_not_allowed", "this process was not started for host actions")
    control = HostControl(workspace)
    if request["kind"] == "host_record_user_decision":
        args = request["payload"]
        _exact_keys(args, USER_DECISION_KEYS, "user decision payload")
        session = AgentSession(workspace, autonomy=mode, run_id=request["run_id"])
        return session.record_user_decision(args)
    if request["kind"] == "host_estimate_effect":
        args = request["payload"]
        _exact_keys(args, {"spec"}, "effect estimate payload")
        session = AgentSession(workspace, autonomy=mode, run_id=request["run_id"])
        return session.estimate_effect(args.get("spec"))
    if request["kind"] == "host_status":
        _exact_keys(request["payload"], set(), "status payload")
        return control.status()
    if request["kind"] == "host_export_preview_diff":
        args = request["payload"]
        _exact_keys(args, EXPORT_KEYS, "preview export payload")
        proposal_id = args.get("proposal_id")
        expected = args.get("expected_preview_hash")
        if not isinstance(proposal_id, str):
            fail("invalid_preview_export", "proposal_id must be a string")
        if not isinstance(expected, str):
            fail("invalid_preview_export", "expected_preview_hash must be a string")
        session = AgentSession(workspace, autonomy=mode, run_id=request["run_id"])
        return control.export_preview_diff(session, proposal_id, expected)
    if request["kind"] == "host_export_dataset":
        args = request["payload"]
        _exact_keys(args, EXPORT_DATASET_KEYS, "dataset export payload")
        output = args.get("output")
        report = args.get("report")
        waivers = args.get("waivers", [])
        waiver_reason = args.get("waiver_reason")
        if not isinstance(output, str) or not output or len(output) > 4096:
            fail("invalid_export", "output must be a non-empty string of at most 4096 characters")
        if report is not None and (not isinstance(report, str) or not report or len(report) > 4096):
            fail("invalid_export", "report must be a non-empty string or null")
        if not isinstance(waivers, list) or len(waivers) > 20 or any(not isinstance(item, str) or len(item) > 200 for item in waivers):
            fail("invalid_export", "waivers must be a list of at most 20 short strings")
        if waiver_reason is not None and (not isinstance(waiver_reason, str) or len(waiver_reason) > 500):
            fail("invalid_export", "waiver_reason must be a string of at most 500 characters or null")
        return control.export_dataset(
            output,
            report=report,
            waivers=waivers,
            waiver_reason=waiver_reason,
        )
    if request["kind"] == "host_revert":
        args = request["payload"]
        _exact_keys(args, REVERT_KEYS, "revert payload")
        target_version = args.get("target_version")
        reason = args.get("reason", "user requested")
        actor = args.get("actor", "user")
        if not isinstance(target_version, str) or not target_version:
            fail("invalid_revert", "target_version must be a non-empty string")
        if not isinstance(reason, str) or not reason or len(reason) > 500:
            fail("invalid_revert", "reason must be a non-empty string of at most 500 characters")
        if not isinstance(actor, str) or not actor:
            fail("invalid_revert", "actor must be a non-empty string")
        return control.revert(target_version, reason=reason, actor=actor)
    session = AgentSession(workspace, autonomy=mode, run_id=request["run_id"])
    args = request["payload"]
    _exact_keys(args, APPROVAL_KEYS, "approval payload")
    proposal_id = args.get("proposal_id")
    approver = args.get("approver", "user")
    expected = args.get("expected_preview_hash")
    expected_summary = args.get("expected_proposal_summary_sha256")
    if not isinstance(proposal_id, str) or not isinstance(approver, str):
        fail("invalid_approval", "proposal_id and approver must be strings")
    if expected is not None and not isinstance(expected, str):
        fail("invalid_approval", "expected_preview_hash must be a string or null")
    if expected_summary is not None and not isinstance(expected_summary, str):
        fail("invalid_approval", "expected_proposal_summary_sha256 must be a string or null")
    return control.approve_and_commit(
        session,
        proposal_id,
        approver=approver,
        expected_preview_hash=expected,
        expected_proposal_summary_sha256=expected_summary,
    )


def _respond(payload: dict[str, Any]) -> None:
    # The bridge contract is UTF-8 bytes, independent of the Windows code page.
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(encoded)
        buffer.flush()
    else:
        sys.stdout.write(encoded.decode("utf-8"))
        sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dq_core.bridge")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--mode", choices=["review", "guarded"], default="review")
    parser.add_argument("--allow-host-actions", action="store_true")
    args = parser.parse_args(argv)

    request_id: Any = None
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except ValueError as error:
            fail("invalid_json", "request is not valid JSON", error=str(error)[:200])
        request = validate_bridge_request(payload)
        request_id = request["request_id"]
        workspace = Workspace.open(Path(args.workspace))
        result = dispatch(request, workspace, args.mode, args.allow_host_actions)
        _respond({
            "bridge_version": BRIDGE_VERSION,
            "request_id": request_id,
            "ok": True,
            "result": result,
        })
        return 0
    except DQError as error:
        _respond({
            "bridge_version": BRIDGE_VERSION,
            "request_id": request_id,
            "ok": False,
            "error": error.payload(),
        })
        return 0
    except Exception as error:  # pragma: no cover - defensive
        _respond({
            "bridge_version": BRIDGE_VERSION,
            "request_id": request_id,
            "ok": False,
            "error": {"code": "internal_error", "message": type(error).__name__, "details": {}},
        })
        return 1


if __name__ == "__main__":
    raise SystemExit(main())