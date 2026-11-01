import http from "node:http";
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const logDir = resolve(here, "fixtures");
mkdirSync(logDir, { recursive: true });
const logFile = resolve(logDir, "mock-requests.jsonl");
const PORT = Number(process.env.MOCK_PORT || 8765);

function chunk(res, delta, finish = null) {
  res.write("data: " + JSON.stringify({
    id: "chatcmpl-mock",
    object: "chat.completion.chunk",
    created: 0,
    model: "mock-1",
    choices: [{ index: 0, delta, finish_reason: finish }],
  }) + "\n\n");
}

const server = http.createServer((req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    res.writeHead(200, { "content-type": "application/json" });
    res.end('{"ok":true}');
    return;
  }
  let body = "";
  req.on("data", (c) => { body += c; });
  req.on("end", () => {
    let payload = {};
    try { payload = JSON.parse(body); } catch {}
    appendFileSync(logFile, JSON.stringify({
      url: req.url,
      at: new Date().toISOString(),
      model: payload.model,
      message_roles: (payload.messages || []).map((m) => m.role),
      tool_names: (payload.tools || []).map((t) => t.function?.name ?? t.name),
      stream: payload.stream,
    }) + "\n", "utf8");

    const seenToolResult = (payload.messages || []).some((m) => m.role === "tool");
    if (payload.stream === false) {
      const message = seenToolResult
        ? { role: "assistant", content: "probe finished" }
        : { role: "assistant", content: null, tool_calls: [{
            id: "call_probe_1", type: "function",
            function: { name: "inspect", arguments: "{\"note\":\"probe\"}" },
          }] };
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({
        id: "chatcmpl-mock", object: "chat.completion", created: 0, model: "mock-1",
        choices: [{ index: 0, message, finish_reason: seenToolResult ? "stop" : "tool_calls" }],
        usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
      }));
      return;
    }

    res.writeHead(200, {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache",
      connection: "keep-alive",
    });
    if (seenToolResult) {
      chunk(res, { role: "assistant", content: "probe finished" });
      chunk(res, {}, "stop");
    } else {
      chunk(res, { role: "assistant", content: null, tool_calls: [{
        index: 0, id: "call_probe_1", type: "function",
        function: { name: "inspect", arguments: "{\"note\":\"probe\"}" },
      }] });
      chunk(res, {}, "tool_calls");
    }
    res.write("data: [DONE]\n\n");
    res.end();
  });
});

server.listen(PORT, "127.0.0.1", () => {
  console.log("mock provider listening on " + PORT);
});