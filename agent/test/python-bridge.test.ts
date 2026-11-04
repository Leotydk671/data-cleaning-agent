import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { BridgeError, PythonBridge } from "../src/python-bridge.ts";
import { bridgeFor, makeWorkspace, pythonPath, setCellPlan, tempRoot } from "./helpers.ts";
test("a tool call runs in a fresh python process and returns its result", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "guarded");
  assert.match(bridge.runId, /^run_[A-Za-z0-9_-]+$/);

  const result = await bridge.callTool("inspect", { columns: null, limit: 2 });
  assert.deepEqual(result.sample, [
    { _rid: "1", id: "A", note: "x" },
    { _rid: "2", id: "B", note: "y" },
  ]);
  assert.match(result.version, /^v_/);
});

test("utf-8 content survives the pipe in both directions", async (t) => {
  const { workspace } = makeWorkspace(t, "id,城市,备注\n1,北京,空值\n2,上海,正常\n");
  const bridge = bridgeFor(workspace, "guarded");
  const result = await bridge.callTool("inspect", { columns: null, limit: 2 });
  assert.deepEqual(result.sample[0], { _rid: "1", id: "1", 城市: "北京", 备注: "空值" });
  assert.deepEqual(result.sample[1], { _rid: "2", id: "2", 城市: "上海", 备注: "正常" });
});

test("domain failures keep their dq error code", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "guarded");
  await assert.rejects(
    () => bridge.callTool("inspect", { columns: ["nope"], limit: 1 }),
    (error) => {
      assert.ok(error instanceof BridgeError);
      assert.equal(error.code, "missing_column");
      assert.match(error.message, /unknown column/);
      assert.match(error.requestId, /^req_/);
      return true;
    },
  );
});

test("unknown tools are refused by the worker", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "guarded");
  await assert.rejects(
    () => bridge.callTool("bash", {}),
    (error) => error instanceof BridgeError && error.code === "unknown_tool",
  );
});

test("a proposal outlives its process and approval commits it", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "review");

  const before = await bridge.callTool("inspect", { columns: null, limit: 1 });
  const proposal = await bridge.callTool("propose_plan", { plan: setCellPlan(before.version) });
  assert.equal(proposal.needs_approval, true);
  assert.equal(proposal.base_version, before.version);

  const committed = await bridge.approveAndCommit(proposal.proposal_id, {
    expectedPreviewHash: proposal.preview_hash,
  });
  assert.notEqual(committed.version, before.version);

  const after = await bridge.callTool("inspect", { columns: null, limit: 1 });
  assert.equal(after.version, committed.version);
  assert.equal(after.sample[0].note, "changed");
});

test("guarded mode applies a low-risk plan without an approval token", async (t) => {
  const { workspace } = makeWorkspace(t, "id,note\nA, x \nB, y \n");
  const bridge = bridgeFor(workspace, "guarded");
  const plan = {
    plan_version: 1,
    base_version: (await bridge.callTool("inspect", { columns: null, limit: 1 })).version,
    steps: [{
      step_id: "s1",
      op: "normalize_text",
      params: { column: "note", operations: ["strip"] },
      scope: { kind: "all" },
      evidence_ids: [],
      preconditions: [],
    }],
    cannot_express: null,
    uncertain: null,
  };

  const proposal = await bridge.callTool("propose_plan", { plan });
  assert.equal(proposal.needs_approval, false);
  assert.deepEqual(proposal.flags, []);

  const committed = await bridge.approveAndCommit(proposal.proposal_id);
  const after = await bridge.callTool("inspect", { columns: null, limit: 2 });
  assert.equal(after.version, committed.version);
  assert.equal(after.sample[0].note, "x");
});

test("a slow bridge is killed instead of hanging the conversation", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "guarded", { timeoutMs: 1 });
  await assert.rejects(
    () => bridge.callTool("inspect", { columns: null, limit: 1 }),
    (error) => error instanceof BridgeError && error.code === "bridge_timeout",
  );
});

test("a missing interpreter is a transport error, not a crash", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = new PythonBridge({
    pythonPath: join(tempRoot, "definitely-not-python.exe"),
    workspace,
    mode: "guarded",
  });
  await assert.rejects(
    () => bridge.callTool("inspect", { columns: null, limit: 1 }),
    (error) => error instanceof BridgeError && error.code === "bridge_spawn_failed",
  );
});

test("bad configuration is rejected before any process starts", () => {
  assert.throws(
    () => new PythonBridge({ pythonPath: "", workspace: "/tmp/x", mode: "guarded" }),
    (error) => error instanceof BridgeError && error.code === "bridge_config",
  );
  assert.throws(
    () => new PythonBridge({ pythonPath: "python", workspace: "/tmp/x", mode: "auto" }),
    (error) => error instanceof BridgeError && error.code === "bridge_config",
  );
});

test("host status and revert move HEAD without rewriting immutable versions", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "review");
  const before = await bridge.callTool("inspect", { columns: null, limit: 1 });
  const statusBefore = await bridge.workspaceStatus();
  assert.equal(statusBefore.head, before.version);
  assert.equal(statusBefore.versions.length, 1);

  const proposal = await bridge.callTool("propose_plan", { plan: setCellPlan(before.version) });
  const committed = await bridge.approveAndCommit(proposal.proposal_id, {
    expectedPreviewHash: proposal.preview_hash,
  });
  assert.notEqual(committed.version, before.version);
  const statusAfter = await bridge.workspaceStatus();
  assert.equal(statusAfter.head, committed.version);
  assert.equal(statusAfter.versions.length, 2);

  const reverted = await bridge.revert(before.version, { reason: "test rollback" });
  assert.equal(reverted.version, before.version);
  const statusFinal = await bridge.workspaceStatus();
  assert.equal(statusFinal.head, before.version);
  assert.equal(statusFinal.versions.length, 2);
  const inspected = await bridge.callTool("inspect", { columns: null, limit: 1 });
  assert.equal(inspected.version, before.version);
  assert.equal(inspected.sample[0].note, "x");
});

test("an agent actor cannot invoke host revert", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "review");
  const before = await bridge.callTool("inspect", { columns: null, limit: 1 });
  await assert.rejects(
    () => bridge.revert(before.version, { actor: "agent" }),
    (error) => error instanceof BridgeError && error.code === "host_required",
  );
});

test("a structured user decision is written by the host and returns its evidence id", async (t) => {
  const { workspace } = makeWorkspace(t);
  const bridge = bridgeFor(workspace, "guarded");
  const result = await bridge.recordUserDecision({
    question_id: "q_001_abcdef",
    question: "Which value should be used?",
    answer_text: "1. use 0",
    option_index: 1,
    option_label: "use 0",
    option_effect: "write 0",
    column: "note",
    kind: "approve_modify",
    replacement: "0",
    source: "user",
  });
  assert.match(result.evidence_id, /^ev_[0-9a-f]{12,64}$/);
  assert.match(result.decision_id, /^ud_[0-9a-f]{12,64}$/);
  assert.match(result.base_version, /^v_/);
  const path = join(workspace, "runs", bridge.runId, "evidence", result.evidence_id + ".json");
  const record = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(record.kind, "user_decision");
  assert.equal(record.payload.column, "note");
  assert.equal(record.payload.replacement, "0");
});
