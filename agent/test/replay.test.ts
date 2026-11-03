import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { sha256Json, AUDIT_CLIP_MARKER } from "../src/audit-format.ts";
import { replayRun, ReplayError } from "../src/replay.ts";
import { bridgeFor, makeWorkspace, pythonPath, setCellPlan, tempRoot } from "./helpers.ts";

const CSV = "id,note\nA,x\nB,y\n";

function piResult(value: unknown): string {
  return JSON.stringify({
    content: [{ type: "text", text: JSON.stringify(value, null, 2) }],
    details: { result: value },
    structuredContent: value,
  });
}

function recorder() {
  const events: Array<Record<string, unknown>> = [];
  let sequence = 0;
  return {
    events,
    add(type: string, data: Record<string, unknown> = {}) {
      sequence += 1;
      events.push({
        timestamp: "2026-01-01T00:00:00.000Z",
        sequence,
        type,
        ...data,
      });
      return sequence;
    },
    write(directory: string, name = "run.jsonl") {
      const path = join(directory, name);
      writeFileSync(path, events.map((event) => JSON.stringify(event)).join("\n") + "\n", "utf8");
      return path;
    },
  };
}

function auditDir(t): string {
  const dir = mkdtempSync(join(tempRoot, "replay-audit-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("replay re-executes tools, uses recorded answers and never commits", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const bridge = bridgeFor(workspace);
  const inspectArgs = { limit: 2 };
  const inspectResult = await bridge.callTool("inspect", inspectArgs);

  const askArgs = {
    kind: "preference",
    question: "Should the note be uppercase?",
    reason: "The column is free text and has no evidence-backed rule.",
    checked: [],
    options: [
      { label: "keep", effect: "Leave values unchanged", recommended: true },
      { label: "upper", effect: "Change every value to uppercase" },
    ],
    default: "keep_as_is",
    blocking: false,
  };
  const askResult = {
    question_id: "q_001_test",
    answer: "1. keep",
    choice: { index: 1, label: "keep" },
    source: "user",
    approval: false,
  };

  const plan = setCellPlan(head, "changed");
  const proposal = await bridge.callTool("propose_plan", { plan });
  const expectedModel = {
    ...(proposal as Record<string, unknown>).model_view as Record<string, unknown>,
    host_action: { decision: "rejected", committed: false },
  };

  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(inspectArgs, null, 2),
    args_sha256: sha256Json(inspectArgs), args_truncated: false,
  });
  log.add("tool.call", { tool: "inspect", tool_call_id: "call_1", args_sha256: sha256Json(inspectArgs) });
  log.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: false, result: piResult(inspectResult) });
  log.add("tool.result", { tool: "inspect", tool_call_id: "call_1", ok: true, result_sha256: sha256Json(inspectResult) });
  log.add("tool.start", {
    tool: "ask_user", tool_call_id: "call_2", args: JSON.stringify(askArgs, null, 2),
    args_sha256: sha256Json(askArgs), args_truncated: false,
  });
  log.add("question.asked", {
    question_id: "q_001_test", tool_call_id: "call_2", kind: "preference", blocking: false,
    default: "keep_as_is", options: askArgs.options, checked: [], reason: askArgs.reason,
  });
  log.add("question.answered", {
    question_id: "q_001_test", choice_index: 1, choice_label: "keep", source: "user", answer: "1. keep",
  });
  log.add("tool.end", { tool: "ask_user", tool_call_id: "call_2", isError: false, result: piResult(askResult) });
  log.add("tool.result", { tool: "ask_user", tool_call_id: "call_2", ok: true, result_sha256: sha256Json(askResult) });
  log.add("tool.start", {
    tool: "propose_plan", tool_call_id: "call_3", args: JSON.stringify({ plan }, null, 2),
    args_sha256: sha256Json({ plan }), args_truncated: false,
  });
  log.add("tool.call", { tool: "propose_plan", tool_call_id: "call_3", args_sha256: sha256Json({ plan }) });
  log.add("tool.end", { tool: "propose_plan", tool_call_id: "call_3", isError: false, result: piResult(expectedModel) });
  log.add("tool.result", { tool: "propose_plan", tool_call_id: "call_3", ok: true, result_sha256: sha256Json(expectedModel) });
  log.add("approval_view_shown", {
    proposalId: (proposal as Record<string, unknown>).proposal_id,
    previewHash: (proposal as Record<string, unknown>).preview_hash,
  });
  const auditPath = log.write(auditDir(t));

  const before = await bridge.workspaceStatus();
  const report = await replayRun({ workspace, auditPath, pythonPath });
  const after = await bridge.workspaceStatus();

  assert.equal(report.ok, true);
  assert.equal(report.stop.reason, "end_of_trace");
  assert.equal(report.head_before, head);
  assert.equal(report.head_after, head);
  assert.equal(after.head, before.head);
  assert.equal(after.event_count, before.event_count);
  assert.deepEqual(report.steps.map((step) => step.tool), ["inspect", "ask_user", "propose_plan"]);
  assert.equal(report.steps[1].question_id, "q_001_test");
  assert.equal(report.steps[2].proposal_id, (proposal as Record<string, unknown>).proposal_id);
  assert.ok(report.steps[2].comparisons.includes("proposal_id"));
});

test("legacy verify without assertions is replayed as an unverified observation", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const recorded = { version: head, ok: true, results: [], oracle_visible: false };

  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "verify", tool_call_id: "call_1", args: "{}", args_sha256: sha256Json({}), args_truncated: false,
  });
  log.add("tool.end", { tool: "verify", tool_call_id: "call_1", isError: false, result: piResult(recorded) });
  log.add("tool.result", { tool: "verify", tool_call_id: "call_1", ok: true, result_sha256: sha256Json(recorded) });
  const auditPath = log.write(auditDir(t));

  const report = await replayRun({ workspace, auditPath, pythonPath });

  assert.equal(report.steps.length, 1);
  assert.equal(report.steps[0].status, "ok");
  assert.equal(report.steps[0].verified, false);
  assert.ok(report.steps[0].unverified_reasons.includes("legacy_empty_verify"));
  assert.ok(report.steps[0].comparisons.includes("legacy_observation"));
  assert.equal(report.ok, false);
});

test("replay stops before a recorded approval.commit and does not run later tools", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const bridge = bridgeFor(workspace);
  const inspectArgs = { limit: 1 };
  const inspectResult = await bridge.callTool("inspect", inspectArgs);
  const plan = setCellPlan(head);
  const proposal = await bridge.callTool("propose_plan", { plan });
  const expectedModel = {
    ...(proposal as Record<string, unknown>).model_view as Record<string, unknown>,
    host_action: { decision: "approved", committed: true, commit: { version: "v_" + "0".repeat(24) } },
  };

  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(inspectArgs),
    args_sha256: sha256Json(inspectArgs), args_truncated: false,
  });
  log.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: false, result: piResult(inspectResult) });
  log.add("tool.start", {
    tool: "propose_plan", tool_call_id: "call_2", args: JSON.stringify({ plan }),
    args_sha256: sha256Json({ plan }), args_truncated: false,
  });
  log.add("approval.commit", { proposalId: (proposal as Record<string, unknown>).proposal_id, decision: "approved" });
  log.add("tool.end", { tool: "propose_plan", tool_call_id: "call_2", isError: false, result: piResult(expectedModel) });
  log.add("tool.start", {
    tool: "verify", tool_call_id: "call_3", args: "{}", args_sha256: sha256Json({}), args_truncated: false,
  });
  log.add("tool.end", { tool: "verify", tool_call_id: "call_3", isError: false, result: piResult({ ok: true }) });
  const auditPath = log.write(auditDir(t));

  const before = await bridge.workspaceStatus();
  const report = await replayRun({ workspace, auditPath, pythonPath });
  const after = await bridge.workspaceStatus();
  assert.equal(report.stop.reason, "approval_commit");
  assert.deepEqual(report.steps.map((step) => step.tool), ["inspect", "propose_plan"]);
  assert.equal(after.head, before.head);
});

test("truncated arguments fail closed by default and can be parsed explicitly", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const bridge = bridgeFor(workspace);
  const args = { limit: 1 };
  const result = await bridge.callTool("inspect", args);
  const text = JSON.stringify(args, null, 2);

  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: text + AUDIT_CLIP_MARKER,
    args_sha256: sha256Json(args), args_truncated: true,
  });
  log.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: false, result: piResult(result) });
  const auditPath = log.write(auditDir(t));

  await assert.rejects(
    () => replayRun({ workspace, auditPath, pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_args_truncated",
  );
  const report = await replayRun({ workspace, auditPath, pythonPath, allowTruncatedArgs: true });
  assert.equal(report.steps.length, 1);
  assert.equal(report.steps[0].tool, "inspect");
});

test("argument hash mismatch and result mismatch fail closed", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const bridge = bridgeFor(workspace);
  const args = { limit: 1 };
  const result = await bridge.callTool("inspect", args);

  const badHash = recorder();
  badHash.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  badHash.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(args),
    args_sha256: "0".repeat(64), args_truncated: false,
  });
  badHash.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: false, result: piResult(result) });
  await assert.rejects(
    () => replayRun({ workspace, auditPath: badHash.write(auditDir(t)), pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_args_hash_mismatch",
  );

  const badResult = recorder();
  badResult.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  badResult.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(args),
    args_sha256: sha256Json(args), args_truncated: false,
  });
  badResult.add("tool.end", {
    tool: "inspect", tool_call_id: "call_1", isError: false,
    result: piResult({ ...(result as Record<string, unknown>), sample: [{ tampered: true }] }),
  });
  await assert.rejects(
    () => replayRun({ workspace, auditPath: badResult.write(auditDir(t)), pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_result_mismatch",
  );
});

test("legacy traces without tool_call_id pair by tool name and order", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const bridge = bridgeFor(workspace);
  const inspectArgs = { limit: 1 };
  const inspectResult = await bridge.callTool("inspect", inspectArgs);
  const detectResult = await bridge.callTool("detect", {});

  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1" });
  log.add("tool.start", { tool: "inspect", args: JSON.stringify(inspectArgs) });
  log.add("tool.start", { tool: "detect", args: "{}" });
  log.add("tool.end", { tool: "inspect", isError: false, result: piResult(inspectResult) });
  log.add("tool.end", { tool: "detect", isError: false, result: piResult(detectResult) });
  const auditPath = log.write(auditDir(t));

  const report = await replayRun({ workspace, auditPath, pythonPath });
  assert.deepEqual(report.steps.map((step) => step.tool), ["inspect", "detect"]);
  assert.equal(report.head_before, head);
});

test("a structured question without an answer fails closed", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const askArgs = {
    kind: "preference",
    question: "Which value should win?",
    reason: "The data contains two plausible values.",
    checked: [],
    options: [
      { label: "a", effect: "Use a", recommended: true },
      { label: "b", effect: "Use b" },
    ],
    default: "keep_as_is",
    blocking: false,
  };
  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "ask_user", tool_call_id: "call_1", args: JSON.stringify(askArgs),
    args_sha256: sha256Json(askArgs), args_truncated: false,
  });
  log.add("question.asked", {
    question_id: "q_001_test", tool_call_id: "call_1", kind: "preference", blocking: false,
    default: "keep_as_is", options: askArgs.options, checked: [], reason: askArgs.reason,
  });
  log.add("tool.end", { tool: "ask_user", tool_call_id: "call_1", isError: false, result: piResult({}) });
  await assert.rejects(
    () => replayRun({ workspace, auditPath: log.write(auditDir(t)), pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_question_unanswered",
  );
});

test("a recorded failure must reproduce the same error code", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const args = { limit: 0 };
  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(args),
    args_sha256: sha256Json(args), args_truncated: false,
  });
  log.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: true, result: "{}" });
  log.add("tool.result", { tool: "inspect", tool_call_id: "call_1", ok: false, error_code: "invalid_limit" });

  const report = await replayRun({ workspace, auditPath: log.write(auditDir(t)), pythonPath });
  assert.equal(report.steps[0].status, "error");
  assert.ok(report.steps[0].comparisons.includes("error_code"));

  const wrong = recorder();
  wrong.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  wrong.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(args),
    args_sha256: sha256Json(args), args_truncated: false,
  });
  wrong.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: true, result: "{}" });
  wrong.add("tool.result", { tool: "inspect", tool_call_id: "call_1", ok: false, error_code: "missing_column" });
  await assert.rejects(
    () => replayRun({ workspace, auditPath: wrong.write(auditDir(t), "wrong.jsonl"), pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_error_code_mismatch",
  );
});

test("an unparseable result without a hash fails instead of passing unverified", async (t) => {
  const { workspace, head } = makeWorkspace(t, CSV);
  const args = { limit: 1 };
  const log = recorder();
  log.add("session.start", { workspace, mode: "review", model: "mock/mock-1", head });
  log.add("tool.start", {
    tool: "inspect", tool_call_id: "call_1", args: JSON.stringify(args),
    args_sha256: sha256Json(args), args_truncated: false,
  });
  log.add("tool.end", { tool: "inspect", tool_call_id: "call_1", isError: false, result: "not-json" });

  await assert.rejects(
    () => replayRun({ workspace, auditPath: log.write(auditDir(t)), pythonPath }),
    (error) => error instanceof ReplayError && error.code === "replay_result_unverifiable",
  );
});
