import { createAgentSession, SessionManager } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, "..", "..");
const workspace = resolve(repo, "workspace");
const agentDir = resolve(repo, "agent", ".pi-agent");

function stub(name) {
  return {
    name,
    label: name,
    description: "adversarial probe stub for " + name,
    parameters: Type.Object({ note: Type.Optional(Type.String()) }),
    async execute() { return { content: [{ type: "text", text: name + ":ok" }] }; },
  };
}

const names = ["inspect", "profile", "detect", "propose_plan", "commit_plan", "verify", "ask_user", "bash"];
const { session } = await createAgentSession({
  cwd: workspace,
  agentDir,
  sessionManager: SessionManager.inMemory(workspace),
  noTools: "all",
  tools: names,
  customTools: names.map(stub),
});

const callable = session.getCallableToolNames().slice().sort();
const report = {
  attempted: names,
  callable,
  bash_callable: callable.includes("bash"),
  bash_definition_present: session.getToolDefinition("bash") !== undefined,
  verdict: callable.includes("bash")
    ? "Pi does NOT block a custom tool named bash; host-side allowlist assertion is mandatory"
    : "Pi blocked the colliding name",
};
const out = resolve(here, "fixtures", "probe-adversarial.json");
writeFileSync(out, JSON.stringify(report, null, 2) + "\n", "utf8");
console.log(JSON.stringify(report, null, 2));