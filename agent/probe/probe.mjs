import { createAgentSession, SessionManager } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, "..", "..");
const workspace = resolve(repo, "workspace");
const agentDir = resolve(repo, "agent", ".pi-agent");
mkdirSync(workspace, { recursive: true });
mkdirSync(agentDir, { recursive: true });

const DOMAIN_TOOLS = [
  "inspect",
  "profile",
  "detect",
  "propose_plan",
  "commit_plan",
  "verify",
];
const ASK_USER = "ask_user";
const EXPECTED = [...DOMAIN_TOOLS, ASK_USER].sort();

const BUILTIN_NAMES = [
  "bash", "read", "write", "edit", "grep", "find", "ls", "powershell", "bash_output", "kill_bash",
];

function stubTool(name, description) {
  return {
    name,
    label: name,
    description,
    parameters: Type.Object({ note: Type.Optional(Type.String()) }),
    async execute() {
      return { content: [{ type: "text", text: `${name}:ok` }] };
    },
  };
}

const customTools = [
  ...DOMAIN_TOOLS.map((n) => stubTool(n, `probe stub for ${n}`)),
  stubTool(ASK_USER, "probe stub for ask_user"),
];

const result = await createAgentSession({
  cwd: workspace,
  agentDir,
  sessionManager: SessionManager.inMemory(workspace),
  noTools: "all",
  tools: [...DOMAIN_TOOLS, ASK_USER],
  customTools,
});

const session = result.session;
const active = session.getActiveToolNames().slice().sort();
const callable = session.getCallableToolNames().slice().sort();
const all = session.getAllTools().map((t) => t.name).sort();

const report = {
  pi_version: "1.4.0",
  node_version: process.version,
  expected: EXPECTED,
  active,
  callable,
  all_registered: all,
  builtin_visible: callable.filter((n) => BUILTIN_NAMES.includes(n)),
  builtin_active: active.filter((n) => BUILTIN_NAMES.includes(n)),
  bash_definition_present: session.getToolDefinition("bash") !== undefined,
  checks: {
    active_equals_expected: JSON.stringify(active) === JSON.stringify(EXPECTED),
    callable_equals_expected: JSON.stringify(callable) === JSON.stringify(EXPECTED),
    no_builtin_callable: callable.every((n) => !BUILTIN_NAMES.includes(n)),
  },
};

const out = resolve(here, "fixtures", "probe-session.json");
mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, JSON.stringify(report, null, 2) + "\n", "utf8");
console.log(JSON.stringify(report, null, 2));
const failed = Object.entries(report.checks).filter(([, v]) => !v);
if (failed.length) {
  console.error("PROBE FAILED:", failed.map(([k]) => k).join(", "));
  process.exit(1);
}
console.log("PROBE OK");