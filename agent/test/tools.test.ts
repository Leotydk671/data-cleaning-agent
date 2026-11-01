import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { Value } from "typebox/value";
import { OP_PARAM_KEYS, PLAN_OPS, bridgeBackend, buildDqTools } from "../src/tools.ts";
import { bridgeFor, makeWorkspace, pythonPath, setCellPlan, utf8Env } from "./helpers.ts";

function tool(tools, name) {
  const found = tools.find((item) => item.name === name);
  assert.ok(found, "missing tool " + name);
  return found;
}

test("inspect forwards to dq_core and returns real rows", async (t) => {
  const { workspace } = makeWorkspace(t);
  const tools = buildDqTools(bridgeBackend(bridgeFor(workspace, "guarded")));
  const result = await tool(tools, "inspect").execute("c1", { columns: null, limit: 2 });

  assert.equal(result.isError, undefined);
  assert.deepEqual(result.details.result.sample, [
    { _rid: "1", id: "A", note: "x" },
    { _rid: "2", id: "B", note: "y" },
  ]);
  assert.match(result.details.result.version, /^v_/);
  assert.match(result.content[0].text, /"_rid"/);
});

test("a domain failure becomes an error result with the dq code", async (t) => {
  const { workspace } = makeWorkspace(t);
  const tools = buildDqTools(bridgeBackend(bridgeFor(workspace, "guarded")));
  const result = await tool(tools, "inspect").execute("c1", { columns: ["nope"], limit: 1 });

  assert.equal(result.isError, true);
  assert.equal(result.details.error.code, "missing_column");
  assert.match(result.content[0].text, /^ERROR missing_column:/);
});

test("ask_user stays in the host and never approves anything", async (t) => {
  const { workspace } = makeWorkspace(t);
  const asked: string[] = [];
  const tools = buildDqTools(
    bridgeBackend(bridgeFor(workspace, "guarded"), async (question) => {
      asked.push(question);
      return "use the note column";
    }),
  );

  const result = await tool(tools, "ask_user").execute("c1", { question: "Which column?" });
  assert.equal(result.isError, undefined);
  assert.deepEqual(result.details.result, { answer: "use the note column", approval: false });
  assert.deepEqual(asked, ["Which column?"]);
});

test("ask_user without a user channel fails loudly", async (t) => {
  const { workspace } = makeWorkspace(t);
  const tools = buildDqTools(bridgeBackend(bridgeFor(workspace, "guarded")));
  const result = await tool(tools, "ask_user").execute("c1", { question: "Which column?" });

  assert.equal(result.isError, true);
  assert.equal(result.details.error.code, "ask_user_unavailable");
});

test("propose_plan carries a real plan through the bridge", async (t) => {
  const { workspace } = makeWorkspace(t);
  const tools = buildDqTools(bridgeBackend(bridgeFor(workspace, "review")));
  const inspected = await tool(tools, "inspect").execute("c1", { columns: null, limit: 1 });

  const result = await tool(tools, "propose_plan").execute("c2", {
    plan: setCellPlan(inspected.details.result.version),
  });

  assert.equal(result.isError, undefined);
  assert.match(result.details.result.proposal_id, /^prop_/);
  assert.equal(result.details.result.needs_approval, true);
  assert.equal(result.details.result.risk, "R3");
});

test("schemas reject fields the model has no business sending", async () => {
  const tools = buildDqTools(bridgeBackend({ callTool: async () => ({}) }));
  const proposalId = "prop_" + "0".repeat(24);

  const commit = tool(tools, "commit_plan");
  assert.equal(Value.Check(commit.parameters, { proposal_id: proposalId }), true);
  assert.equal(Value.Check(commit.parameters, { proposal_id: proposalId, approval_token: "apr_x" }), false);

  const propose = tool(tools, "propose_plan");
  const plan = setCellPlan("v_" + "0".repeat(24));
  assert.equal(Value.Check(propose.parameters, { plan }), true);
  assert.equal(
    Value.Check(propose.parameters, { plan: { ...plan, base_version: "v_0" } }),
    false,
    "a malformed base_version must not pass the schema",
  );
});

test("the plan schema matches the python operator set exactly", () => {
  const script = [
    "import json",
    "from dq_core.contracts import OPS, PARAM_KEYS",
    "print(json.dumps({'ops': sorted(OPS), 'params': {k: sorted(v) for k, v in PARAM_KEYS.items()}}))",
  ].join("\n");
  const raw = execFileSync(pythonPath, ["-c", script], { encoding: "utf8", env: utf8Env });
  const python = JSON.parse(raw);

  assert.deepEqual([...PLAN_OPS].sort(), python.ops, "operators drifted from dq_core");
  assert.deepEqual(Object.keys(OP_PARAM_KEYS).sort(), python.ops, "param table has a different operator set");
  for (const op of PLAN_OPS) {
    assert.deepEqual([...OP_PARAM_KEYS[op]].sort(), python.params[op], "params drifted for " + op);
  }
});