from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Sequence

from .contracts import (
    HOST_TOOLS,
    MODEL_TOOLS,
    PROPOSAL_ID,
    PROTOCOL_VERSION,
    declared_without_evidence_generator,
    require_exact_keys,
)
from .errors import DQError, fail
from .host import HostControl
from .session import AgentSession
from .util import read_json, safe_text
from .worker import handle_request
from .workspace import Workspace


DEFAULT_WORKSPACE = ".dq"
SCRIPT_FORMAT = 1
SCRIPT_WRITE_TOOLS = {"commit_plan"}
CONFIRMATION_LENGTH = 6


def _workspace_path(args: argparse.Namespace) -> Path:
    return Path(args.workspace).resolve()


def _open_workspace(args: argparse.Namespace) -> Workspace:
    return Workspace.open(_workspace_path(args))


def _session_for_proposal(workspace: Workspace, proposal_id: str) -> AgentSession:
    if not isinstance(proposal_id, str) or not PROPOSAL_ID.match(proposal_id):
        fail("invalid_proposal_id", "proposal identifier is invalid", proposal_id=str(proposal_id)[:80])
    matches: list[tuple[str, str]] = []
    for path in (workspace.root / "runs").glob(f"*/proposals/{proposal_id}.json"):
        try:
            proposal = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(proposal, dict) and proposal.get("proposal_id") == proposal_id:
            run_id = path.parent.parent.name
            autonomy = proposal.get("autonomy")
            if autonomy not in {"review", "guarded"}:
                fail("proposal_corrupt", "proposal has an unsupported autonomy mode", proposal_id=proposal_id)
            matches.append((run_id, str(autonomy)))
    if not matches:
        fail("proposal_not_found", "proposal is not registered in this workspace", proposal_id=proposal_id)
    if len(set(matches)) != 1:
        fail("ambiguous_proposal", "proposal id resolves to multiple runs", proposal_id=proposal_id)
    run_id, autonomy = matches[0]
    return AgentSession(workspace, autonomy=autonomy, run_id=run_id)


def _validate_script(script: Any, current_head: str) -> list[tuple[str, dict[str, Any]]]:
    if not isinstance(script, dict):
        fail("script_invalid", "script must be a JSON object")
    require_exact_keys(script, {"format", "base", "requests"}, "script")
    if script.get("format") != SCRIPT_FORMAT:
        fail("script_format_unsupported", "script format is not supported", format=script.get("format"))
    if script.get("base") != current_head:
        fail("stale_script", "script base does not match the current HEAD", expected=current_head, got=script.get("base"))
    requests = script.get("requests")
    if not isinstance(requests, list) or not 1 <= len(requests) <= 100:
        fail("script_invalid", "script requests must contain 1..100 items")
    normalized: list[tuple[str, dict[str, Any]]] = []
    for index, request in enumerate(requests, start=1):
        if not isinstance(request, dict):
            fail("script_invalid", "script request must be an object", index=index)
        require_exact_keys(request, {"tool", "args"}, f"script request {index}")
        tool = request.get("tool")
        if not isinstance(tool, str):
            fail("script_invalid", "script request tool must be a string", index=index)
        if tool in HOST_TOOLS:
            fail("host_tool_not_allowed", "host tools cannot appear in a model script", index=index, tool=tool)
        if tool in SCRIPT_WRITE_TOOLS:
            fail("script_tool_not_allowed", "commit is a host command, not a script step", index=index, tool=tool)
        if tool not in MODEL_TOOLS:
            fail("unknown_tool", "script request tool is not model-visible", index=index, tool=tool)
        args = request.get("args")
        if not isinstance(args, dict):
            fail("script_invalid", "script request args must be an object", index=index)
        normalized.append((tool, args))
    return normalized


def cmd_init(args: argparse.Namespace) -> dict[str, Any]:
    workspace = Workspace.create(_workspace_path(args), Path(args.csv).resolve(), args.dataset_id, getattr(args, "protected", None))
    return {
        "ok": True,
        "command": "init",
        "workspace": str(workspace.root),
        "dataset_id": workspace.dataset_id(),
        "head": workspace.current_head(),
        "versions": [manifest["version_id"] for manifest in workspace.list_versions()],
    }


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    versions = [
        {"version": item["version_id"], "kind": item.get("kind"), "parent": item.get("parent_version")}
        for item in workspace.list_versions()
    ]
    proposals = []
    for path in sorted((workspace.root / "runs").glob("*/proposals/*.json")):
        try:
            proposal = read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(proposal, dict):
            continue
        proposals.append({
            "proposal_id": proposal.get("proposal_id"),
            "run_id": path.parent.parent.name,
            "autonomy": proposal.get("autonomy"),
            "risk": proposal.get("risk"),
            "needs_approval": proposal.get("needs_approval"),
            "committed_version": proposal.get("committed_version"),
        })
    return {
        "ok": True,
        "command": "status",
        "workspace": str(workspace.root),
        "dataset_id": workspace.dataset_id(),
        "head": workspace.current_head(),
        "versions": versions,
        "event_count": len(workspace.events()),
        "proposals": proposals,
        "declared_without_evidence_generator": declared_without_evidence_generator(),
        "auto_enabled": False,
    }


def cmd_propose(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    session = AgentSession(workspace, autonomy=args.mode)
    try:
        script = json.loads(Path(args.script).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        fail("script_invalid", "script cannot be read as JSON", error=str(error)[:200])
    requests = _validate_script(script, workspace.current_head())
    responses = []
    for index, (tool, request_args) in enumerate(requests, start=1):
        payload = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": f"script_{index:04d}",
            "tool": tool,
            "args": request_args,
        }
        response = handle_request(payload, session)
        responses.append({"tool": tool, "response": response})
    proposals = [
        item["response"]["result"]
        for item in responses
        if item["tool"] == "propose_plan"
    ]
    if not proposals:
        fail("no_proposal", "script completed without a propose_plan request")
    return {
        "ok": True,
        "command": "propose",
        "run_id": session.run_id,
        "requests": len(requests),
        "proposals": proposals,
        "responses": responses,
    }


def cmd_patch(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    result = HostControl(workspace).patch_summary(args.version)
    return {"ok": True, "command": "patch", **result}


def cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    return HostControl(workspace).export_dataset(
        args.output,
        report=args.report,
        waivers=args.waive,
        waiver_reason=args.waiver_reason,
    )


def cmd_diff(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    session = _session_for_proposal(workspace, args.proposal_id)
    view = HostControl(workspace).diff_view(session, args.proposal_id)
    return {"ok": True, "command": "diff", **view}


def _confirmation_prompt(prefix: str) -> str:
    return f"Type the preview hash prefix {prefix} to approve: "


def cmd_approve(
    args: argparse.Namespace,
    input_fn: Callable[[str], str] = input,
    is_tty: bool | None = None,
) -> dict[str, Any]:
    workspace = _open_workspace(args)
    session = _session_for_proposal(workspace, args.proposal_id)
    host = HostControl(workspace)
    view = host.diff_view(session, args.proposal_id)
    summary = view["summary"]
    if not summary["needs_approval"]:
        fail("approval_not_needed", "proposal does not require approval; use the commit command")
    tty = sys.stdin.isatty() if is_tty is None else is_tty
    if not tty:
        fail("tty_required", "interactive approval requires a terminal")
    stream = sys.stderr if args.json else sys.stdout
    print(_render_diff(view), file=stream)
    prefix = view["preview_hash"][:CONFIRMATION_LENGTH]
    print(_confirmation_prompt(prefix), end="", file=stream, flush=True)
    try:
        answer = input_fn("")
    except EOFError:
        fail("confirmation_cancelled", "approval input ended before confirmation")
    if answer.strip().lower() != prefix:
        fail("confirmation_mismatch", "preview hash prefix was not confirmed")
    result = host.approve_and_commit(
        session,
        args.proposal_id,
        expected_preview_hash=view["preview_hash"],
    )
    return {
        "ok": True,
        "command": "approve",
        "approval": "interactive",
        "preview_hash": view["preview_hash"],
        "result": result,
    }


def cmd_commit(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    session = _session_for_proposal(workspace, args.proposal_id)
    host = HostControl(workspace)
    view = host.diff_view(session, args.proposal_id)
    if view["summary"]["needs_approval"]:
        fail("approval_required", "proposal requires human approval; use the approve command")
    result = host.commit(session, args.proposal_id, expected_preview_hash=view["preview_hash"])
    return {"ok": True, "command": "commit", "preview_hash": view["preview_hash"], "result": result}


def cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    workspace = _open_workspace(args)
    assertions: list[dict[str, Any]] = []
    if args.assertions:
        try:
            assertions = json.loads(Path(args.assertions).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            fail("assertions_invalid", "assertions cannot be read as JSON", error=str(error)[:200])
        if not isinstance(assertions, list):
            fail("assertions_invalid", "assertions must be a JSON list")
    if assertions:
        session = AgentSession(workspace, autonomy="review", run_id="run_verify", persist_run=False)
        result = session.verify(assertions=assertions, version=args.version)
    else:
        # Event-chain check only. Without assertions nothing about the data was
        # verified, so the payload must say so instead of returning a bare "ok".
        result = {
            "version": args.version or workspace.current_head(),
            "ok": True,
            "results": [],
            "content_verified": False,
            "oracle_visible": False,
        }
    events = workspace.events()
    return {
        "ok": True,
        "command": "verify",
        "head": workspace.current_head(),
        "event_chain_ok": True,
        "event_count": len(events),
        "content_verified": bool(assertions),
        "result": result,
    }


def _quote(value: Any) -> str:
    return safe_text("" if value is None else value, limit=240)


def _inventory(diff_rows: list[dict[str, Any]]) -> list[tuple[str, str, str, int]]:
    counts: Counter[tuple[str, str, str]] = Counter(
        (str(row.get("column")), _quote(row.get("before")), _quote(row.get("after")))
        for row in diff_rows
        if row.get("kind") == "cell_changed"
    )
    return [(column, before, after, count) for (column, before, after), count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _render_diff(view: dict[str, Any]) -> str:
    summary = view["summary"]
    impact = summary["impact"]
    lines = [
        f"proposal: {summary['proposal_id']}",
        f"base: {summary['base_version']}",
        f"preview: {view['preview_hash']}",
        f"risk: {summary['risk']}  approval_required: {summary['needs_approval']}",
        f"rows: {impact.get('rows_before')} -> {impact.get('rows_after')}",
        f"changed_cells: {impact.get('changed_cells')} / {impact.get('cells_before')} ({float(impact.get('changed_cells_ratio', 0.0)):.4%})",
    ]
    flags = summary.get("flags", [])
    if flags:
        lines.append("flags:")
        for flag in flags:
            lines.append(f"  - {_quote(flag.get('code'))}: {_quote(flag.get('message'))}")
    inventory = _inventory(view["diff_rows"])
    lines.append(f"change_inventory: {len(inventory)} pairs, {sum(item[3] for item in inventory)} cells")
    for column, before, after, count in inventory[:500]:
        lines.append(f"  {column}: {before!r} -> {after!r} x{count}")
    if len(inventory) > 500:
        lines.append(f"  ... {len(inventory) - 500} more pairs omitted")
    samples = [row for row in view["diff_rows"] if row.get("kind") == "cell_changed"][:10]
    if samples:
        lines.append("sample (not the complete diff):")
        for row in samples:
            lines.append(f"  rid={row.get('rid')} {row.get('column')}: {_quote(row.get('before'))!r} -> {_quote(row.get('after'))!r}")
    if summary.get("diff_truncated"):
        lines.append("warning: the kernel truncated the detailed diff sample")
    return "\n".join(lines)


def _render_propose(result: dict[str, Any]) -> str:
    lines = [f"run: {result['run_id']}", f"requests: {result['requests']}"]
    for proposal in result["proposals"]:
        lines.extend([
            f"proposal: {proposal['proposal_id']}",
            f"  base: {proposal['base_version']}",
            f"  risk: {proposal['risk']}  approval_required: {proposal['needs_approval']}",
            f"  changed_cells: {proposal['impact'].get('changed_cells')}",
        ])
    return "\n".join(lines)


def _render_status(result: dict[str, Any]) -> str:
    lines = [
        f"workspace: {result['workspace']}",
        f"dataset: {result['dataset_id']}",
        f"head: {result['head']}",
        f"versions: {len(result['versions'])}  events: {result['event_count']}",
        f"auto_enabled: {result['auto_enabled']}",
    ]
    if result["declared_without_evidence_generator"]:
        lines.append("declared without evidence generator: " + ", ".join(result["declared_without_evidence_generator"]))
    if result["proposals"]:
        lines.append("proposals:")
        for proposal in result["proposals"]:
            lines.append(
                f"  {proposal['proposal_id']} mode={proposal['autonomy']} risk={proposal['risk']} "
                f"approval={proposal['needs_approval']} committed={proposal['committed_version']}"
            )
    return "\n".join(lines)


def _render(result: dict[str, Any]) -> str:
    command = result["command"]
    if command == "init":
        return f"workspace: {result['workspace']}\ndataset: {result['dataset_id']}\nhead: {result['head']}"
    if command == "status":
        return _render_status(result)
    if command == "propose":
        return _render_propose(result)
    if command == "diff":
        return _render_diff(result)
    if command in {"approve", "commit"}:
        inner = result["result"]
        return f"version: {inner.get('version')}\nrisk: {inner.get('risk')}\nalready_committed: {inner.get('already_committed')}"
    if command == "verify":
        inner = result["result"]
        verified = "yes" if result.get("content_verified") else "no (event chain only)"
        return (
            f"version: {inner['version']}\nok: {inner['ok']}\n"
            f"assertions: {len(inner['results'])}\ncontent_verified: {verified}\n"
            f"event_chain_ok: {result['event_chain_ok']}"
        )
    if command == "export":
        return _render_export(result)
    if command == "patch":
        return _render_patch(result)
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def _render_patch(result: dict[str, Any]) -> str:
    lines = [
        "patch: verified (logical hash matches the manifest)",
        f"version: {result['version']}",
        f"cells: {result['cell_count']}  steps: {len(result.get('steps') or [])}",
        f"patch_sha256: {result['sha256']}",
        f"base: {result['base_version']}",
        f"result_data_sha256: {result['result_data_sha256']}",
    ]
    for step in result.get("steps") or []:
        lines.append(
            f"  step {step.get('step_idx')} {step.get('op')} ({step.get('step_id')}): "
            f"cells={step.get('cell_count')} rows_removed={step.get('rows_removed')} "
            f"columns_added={len(step.get('columns_added') or [])} "
            f"columns_removed={len(step.get('columns_removed') or [])} "
            f"replay={step.get('replay_mode')}"
        )
    return "\n".join(lines)


def _render_export(result: dict[str, Any]) -> str:
    lines = [
        "export: transport (not a clean certificate)",
        f"file: {result['path']}",
        f"report: {result['report_path']}",
        f"version: {result['version']}",
        f"rows: {result['row_count']}  columns: {len(result['columns'])}",
        f"csv_sha256: {result['csv_sha256']}",
    ]
    for check in result["checks"]:
        status = check["status"]
        if status == "pass":
            continue
        lines.append(f"check {check['code']}: {status}")
        if check.get("fingerprint"):
            lines.append(f"  fingerprint: {check['fingerprint']}")
    for waiver in result.get("waivers", []):
        lines.append(f"waived {waiver['check']} ({waiver['fingerprint']}): {_quote(waiver.get('reason'))}")
    lines.append("limitations:")
    for limitation in result.get("limitations", []):
        lines.append(f"  - {limitation}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dq", description="Data quality agent CLI")
    parser.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="workspace directory (default: .dq)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="create a workspace from a CSV file")
    init.add_argument("--csv", required=True)
    init.add_argument("--dataset-id", default=None)
    init.add_argument("--protected", action="append", default=None, help="column the agent may never modify (repeatable)")
    init.set_defaults(handler=cmd_init)

    status = subparsers.add_parser("status", help="show workspace state")
    status.set_defaults(handler=cmd_status)

    propose = subparsers.add_parser("propose", help="run a scripted tool sequence and create a proposal")
    propose.add_argument("--script", required=True)
    propose.add_argument("--mode", choices=("review", "guarded"), default="guarded")
    propose.set_defaults(handler=cmd_propose)

    diff = subparsers.add_parser("diff", help="show a validated preview")
    diff.add_argument("proposal_id")
    diff.set_defaults(handler=cmd_diff)

    approve = subparsers.add_parser("approve", help="approve and commit after an interactive hash confirmation")
    approve.add_argument("proposal_id")
    approve.set_defaults(handler=cmd_approve)

    commit = subparsers.add_parser("commit", help="commit a proposal that does not need approval")
    commit.add_argument("proposal_id")
    commit.set_defaults(handler=cmd_commit)

    verify = subparsers.add_parser("verify", help="run read-only assertions and validate the event chain")
    verify.add_argument("--version", default=None)
    verify.add_argument("--assertions", default=None)
    verify.set_defaults(handler=cmd_verify)

    patch = subparsers.add_parser("patch", help="verify and summarize the per-cell patch for a version")
    patch.add_argument("--version", default=None)
    patch.set_defaults(handler=cmd_patch)

    export = subparsers.add_parser("export", help="write a transport export after the host-side quality gate")
    export.add_argument("--output", required=True, help="target CSV path; must be outside the workspace")
    export.add_argument("--report", default=None, help="report JSON path (default: report.json beside the CSV)")
    export.add_argument("--waive", action="append", default=[], help="waive one finding as CHECK_CODE:fingerprint")
    export.add_argument("--waiver-reason", default=None, help="human reason recorded with every waiver")
    export.set_defaults(handler=cmd_export)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.handler(args)
    except DQError as error:
        payload = error.to_dict()
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        else:
            print(f"{error.code}: {error.message}", file=sys.stderr)
            if error.details:
                print(json.dumps(error.details, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(_render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
