import {
  DefaultResourceLoader,
  SessionManager,
  createAgentSession,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { readFileSync } from "node:fs";
import { sha256Text } from "./audit-format.ts";
import { assertToolInventory, TOOL_NAMES } from "./manifest.ts";
import { buildDqTools, type DqToolBackend } from "./tools.ts";

export const SYSTEM_PROMPT = readFileSync(new URL("./system-prompt.md", import.meta.url), "utf8");
export const SYSTEM_PROMPT_SHA256 = sha256Text(SYSTEM_PROMPT);

export interface DqSessionOptions {
  cwd: string;
  agentDir: string;
}

/** Stub tools exist only for adversarial startup tests; they never touch data. */
export function buildStubTools() {
  return TOOL_NAMES.map((name) => ({
    name,
    label: name,
    description: "dq domain tool stub: " + name,
    parameters: Type.Object({}, { additionalProperties: false }),
    async execute(_id: string, params: unknown) {
      return {
        content: [{ type: "text" as const, text: name + ":stub:" + JSON.stringify(params ?? {}) }],
      };
    },
  }));
}

export function buildResourceLoader(options: DqSessionOptions) {
  return new DefaultResourceLoader({
    cwd: options.cwd,
    agentDir: options.agentDir,
    systemPrompt: SYSTEM_PROMPT,
    noExtensions: true,
    noSkills: true,
    noPromptTemplates: true,
    noThemes: true,
    noContextFiles: true,
  });
}

type ToolSet = ReturnType<typeof buildDqTools> | ReturnType<typeof buildStubTools>;

type CreateSessionOptions = NonNullable<Parameters<typeof createAgentSession>[0]>;

export interface CreateDqSessionOptions extends DqSessionOptions {
  /** Where domain tool calls go. Required: a session without a backend fails on first use. */
  backend: DqToolBackend;
  /** Explicit provider model for a shell; omitted in assembly-only tests. */
  model?: CreateSessionOptions["model"];
  /** Runtime that resolves credentials for `model`. */
  modelRuntime?: CreateSessionOptions["modelRuntime"];
  /** Test-only override, for startup assertions. */
  customTools?: ToolSet;
}

export async function createDqSession(options: CreateDqSessionOptions) {
  const loader = buildResourceLoader(options);
  await loader.reload();

  const customTools: ToolSet = options.customTools ?? buildDqTools(options.backend);

  const { session } = await createAgentSession({
    cwd: options.cwd,
    agentDir: options.agentDir,
    model: options.model,
    modelRuntime: options.modelRuntime,
    sessionManager: SessionManager.inMemory(options.cwd),
    noTools: "all",
    tools: [...TOOL_NAMES],
    customTools,
    resourceLoader: loader,
  });

  assertToolInventory(session.getCallableToolNames());
  return session;
}
