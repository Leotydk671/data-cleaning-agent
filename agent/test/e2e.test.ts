/**
 * End to end: Pi loop -> our tool -> PythonBridge -> dq_core -> back to the model.
 * The "model" is a local OpenAI-compatible stub, so this runs offline and fast.
 */
import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { ModelRuntime, SessionManager, createAgentSession } from "@earendil-works/pi-coding-agent";
import { TOOL_NAMES } from "../src/manifest.ts";
import { buildResourceLoader } from "../src/host.ts";
import { bridgeBackend, buildDqTools } from "../src/tools.ts";
import { bridgeFor, makeWorkspace, tempRoot } from "./helpers.ts";

function sse(res, delta, finish = null) {
  res.write("data: " + JSON.stringify({
    id: "chatcmpl-e2e",
    object: "chat.completion.chunk",
    created: 0,
    model: "mock-1",
    choices: [{ index: 0, delta, finish_reason: finish }],
  }) + "\n\n");
}

function startMockModel() {
  const requests = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      let payload = {};
      try { payload = JSON.parse(body); } catch { /* health or noise */ }
      if (req.method !== "POST") {
        res.writeHead(200).end("ok");
        return;
      }
      requests.push(payload);

      const sawToolResult = (payload.messages || []).some((message) => message.role === "tool");
      const toolCall = {
        id: "call_e2e_1",
        type: "function",
        function: { name: "inspect", arguments: JSON.stringify({ columns: null, limit: 2 }) },
      };

      if (payload.stream === false) {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({
          id: "chatcmpl-e2e",
          object: "chat.completion",
          created: 0,
          model: "mock-1",
          choices: [{
            index: 0,
            message: sawToolResult
              ? { role: "assistant", content: "I saw the rows." }
              : { role: "assistant", content: null, tool_calls: [toolCall] },
            finish_reason: sawToolResult ? "stop" : "tool_calls",
          }],
          usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
        }));
        return;
      }

      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-cache",
        connection: "keep-alive",
      });
      if (sawToolResult) {
        sse(res, { role: "assistant", content: "I saw the rows." });
        sse(res, {}, "stop");
      } else {
        sse(res, { role: "assistant", content: null, tool_calls: [{ index: 0, ...toolCall }] });
        sse(res, {}, "tool_calls");
      }
      res.write("data: [DONE]\n\n");
      res.end();
    });
  });

  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, port: server.address().port, requests });
    });
  });
}

test("a prompt reaches dq_core and the model sees real rows", async (t) => {
  const { workspace } = makeWorkspace(t);
  const mock = await startMockModel();
  t.after(() => mock.server.close());

  const agentDir = mkdtempSync(join(tempRoot, "node-agent-"));
  t.after(() => rmSync(agentDir, { recursive: true, force: true }));
  writeFileSync(join(agentDir, "models.json"), JSON.stringify({
    providers: {
      mock: {
        baseUrl: `http://127.0.0.1:${mock.port}/v1`,
        api: "openai-completions",
        apiKey: "dummy",
        models: [{
          id: "mock-1",
          name: "E2E Mock",
          reasoning: false,
          input: ["text"],
          contextWindow: 8192,
          maxTokens: 1024,
        }],
      },
    },
  }), "utf8");

  writeFileSync(join(agentDir, "auth.json"), "{}\n", "utf8");

  const modelRuntime = await ModelRuntime.create({
    modelsPath: join(agentDir, "models.json"),
    authPath: join(agentDir, "auth.json"),
    refreshOnCreate: false,
  });
  const model = modelRuntime.getModel("mock", "mock-1");
  assert.ok(model, "mock model must resolve");

  const loader = buildResourceLoader({ cwd: workspace, agentDir });
  await loader.reload();

  const { session } = await createAgentSession({
    cwd: workspace,
    agentDir,
    model,
    modelRuntime,
    sessionManager: SessionManager.inMemory(workspace),
    noTools: "all",
    tools: [...TOOL_NAMES],
    customTools: buildDqTools(bridgeBackend(bridgeFor(workspace, "guarded"))),
    resourceLoader: loader,
  });

  await session.prompt("Look at the data and tell me what you see.");
  await session.waitForIdle();

  const toolMessages = mock.requests
    .flatMap((request) => request.messages || [])
    .filter((message) => message.role === "tool");

  assert.ok(toolMessages.length >= 1, "the model must receive a tool result");
  const payloads = toolMessages.map((message) => JSON.parse(message.content));
  const first = payloads[0];
  assert.deepEqual(first.sample[0], { _rid: "1", id: "A", note: "x" });
  assert.equal(first.untrusted_content, true);
  assert.deepEqual(first.view.columns.map((column) => column.name), ["id", "note"]);

  const finalRequest = mock.requests[mock.requests.length - 1];
  assert.equal(finalRequest.messages.at(-1).role, "tool");

  session.dispose();
});