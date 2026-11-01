import test from "node:test";
import assert from "node:assert/strict";
import { createAgentSession, SessionManager } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { resolve } from "node:path";
import { buildResourceLoader, buildStubTools, createDqSession } from "../src/host.ts";
import { assertToolInventory, EXPECTED, TOOL_NAMES, ToolInventoryError } from "../src/manifest.ts";

const root = resolve(import.meta.dirname, "..", "..");
const cwd = resolve(root, "workspace");
const agentDir = resolve(root, "agent", ".pi-agent");

function extraTool(name) {
  return {
    name,
    label: name,
    description: "test stub for " + name,
    parameters: Type.Object({}),
    async execute() { return { content: [{ type: "text", text: name + ":ok" }] }; },
  };
}

async function rawSession(customTools) {
  const loader = buildResourceLoader({ cwd, agentDir });
  await loader.reload();
  const { session } = await createAgentSession({
    cwd,
    agentDir,
    sessionManager: SessionManager.inMemory(cwd),
    noTools: "all",
    tools: customTools.map((t) => t.name),
    customTools,
    resourceLoader: loader,
  });
  return session;
}

const backend = { callTool: async () => ({ ok: true }), askUser: async () => "ok" };

test("dq session exposes exactly the seven domain tools", async () => {
  const session = await createDqSession({ cwd, agentDir, backend });
  assert.deepEqual(session.getCallableToolNames().slice().sort(), EXPECTED);
  assert.deepEqual(session.getActiveToolNames().slice().sort(), EXPECTED);
  for (const builtin of ["bash", "read", "write", "edit", "grep", "find", "ls"]) {
    assert.equal(session.getToolDefinition(builtin), undefined, builtin + " must not exist");
  }
});

test("dq system prompt replaces the coding assistant prompt", async () => {
  const session = await createDqSession({ cwd, agentDir, backend });
  const prompt = session.systemPrompt;
  assert.match(prompt, /data quality agent/i);
  assert.doesNotMatch(prompt, /coding assistant/i);
  assert.match(prompt, /ask_user/);
});

test("an extra tool named bash is rejected at startup", async () => {
  const session = await rawSession([...buildStubTools(), extraTool("bash")]);
  assert.throws(
    () => assertToolInventory(session.getCallableToolNames()),
    (error) => error instanceof ToolInventoryError && /STARTUP ASSERTION FAILED/.test(error.message),
  );
});

test("a missing tool is rejected at startup", async () => {
  const tools = buildStubTools().filter((tool) => tool.name !== "ask_user");
  const session = await rawSession(tools);
  assert.throws(
    () => assertToolInventory(session.getCallableToolNames()),
    (error) => error instanceof ToolInventoryError,
  );
  assert.deepEqual(
    tools.map((tool) => tool.name),
    TOOL_NAMES.filter((name) => name !== "ask_user"),
  );
});