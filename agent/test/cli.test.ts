import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { CliEofError, parseCliArgs, runCli } from "../src/cli.ts";
import { TOOL_NAMES } from "../src/manifest.ts";
import { bridgeFor, makeWorkspace, pythonPath, repoRoot, setCellPlan, tempRoot } from "./helpers.ts";

class MemoryWriter {
  #chunks: string[] = [];
  write(chunk: unknown): boolean {
    this.#chunks.push(String(chunk));
    return true;
  }
  text(): string {
    return this.#chunks.join("");
  }
}

type Answer = string | ((prompt: string, output: string) => string);

function scriptedIO(answers: Answer[], isTTY = true) {
  const stdout = new MemoryWriter();
  const stderr = new MemoryWriter();
  let index = 0;
  let reading = false;
  const io = {
    stdout,
    stderr,
    isTTY,
    async readLine(prompt: string): Promise<string> {
      if (!isTTY) throw new Error("readLine must not be called without a TTY");
      if (reading) throw new Error("readLine called while another prompt is still open");
      reading = true;
      try {
        stdout.write(prompt);
        await new Promise<void>((resolve) => setImmediate(resolve));
        if (index >= answers.length) throw new CliEofError();
        const answer = answers[index];
        index += 1;
        const value = typeof answer === "function" ? answer(prompt, stdout.text()) : answer;
        stdout.write(value + "\n");
        return value;
      } finally {
        reading = false;
      }
    },
    close() {},
  };
  return { io: io as any, stdout, stderr };
}

function sse(res, delta, finish = null, usage = null) {
  const payload = {
    id: "chatcmpl-cli",
    object: "chat.completion.chunk",
    created: 0,
    model: "mock-1",
    choices: [{ index: 0, delta, finish_reason: finish }],
  };
  if (usage) payload.usage = usage;
  res.write("data: " + JSON.stringify(payload) + "\n\n");
}

function lastToolPayload(messages) {
  const toolMessages = (messages || []).filter((message) => message.role === "tool");
  if (!toolMessages.length) return { kind: "start", payload: null };
  const content = toolMessages[toolMessages.length - 1].content;
  try {
    const payload = JSON.parse(content);
    if (payload && payload.host_action) return { kind: "applied", payload };
    if (payload && Array.isArray(payload.sample)) return { kind: "inspect", payload };
    if (payload && Array.isArray(payload.results)) return { kind: "verified", payload };
    if (payload && typeof payload.proposal_id === "string" && typeof payload.preview_hash === "string") {
      return { kind: "propose", payload };
    }
    if (payload && typeof payload.question_id === "string" && payload.approval === false) {
      return { kind: "asked", payload };
    }
  } catch {
    // An error tool result is a terminal state for this test model.
  }
  return { kind: "error", payload: String(content) };
}

function nextToolCall(kind, payload, scenario = "normal") {
  if (kind === "start") {
    if (scenario === "parallel_ask") {
      return [1, 2, 3].map((number) => ({
        id: `call_cli_ask_${number}`,
        type: "function",
        function: {
          name: "ask_user",
          arguments: JSON.stringify({
            kind: "preference",
            question: `Parallel question ${number}?`,
            reason: `Synthetic parallel prompt ${number} for the host queue regression test.`,
            checked: [],
            options: [
              { label: "first", effect: "Choose the first option", recommended: true, writes: true },
              { label: "second", effect: "Choose the second option", writes: true },
            ],
            default: "keep_as_is",
            blocking: false,
          }),
        },
      }));
    }
    if (scenario === "ask") {
      return {
        id: "call_cli_ask",
        type: "function",
        function: {
          name: "ask_user",
          arguments: JSON.stringify({
            kind: "preference",
            question: "N/A should be treated as missing or as a known category?",
            reason: "N/A is 12% of the column and its distribution differs from the other missing markers.",
            checked: [],
            options: [
              { label: "missing", effect: "Handle it like the other 87 missing values", recommended: true, writes: true },
              { label: "category", effect: "Keep the value and exclude it from missingness", writes: true },
            ],
            default: "keep_as_is",
            blocking: false,
          }),
        },
      };
    }
    return {
      id: "call_cli_inspect",
      type: "function",
      function: { name: "inspect", arguments: JSON.stringify({ columns: null, limit: 2 }) },
    };
  }
  if (kind === "asked") return null;
  if (kind === "inspect") {
    return {
      id: "call_cli_propose",
      type: "function",
      function: {
        name: "propose_plan",
        arguments: JSON.stringify({ plan: setCellPlan(payload.version) }),
      },
    };
  }
  // There is deliberately no commit_plan call: the host applies the proposal.
  return null;
}

function startScriptedModel(scenario = "normal", chooseToolCall = nextToolCall) {
  const requests: any[] = [];
  let requestCount = 0;
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      if (req.method !== "POST") {
        res.writeHead(200).end("ok");
        return;
      }
      const payload = JSON.parse(body);
      requests.push(payload);
      requestCount += 1;
      if (scenario === "flaky" && requestCount === 1) {
        res.writeHead(529, { "content-type": "application/json" });
        res.end(JSON.stringify({
          error: { message: "gateway overload", type: "upstream_error" },
        }));
        return;
      }
      const state = lastToolPayload(payload.messages || []);
      const selected = chooseToolCall(state.kind, state.payload, scenario);
      const calls = Array.isArray(selected) ? selected : selected ? [selected] : [];
      if (payload.stream === false) {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({
          id: "chatcmpl-cli",
          object: "chat.completion",
          created: 0,
          model: "mock-1",
          choices: [{
            index: 0,
            message: calls.length
              ? { role: "assistant", content: null, tool_calls: calls }
              : { role: "assistant", content: state.kind === "error" ? "Stopped after rejection." : "Done." },
            finish_reason: calls.length ? "tool_calls" : "stop",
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
      if (calls.length) {
        sse(res, {
          role: "assistant",
          content: null,
          tool_calls: calls.map((call, index) => ({ index, ...call })),
        });
        sse(res, {}, "tool_calls", { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 });
      } else {
        sse(res, { role: "assistant", content: state.kind === "error" ? "Stopped after rejection." : "Done." });
        sse(res, {}, "stop", { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 });
      }
      res.write("data: [DONE]\n\n");
      res.end();
    });
  });
  return new Promise<{ server; port: number; requests: any[] }>((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, port: (server.address() as any).port, requests });
    });
  });
}

function makeAgentDir(t, port: number): string {
  const agentDir = mkdtempSync(join(tempRoot, "cli-agent-"));
  t.after(() => rmSync(agentDir, { recursive: true, force: true }));
  writeFileSync(join(agentDir, "models.json"), JSON.stringify({
    providers: {
      mock: {
        baseUrl: `http://127.0.0.1:${port}/v1`,
        api: "openai-completions",
        apiKey: "dummy",
        models: [{
          id: "mock-1",
          name: "CLI Mock",
          reasoning: false,
          input: ["text"],
          contextWindow: 8192,
          maxTokens: 1024,
        }],
      },
    },
  }), "utf8");
  writeFileSync(join(agentDir, "auth.json"), "{}\n", "utf8");
  writeFileSync(join(agentDir, "settings.json"), JSON.stringify({
    retry: { enabled: true, maxRetries: 3, baseDelayMs: 10 },
  }), "utf8");
  return agentDir;
}

function cliArgs(workspace: string, agentDir: string, extra: string[]) {
  return [
    "--workspace", workspace,
    "--agent-dir", agentDir,
    "--python", pythonPath,
    "--model", "mock/mock-1",
    "--mode", "review",
    ...extra,
  ];
}

function auditText(workspace: string): string {
  const directory = join(workspace, ".state", "agent-cli");
  const files = readdirSync(directory).filter((name) => name.endsWith(".jsonl"));
  assert.equal(files.length, 1);
  return readFileSync(join(directory, files[0]), "utf8");
}
function lastToolResult(requests: any[]): any {
  const toolMessages = requests
    .flatMap((request) => request.messages || [])
    .filter((message) => message.role === "tool");
  assert.ok(toolMessages.length > 0, "the model must have received a tool result");
  return JSON.parse(toolMessages[toolMessages.length - 1].content);
}

const approveWithShownPrefix: Answer = (_prompt, output) => {
  const match = [...output.matchAll(/preview_hash ([0-9a-f]{6})/g)].at(-1);
  assert.ok(match, "approval card must show the hash prefix: " + output);
  return match[1];
};

test("CLI refuses to start without a TTY instead of skipping approval", async (t) => {
  const { workspace } = makeWorkspace(t);
  const { io, stderr } = scriptedIO([], false);
  const code = await runCli(cliArgs(workspace, join(tempRoot, "unused-agent"), ["--task", "inspect"]), { io });
  assert.equal(code, 2);
  assert.match(stderr.text(), /tty_required/);
});

test("rejecting the proposal leaves HEAD and the version store unchanged", async (t) => {
  const { workspace } = makeWorkspace(t);
  const before = bridgeFor(workspace, "review");
  const statusBefore = await before.workspaceStatus();
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout } = scriptedIO(["n"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--once", "--task", "clean the note column"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已拒绝/);

  const after = bridgeFor(workspace, "review");
  const statusAfter = await after.workspaceStatus();
  assert.equal(statusAfter.head, statusBefore.head);
  assert.equal(statusAfter.versions.length, 1);
  const modelTools = mock.requests[0].tools.map((tool) => tool.function.name).sort();
  assert.deepEqual(modelTools, [...TOOL_NAMES].sort());
  assert.equal(modelTools.includes("commit_plan"), false);
  const rejected = lastToolResult(mock.requests);
  assert.equal(rejected.host_action.decision, "rejected");
  assert.equal(rejected.host_action.committed, false);
  assert.equal(rejected.approval_summary, undefined);
  assert.equal(rejected.approval_view, undefined);
  assert.equal(rejected.model_view, undefined);
  assert.match(auditText(workspace), /"decision":"rejected"/);
});

test("order demo rejects a name change, then commits and verifies email cleanup", async (t) => {
  const source = readFileSync(join(repoRoot, "tests/fixtures/a2-small.csv"), "utf8");
  const { workspace, head } = makeWorkspace(t, source);
  const bridge = bridgeFor(workspace);
  const inspectArgs = { columns: null, limit: 5 };
  const before = await bridge.callTool("inspect", inspectArgs);
  const emailStep = {
    step_id: "email_only",
    op: "normalize_text",
    params: { column: "email", operations: ["strip", "casefold"] },
    scope: { kind: "all" },
  };
  const nameStep = {
    ...emailStep,
    step_id: "change_name_case",
    params: { column: "customer_name", operations: ["casefold"] },
  };
  const mock = await startScriptedModel("normal", (kind, payload) => {
    if (kind === "start") return nextToolCall(kind, payload);
    if (kind === "inspect" || (kind === "applied" && payload.host_action.decision === "rejected")) {
      const steps = kind === "inspect" ? [emailStep, nameStep] : [emailStep];
      return {
        id: kind === "inspect" ? "call_demo_first" : "call_demo_revised",
        type: "function",
        function: {
          name: "propose_plan",
          arguments: JSON.stringify({ plan: { plan_version: 1, base_version: head, steps } }),
        },
      };
    }
    if (kind === "applied" && payload.host_action.committed) {
      return {
        id: "call_demo_verify",
        type: "function",
        function: {
          name: "verify",
          arguments: JSON.stringify({
            version: payload.host_action.commit.version,
            assertions: [{ kind: "row_delta_eq", value: 0 }],
          }),
        },
      };
    }
    return null;
  });
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout, stderr } = scriptedIO(["n", approveWithShownPrefix]);
  const task = "Only trim and lowercase email. Keep all other values unchanged.";
  const code = await runCli(cliArgs(workspace, agentDir, ["--once", "--task", task]), { io });

  assert.equal(code, 0, stdout.text() + stderr.text());
  assert.match(stdout.text(), /已拒绝[\s\S]*已提交/);
  const records = auditText(workspace).trim().split("\n").map((line) => JSON.parse(line));
  assert.deepEqual(
    records.filter((record) => record.type === "approval.decision").map((record) => record.decision),
    ["rejected", "approved"],
  );
  assert.equal(records.filter((record) => record.type === "approval.commit").length, 1);
  assert.equal(lastToolResult(mock.requests).ok, true, "the post-commit verification must pass");
  const after = await bridge.callTool("inspect", inspectArgs);
  assert.equal(after.sample.length, 5);
  assert.deepEqual(
    after.sample,
    before.sample.map((row) => ({ ...row, email: row.email.trim().toLowerCase() })),
  );
  assert.equal(before.sample.filter((row, index) => row.email !== after.sample[index].email).length, 2);
});

test("three wrong hash prefixes reject without committing", async (t) => {
  const { workspace } = makeWorkspace(t);
  const before = bridgeFor(workspace, "review");
  const statusBefore = await before.workspaceStatus();
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout } = scriptedIO(["000000", "000000", "000000"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--once", "--task", "clean the note column"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已拒绝/);

  const statusAfter = await bridgeFor(workspace, "review").workspaceStatus();
  assert.equal(statusAfter.head, statusBefore.head);
  assert.equal(statusAfter.versions.length, 1);
});

test("approval commits, then the human /revert command restores HEAD", async (t) => {
  const { workspace } = makeWorkspace(t);
  const initial = await bridgeFor(workspace, "review").workspaceStatus();
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout } = scriptedIO([
    approveWithShownPrefix,
    `/revert ${initial.head}`,
    initial.head,
    "/quit",
  ]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--task", "clean the note column"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已提交/);
  assert.match(stdout.text(), /已回滚到/);
  const applied = lastToolResult(mock.requests);
  assert.equal(applied.host_action.decision, "approved");
  assert.equal(applied.host_action.committed, true);
  assert.match(applied.host_action.commit.version, /^v_/);
  assert.equal(applied.approval_summary, undefined);
  assert.equal(applied.approval_view, undefined);
  assert.equal(applied.model_view, undefined);
  assert.equal(typeof applied.summary, "string");
  assert.equal(applied.card_sha12.length, 12);
  assert.equal(applied.host_action.commit.impact, undefined);
  assert.equal(applied.host_action.commit.already_committed, false);

  const bridge = bridgeFor(workspace, "review");
  const statusAfter = await bridge.workspaceStatus();
  assert.equal(statusAfter.head, initial.head);
  assert.equal(statusAfter.versions.length, 2);
  const inspected = await bridge.callTool("inspect", { columns: null, limit: 1 });
  assert.equal(inspected.sample[0].note, "x");
  const log = auditText(workspace);
  assert.match(log, /"decision":"approved"/);
  assert.match(log, /"type":"approval_view_shown"/);
  assert.match(log, /"proposalSummarySha256"/);
  assert.match(log, /"type":"host.revert"/);
  assert.match(log, /"prompt_sha256":"[0-9a-f]{64}"/);
  assert.match(log, /"tool_contract_sha256":"[0-9a-f]{64}"/);
  assert.doesNotMatch(stdout.text(), /你>/);
  assert.equal((stdout.text().match(/clean the note column/g) ?? []).length, 1);
  const records = log.trim().split("\n").map((line) => JSON.parse(line));
  assert.equal(
    records.filter((record) => record.type === "assistant.message" && record.text === "clean the note column").length,
    0,
  );
  const usage = records.find((record) => record.type === "model.usage");
  assert.ok(usage, "CLI must record model.usage on assistant message_end");
  assert.equal(usage.available, true);
  assert.equal(usage.input, 11);
  assert.equal(usage.output, 3);
  assert.equal(usage.total_tokens, 14);
});
test("d exports a verified diff and only prints the path", async (t) => {
  const { workspace } = makeWorkspace(t);
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout } = scriptedIO(["d", approveWithShownPrefix, "/quit"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--task", "clean the note column"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已导出已校验 diff/);
  assert.match(stdout.text(), /共 \d+ 行/);
  const openHint = process.platform === "win32"
    ? /notepad '[^']*\.diff\.txt'/
    : process.platform === "darwin"
      ? /open -t '[^']*\.diff\.txt'/
      : /xdg-open '[^']*\.diff\.txt'/;
  assert.match(stdout.text(), openHint);
  assert.match(stdout.text(), /已提交/);
  const applied = lastToolResult(mock.requests);
  assert.equal(applied.host_action.committed, true);
  const log = auditText(workspace);
  assert.match(log, /"type":"diff_exported"/);
});
test("a human /export is blocked without verify and succeeds after the host gate passes", async (t) => {
  const { workspace } = makeWorkspace(t);
  const output = join(tempRoot, `cli-export-${Date.now()}-${Math.random().toString(16).slice(2)}`, "cleaned.csv");
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);

  const first = scriptedIO([`/export "${output}"`, "/quit"]);
  const firstCode = await runCli(cliArgs(workspace, agentDir, []), { io: first.io });
  assert.equal(firstCode, 0, first.stdout.text());
  assert.match(first.stderr.text(), /export_blocked/);
  assert.equal(existsSync(output), false);

  const bridge = bridgeFor(workspace, "review");
  await bridge.callTool("verify", { assertions: [{ kind: "row_count_leq", value: 10 }], version: null });
  const second = scriptedIO([`/export "${output}"`, "/quit"]);
  const secondCode = await runCli(cliArgs(workspace, agentDir, []), { io: second.io });
  assert.equal(secondCode, 0, second.stdout.text());
  assert.match(second.stdout.text(), /transport/);
  assert.match(second.stdout.text(), /CSV:/);
  assert.equal(existsSync(output), true);
  assert.equal(existsSync(join(output, "..", "report.json")), true);
});

test("an approved commit passes verify before any revert", async (t) => {
  const { workspace } = makeWorkspace(t);
  const initial = await bridgeFor(workspace, "review").workspaceStatus();
  const mock = await startScriptedModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout } = scriptedIO([approveWithShownPrefix, "/quit"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--task", "clean the note column"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已提交/);
  const applied = lastToolResult(mock.requests);
  assert.equal(applied.host_action.decision, "approved");
  assert.equal(applied.host_action.committed, true);
  assert.match(applied.host_action.commit.version, /^v_/);

  const bridge = bridgeFor(workspace, "review");
  const status = await bridge.workspaceStatus();
  assert.notEqual(status.head, initial.head);
  assert.equal(status.versions.length, 2);

  const verified = await bridge.callTool("verify", {
    assertions: [
      { kind: "unique", columns: ["id"] },
      { kind: "no_nulls", columns: ["note"] },
      { kind: "row_count_leq", value: 2 },
    ],
  }) as any;
  assert.equal(verified.version, status.head);
  assert.equal(verified.ok, true, JSON.stringify(verified));
  assert.deepEqual(verified.results.map((item) => item.ok), [true, true, true]);
  assert.equal(verified.oracle_visible, false);
});
function startFailingModel(status = 401) {
  const server = http.createServer((req, res) => {
    req.resume();
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: { message: "mock model unavailable", type: "invalid_request_error" } }));
  });
  return new Promise<{ server; port: number }>((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({ server, port: (server.address() as any).port }));
  });
}

test("--once exits non-zero when the model turn fails", async (t) => {
  const { workspace } = makeWorkspace(t);
  const mock = await startFailingModel();
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const before = await bridgeFor(workspace, "review").workspaceStatus();
  const { io, stdout, stderr } = scriptedIO([]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--once", "--task", "inspect"]), { io });
  assert.equal(code, 1, stdout.text() + stderr.text());
  assert.match(stderr.text(), /模型本轮失败/);

  const after = await bridgeFor(workspace, "review").workspaceStatus();
  assert.equal(after.head, before.head);
  assert.equal(after.versions.length, 1);
});
test("ask_user renders a structured card, records the answer and never approves", async (t) => {
  const { workspace } = makeWorkspace(t);
  const fake = await startScriptedModel("ask");
  t.after(() => fake.server.close());
  const agentDir = makeAgentDir(t, fake.port);
  const { io, stdout } = scriptedIO(["why 2", "risk", "note", "1"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["check the data"]), { io });
  assert.equal(code, 0, stdout.text());
  const text = stdout.text();
  assert.match(text, /\[主动澄清\] · 偏好/);
  assert.match(text, /第 1 个问题/);
  assert.match(text, /其他（自行输入）/);
  assert.match(text, /选它之后仍需 propose_plan 和审批/);
  assert.match(text, /已采用|已导出/);

  const audit = auditText(workspace);
  assert.match(audit, /"type":"tool.start","tool":"ask_user"/);
  assert.match(audit, /"type":"question.asked"/);
  assert.match(audit, /"origin":"agent_initiated"/);
  assert.match(audit, /"type":"question.viewed_reason"/);
  assert.match(audit, /"type":"question.viewed_risk"/);
  assert.match(audit, /"type":"question.note_exported"/);
  assert.match(audit, /"type":"question.answered"/);
  assert.match(audit, /"choice_index":1/);
  assert.doesNotMatch(audit, /"type":"approval.commit"/);

  const directory = join(workspace, ".state", "agent-cli");
  const decisions = readdirSync(directory).filter((name) => name.endsWith(".decisions.md"));
  assert.equal(decisions.length, 1);
  const decisionsText = readFileSync(join(directory, decisions[0]), "utf8");
  assert.match(decisionsText, /## Q1 · 偏好 · 非阻塞/);
  assert.match(decisionsText, /N\/A should be treated as missing or as a known category\?/);
  assert.match(decisionsText, /决定：\*\*1\. missing\*\*/);
  assert.match(decisionsText, /知情记录：看过理由、看过影响/);
});

test("parallel ask_user calls are queued so every prompt gets its own answer", { timeout: 10000 }, async (t) => {
  const { workspace } = makeWorkspace(t);
  const fake = await startScriptedModel("parallel_ask");
  t.after(() => fake.server.close());
  const agentDir = makeAgentDir(t, fake.port);
  const { io, stdout } = scriptedIO(["1", "2", "1"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["check the data"]), { io });
  assert.equal(code, 0, stdout.text());
  const text = stdout.text();
  assert.equal((text.match(/\[主动澄清\]/g) || []).length, 3);

  const records = auditText(workspace).trim().split("\n").map((line) => JSON.parse(line));
  const asked = records.filter((record) => record.type === "question.asked");
  const answered = records.filter((record) => record.type === "question.answered");
  assert.equal(asked.length, 3);
  assert.equal(answered.length, 3);
  assert.deepEqual(
    answered.map((record) => record.question_id),
    asked.map((record) => record.question_id),
  );
  assert.deepEqual(answered.map((record) => record.choice_index), [1, 2, 1]);
  assert.deepEqual(
    records
      .filter((record) => record.type === "question.asked" || record.type === "question.answered")
      .map((record) => record.type),
    [
      "question.asked", "question.answered",
      "question.asked", "question.answered",
      "question.asked", "question.answered",
    ],
  );
});

test("--max-questions is configurable and bounded", () => {
  const parsed = parseCliArgs(["--model", "mock/mock-1", "--max-questions", "3"], {} as NodeJS.ProcessEnv);
  assert.equal(parsed.maxQuestions, 3);
  assert.throws(() => parseCliArgs(["--model", "mock/mock-1", "--max-questions", "0"], {} as NodeJS.ProcessEnv), /1\.\.50/);
});

test("an empty answer adopts the conservative default and records it as such", async (t) => {
  const { workspace } = makeWorkspace(t);
  const fake = await startScriptedModel("ask");
  t.after(() => fake.server.close());
  const agentDir = makeAgentDir(t, fake.port);
  const { io, stdout } = scriptedIO([""]);

  const code = await runCli(cliArgs(workspace, agentDir, ["check the data"]), { io });
  assert.equal(code, 0, stdout.text());
  assert.match(stdout.text(), /已采用保守回退/);

  const audit = auditText(workspace);
  assert.match(audit, /"type":"question.defaulted"/);
  assert.match(audit, /"default":"keep_as_is"/);
  assert.doesNotMatch(audit, /"type":"question.answered"/);

  const directory = join(workspace, ".state", "agent-cli");
  const decisions = readdirSync(directory).filter((name) => name.endsWith(".decisions.md"));
  const decisionsText = readFileSync(join(directory, decisions[0]), "utf8");
  assert.match(decisionsText, /这是默认值，不是用户确认/);
});

test("a retry that succeeds is audited as recovered, not as a failed turn", async (t) => {
  const { workspace } = makeWorkspace(t);
  const mock = await startScriptedModel("flaky");
  t.after(() => mock.server.close());
  const agentDir = makeAgentDir(t, mock.port);
  const { io, stdout, stderr } = scriptedIO(["n"]);

  const code = await runCli(cliArgs(workspace, agentDir, ["--once", "--task", "clean the note column"]), { io });

  assert.equal(code, 0, stdout.text() + stderr.text());
  const records = auditText(workspace).trim().split("\n").map((line) => JSON.parse(line));
  const retryStart = records.find((record) => record.type === "pi.auto_retry_start");
  assert.ok(retryStart, "retry must be recorded");
  assert.equal(retryStart.attempt, 1);
  assert.equal(retryStart.maxAttempts, 3);
  assert.equal(typeof retryStart.delayMs, "number");
  assert.match(retryStart.errorMessage, /529/);
  const retryEnd = records.find((record) => record.type === "pi.auto_retry_end");
  assert.ok(retryEnd, "retry end must be recorded");
  assert.equal(retryEnd.success, true);
  const turnStarts = records.filter((record) => record.type === "pi.turn_start");
  assert.ok(turnStarts.length >= 2, "each model attempt must start a new turn window");
  const retryIndex = records.findIndex((record) => record.type === "pi.auto_retry_start");
  const lastTurnBeforeRetry = records
    .map((record, index) => ({ record, index }))
    .filter((item) => item.record.type === "pi.turn_start" && item.index < retryIndex)
    .at(-1);
  assert.ok(lastTurnBeforeRetry, "the failed turn must have a turn_start boundary");
  assert.ok(
    records.some((record, index) => record.type === "pi.turn_start" && index > retryIndex),
    "the retried attempt must start a new turn window",
  );
  const recovered = records.find((record) => record.type === "pi.retry_recovered");
  assert.ok(recovered, "recovered retry must be recorded");
  assert.equal(recovered.attempts, 1);
  assert.equal(recovered.model_projection, "pi_omitted_failed_attempt");
  assert.equal(records.some((record) => record.type === "agent.error"), false);
  assert.match(stderr.text(), /重试 1\/3/);
});
