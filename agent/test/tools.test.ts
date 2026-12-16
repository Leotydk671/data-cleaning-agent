import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { Value } from "typebox/value";
import { OP_PARAM_KEYS, PLAN_OPS, bridgeBackend, buildDqTools, toolContractSha256 } from "../src/tools.ts";
import { SYSTEM_PROMPT, SYSTEM_PROMPT_SHA256 } from "../src/host.ts";
import { sha256Text } from "../src/audit-format.ts";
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

const askPayload = {
  kind: "ambiguity",
  question: "Which column should hold the note?",
  reason: "Two columns look like notes; the request does not say which one.",
  checked: ["call_1"],
  options: [
    { label: "note", effect: "Write to the note column", recommended: true },
    { label: "id", effect: "Write to the id column" },
  ],
  default: "keep_as_is",
  blocking: false,
};

test("ask_user stays in the host and never approves anything", async (t) => {
  const { workspace } = makeWorkspace(t);
  const asked: unknown[] = [];
  const tools = buildDqTools(
    bridgeBackend(bridgeFor(workspace, "guarded"), async (request) => {
      asked.push(request);
      return {
        question_id: "q_001_abcdef",
        answer: "1. note",
        choice: { index: 1, label: "note" },
        source: "user" as const,
        approval: false as const,
      };
    }),
  );

  const result = await tool(tools, "ask_user").execute("c1", askPayload);
  assert.equal(result.isError, undefined);
  assert.equal(result.details.result.approval, false);
  assert.equal(result.details.result.choice.label, "note");
  assert.equal((asked[0] as { kind: string }).kind, "ambiguity");
});

test("ask_user without a user channel fails loudly", async (t) => {
  const { workspace } = makeWorkspace(t);
  const tools = buildDqTools(bridgeBackend(bridgeFor(workspace, "guarded")));
  const result = await tool(tools, "ask_user").execute("c1", askPayload);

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

test("the model tool set has no commit tool and rejects approval fields", async () => {
  const tools = buildDqTools(bridgeBackend({ callTool: async () => ({}) }));
  assert.equal(tools.some((item) => item.name === "commit_plan"), false);

  const propose = tool(tools, "propose_plan");
  const plan = setCellPlan("v_" + "0".repeat(24));
  assert.equal(Value.Check(propose.parameters, { plan }), true);
  assert.equal(
    Value.Check(propose.parameters, { plan: { ...plan, base_version: "v_0" } }),
    false,
    "a malformed base_version must not pass the schema",
  );
  assert.equal(
    Value.Check(propose.parameters, { plan, approval_token: "apr_x" }),
    false,
    "the model must not be able to send an approval token",
  );
});

test("ask_user schema exposes the engine estimate channel", () => {
  const tools = buildDqTools(bridgeBackend({ callTool: async () => ({}) }));
  const parameters = tool(tools, "ask_user").parameters;
  const base = {
    kind: "conflict",
    question: "重复行如何处理？",
    reason: "需要人决定",
    checked: [],
    default: "keep_as_is",
    blocking: false,
  };
  const withEstimate = {
    ...base,
    options: [
      {
        label: "删重复",
        effect: "按全部列判重并保留第一条",
        recommended: true,
        estimate: { op: "drop_duplicates", keys: ["id"], keep: "first" },
      },
      { label: "不删", effect: "保留全部行" },
    ],
  };
  assert.equal(Value.Check(parameters, withEstimate), true);
  assert.equal(
    Value.Check(parameters, {
      ...withEstimate,
      options: [
        { ...withEstimate.options[0], estimate: { op: "drop_duplicates", keys: ["id"], rows: 12 } },
        withEstimate.options[1],
      ],
    }),
    false,
    "an estimate must not carry model-supplied counts",
  );
});

test("verify schema enumerates supported assertions and rejects empty calls", () => {
  const tools = buildDqTools(bridgeBackend({ callTool: async () => ({}) }));
  const parameters = tool(tools, "verify").parameters;

  assert.equal(Value.Check(parameters, { assertions: [{ kind: "row_count_leq", value: 5 }] }), true);
  assert.equal(Value.Check(parameters, { assertions: [{ kind: "unique", columns: ["id"] }] }), true);
  assert.equal(Value.Check(parameters, { assertions: [{ kind: "no_nulls", columns: ["id", "note"] }] }), true);
  assert.equal(Value.Check(parameters, { assertions: [{ kind: "columns_exist", columns: ["id"] }] }), true);
  assert.equal(
    Value.Check(parameters, { assertions: [{ kind: "distinct_values", column: "country", values: ["US"] }] }),
    false,
    "unsupported assertion kinds must not pass the schema",
  );
  assert.equal(Value.Check(parameters, { assertions: [] }), false, "empty assertions must be rejected");
  assert.equal(Value.Check(parameters, {}), false, "assertions are required");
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

test("reproducibility hashes are stable and cover the model-visible contract", () => {
  const first = toolContractSha256();

  assert.match(first, /^[0-9a-f]{64}$/);
  assert.equal(first, toolContractSha256(), "tool contract hash must be deterministic");
  assert.match(SYSTEM_PROMPT_SHA256, /^[0-9a-f]{64}$/);
  assert.equal(SYSTEM_PROMPT_SHA256, sha256Text(SYSTEM_PROMPT));
});

test("detect and verify descriptions state their limited scope", () => {
  const tools = buildDqTools(bridgeBackend({ callTool: async () => ({}) }));
  const detect = tool(tools, "detect");
  const verify = tool(tools, "verify");

  assert.match(detect.description, /not a clean-data certificate/);
  assert.match(detect.description, /no issue means no covered rule matched/);
  assert.match(verify.description, /does not establish data quality/);
});
