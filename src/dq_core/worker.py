from __future__ import annotations

from typing import Any

from .contracts import HOST_TOOLS, MODEL_TOOLS, PROTOCOL_VERSION, require_exact_keys
from .errors import fail
from .session import AgentSession


def validate_envelope(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        fail("invalid_request", "request must be an object")
    require_exact_keys(payload, {"protocol_version", "request_id", "tool", "args"}, "request")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
        fail("protocol_mismatch", "request protocol version is not supported")
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
        fail("invalid_request_id", "request_id is invalid")
    tool = payload.get("tool")
    if tool in HOST_TOOLS:
        fail("host_tool_misrouted", "host-only tool must be handled before the worker", tool=str(tool))
    if tool not in MODEL_TOOLS:
        fail("unknown_tool", "tool is not in the model-visible set", tool=str(tool))
    args = payload.get("args")
    if not isinstance(args, dict):
        fail("invalid_args", "args must be an object")
    return payload


def handle_request(payload: Any, session: AgentSession) -> dict[str, Any]:
    """Model-facing entry point. It must never receive a human approval token."""
    request = validate_envelope(payload)
    args = request["args"]
    tool = request["tool"]
    if tool == "inspect":
        require_exact_keys(args, {"columns", "limit"}, "inspect args")
        result = session.inspect(columns=args.get("columns"), limit=args.get("limit", 5))
    elif tool == "profile":
        require_exact_keys(args, {"column", "keys", "date_column", "date_format", "alternative_format", "category_column", "sentinels"}, "profile args")
        result = session.profile(**args)
    elif tool == "detect":
        require_exact_keys(args, set(), "detect args")
        result = session.detect()
    elif tool == "propose_plan":
        require_exact_keys(args, {"plan"}, "propose_plan args")
        result = session.propose_plan(args.get("plan"))
    elif tool == "commit_plan":
        require_exact_keys(args, {"proposal_id"}, "commit_plan args")
        result = session.commit_plan(args.get("proposal_id"))
    elif tool == "verify":
        require_exact_keys(args, {"assertions", "version"}, "verify args")
        result = session.verify(assertions=args.get("assertions"), version=args.get("version"))
    else:
        fail("unknown_tool", "tool is not implemented")
    return {"ok": True, "request_id": request["request_id"], "protocol_version": PROTOCOL_VERSION, "result": result}
