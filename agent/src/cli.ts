/**
 * Thin human-facing shell for the dq agent.
 *
 * The model sees only the seven registered dq tools. Approval, status, revert
 * and quit are host commands handled here; they are never sent to the model.
 *
 * Approval is deliberately fail-closed: it requires a TTY and the first six
 * characters of the core-generated preview hash. `n`, blank input, a wrong
 * prefix, EOF, or any non-TTY path all mean "not approved".
 */
import { appendFileSync, existsSync, mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { fileURLToPath } from "node:url";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import { createDqSession } from "./host.ts";
import type { ToolName } from "./manifest.ts";
import { BridgeError, PythonBridge, type Autonomy } from "./python-bridge.ts";
import { bridgeBackend, type DqToolBackend } from "./tools.ts";

const HELP = `dq 数据质量智能体（最薄 CLI）

用法：
  node src/cli.ts --workspace <工作区> --model <provider/model> [任务文本]

选项：
  --workspace <path>   已初始化的 dq 工作区（默认 .dq）
  --mode <mode>        review（逐提案审批档，默认）或 guarded（风险分级档）
  --model <id>         模型引用，例如 anthropic/claude-...；必须配置在 agentDir
  --agent-dir <path>   模型与凭据配置目录（默认 agent/.pi-agent）
  --python <path>      dq_core 使用的 Python（默认项目内 .conda）
  --once               只处理首个任务，然后退出
  --task <text>        任务文本；也可以直接写位置参数
  --help               显示本说明

会话内的人类命令（不会发送给模型）：
  /status              显示 HEAD、版本和事件数
  /revert <version>    回滚 HEAD；需要再次输入目标版本确认
  /quit                退出
  /help                显示命令

安全边界：
  - 只有模型可见的 7 个工具能被模型调用；revert 不是模型工具。
  - 审批发生在 propose_plan 预览之后、commit_plan 执行之前。
  - 批准必须输入 preview_hash 前 6 位；没有 --yes，也不从管道读取批准。
  - 输入 n、空行、错误前缀或遇到 EOF 都视为拒绝，数据不变。
`;

export interface CliIO {
  stdout: NodeJS.WritableStream;
  stderr: NodeJS.WritableStream;
  isTTY: boolean;
  readLine(prompt: string): Promise<string>;
  close(): void;
}

export interface CliDependencies {
  io?: CliIO;
  env?: NodeJS.ProcessEnv;
}

export class CliEofError extends Error {
  constructor() {
    super("terminal input ended");
    this.name = "CliEofError";
  }
}

export class CliUsageError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CliUsageError";
  }
}

interface CliOptions {
  workspace: string;
  mode: Autonomy;
  model?: string;
  agentDir: string;
  pythonPath: string;
  once: boolean;
  task?: string;
  help: boolean;
}

interface ProposalView {
  proposalId: string;
  previewHash: string;
  risk: string;
  needsApproval: boolean;
  summary: Record<string, unknown>;
}

type ReviewDecision = "approved" | "rejected";

interface ReviewRecord {
  proposal: ProposalView;
  decision: ReviewDecision;
}

function createTerminalIO(): CliIO {
  const terminal = Boolean(process.stdin.isTTY && process.stdout.isTTY);
  const rl = createInterface({ input: process.stdin, output: process.stdout, terminal });
  let closed = false;
  rl.on("close", () => {
    closed = true;
  });
  return {
    stdout: process.stdout,
    stderr: process.stderr,
    isTTY: terminal,
    async readLine(prompt: string): Promise<string> {
      if (closed) throw new CliEofError();
      try {
        return await rl.question(prompt);
      } catch (error) {
        if (closed || (error instanceof Error && error.name === "AbortError")) throw new CliEofError();
        throw error;
      }
    },
    close() {
      if (!closed) rl.close();
    },
  };
}

function defaultPythonPath(env: NodeJS.ProcessEnv): string {
  if (env.DQ_PYTHON) return env.DQ_PYTHON;
  const repoRoot = resolve(import.meta.dirname, "..", "..");
  const bundled = process.platform === "win32"
    ? join(repoRoot, ".conda", "python.exe")
    : join(repoRoot, ".conda", "bin", "python3");
  return existsSync(bundled) ? bundled : "python";
}

function optionValue(argv: string[], index: number, option: string): [string, number] {
  const value = argv[index + 1];
  if (value === undefined || value.startsWith("--")) {
    throw new CliUsageError(`${option} 需要一个值`);
  }
  return [value, index + 1];
}

export function parseCliArgs(argv: string[], env: NodeJS.ProcessEnv = process.env): CliOptions {
  const options: CliOptions = {
    workspace: resolve(process.cwd(), ".dq"),
    mode: "review",
    agentDir: resolve(import.meta.dirname, "..", ".pi-agent"),
    pythonPath: defaultPythonPath(env),
    once: false,
    help: false,
  };
  const positional: string[] = [];
  let task: string | undefined;

  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (argument === "--help" || argument === "-h") {
      options.help = true;
    } else if (argument === "--once") {
      options.once = true;
    } else if (argument === "--workspace") {
      [options.workspace, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--workspace=")) {
      options.workspace = argument.slice("--workspace=".length);
    } else if (argument === "--mode") {
      const [value, next] = optionValue(argv, index, argument);
      if (value !== "review" && value !== "guarded") throw new CliUsageError("--mode 只能是 review 或 guarded");
      options.mode = value;
      index = next;
    } else if (argument.startsWith("--mode=")) {
      const value = argument.slice("--mode=".length);
      if (value !== "review" && value !== "guarded") throw new CliUsageError("--mode 只能是 review 或 guarded");
      options.mode = value;
    } else if (argument === "--model") {
      [options.model, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--model=")) {
      options.model = argument.slice("--model=".length);
    } else if (argument === "--agent-dir") {
      [options.agentDir, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--agent-dir=")) {
      options.agentDir = argument.slice("--agent-dir=".length);
    } else if (argument === "--python") {
      [options.pythonPath, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--python=")) {
      options.pythonPath = argument.slice("--python=".length);
    } else if (argument === "--task") {
      [task, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--task=")) {
      task = argument.slice("--task=".length);
    } else if (argument.startsWith("-")) {
      throw new CliUsageError(`未知选项 ${argument}`);
    } else {
      positional.push(argument);
    }
  }

  options.workspace = resolve(options.workspace);
  options.agentDir = resolve(options.agentDir);
  options.pythonPath = options.pythonPath === "python" ? "python" : resolve(options.pythonPath);
  const positionalTask = positional.join(" ").trim();
  options.task = [task, positionalTask].filter(Boolean).join(" ").trim() || undefined;
  return options;
}

async function resolveModel(agentDir: string, reference: string): Promise<{
  modelRuntime: ModelRuntime;
  model: NonNullable<ReturnType<ModelRuntime["getModel"]>>;
}> {
  const modelsPath = join(agentDir, "models.json");
  if (!existsSync(modelsPath)) {
    throw new Error(`models.json 不存在：${modelsPath}`);
  }
  const authPath = join(agentDir, "auth.json");
  const modelRuntime = await ModelRuntime.create({ modelsPath, authPath, refreshOnCreate: false });
  const separator = reference.indexOf("/");
  if (separator <= 0 || separator === reference.length - 1) {
    throw new CliUsageError("--model 必须写成 provider/model");
  }
  const provider = reference.slice(0, separator);
  const modelId = reference.slice(separator + 1);
  const model = modelRuntime.getModel(provider, modelId);
  if (!model) throw new Error(`找不到模型 ${provider}/${modelId}`);
  return { modelRuntime, model };
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function boolValue(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function proposalView(value: unknown): ProposalView | null {
  const body = objectValue(value);
  if (!body) return null;
  const proposalId = stringValue(body.proposal_id);
  const previewHash = stringValue(body.preview_hash);
  const risk = stringValue(body.risk);
  const needsApproval = boolValue(body.needs_approval);
  const summary = objectValue(body.approval_summary);
  if (!proposalId || !previewHash || !risk || needsApproval === null || !summary) return null;
  return { proposalId, previewHash, risk, needsApproval, summary };
}

function messageText(message: unknown): string {
  const body = objectValue(message);
  if (!body) return "";
  if (typeof body.content === "string") return body.content;
  if (!Array.isArray(body.content)) return "";
  return body.content
    .map((part) => {
      const item = objectValue(part);
      return item && item.type === "text" && typeof item.text === "string" ? item.text : "";
    })
    .join("");
}

function escapeUnsafeText(value: string): string {
  return value
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/g, (character) => {
      return "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0");
    })
    .replace(/[\u061C\u200E\u200F\u202A-\u202E\u2066-\u2069]/g, (character) => {
      return "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0");
    });
}

function displayJson(value: unknown): string {
  try {
    return escapeUnsafeText(JSON.stringify(value, null, 2) ?? String(value));
  } catch {
    return escapeUnsafeText(String(value));
  }
}

function clipAudit(value: unknown, limit = 40_000): string {
  const text = displayJson(value);
  return text.length <= limit ? text : text.slice(0, limit) + "\n... [ clipped ]";
}

class AuditLog {
  readonly path: string;
  #sequence = 0;

  constructor(workspace: string, runId: string) {
    const directory = join(workspace, ".state", "agent-cli");
    mkdirSync(directory, { recursive: true });
    this.path = join(directory, `${runId}.jsonl`);
  }

  write(type: string, data: Record<string, unknown> = {}): void {
    this.#sequence += 1;
    const record = {
      timestamp: new Date().toISOString(),
      sequence: this.#sequence,
      type,
      ...data,
    };
    appendFileSync(this.path, JSON.stringify(record, (_key, value) => {
      if (typeof value === "bigint") return value.toString();
      return value;
    }) + "\n", "utf8");
  }
}

function printStatus(io: CliIO, status: Awaited<ReturnType<PythonBridge["workspaceStatus"]>>): void {
  io.stdout.write(`\n工作区: ${escapeUnsafeText(status.workspace)}\n`);
  io.stdout.write(`数据集: ${escapeUnsafeText(status.dataset_id)}\n`);
  io.stdout.write(`HEAD: ${escapeUnsafeText(status.head)}\n`);
  io.stdout.write(`版本: ${status.versions.length}  事件: ${status.event_count}\n`);
  for (const version of status.versions) {
    io.stdout.write(
      `  - ${escapeUnsafeText(version.version)} kind=${escapeUnsafeText(String(version.kind))} ` +
      `parent=${escapeUnsafeText(String(version.parent))}\n`,
    );
  }
}

function renderProposal(io: CliIO, proposal: ProposalView): void {
  io.stdout.write(`\n=== 提案 ${escapeUnsafeText(proposal.proposalId)} ===\n`);
  io.stdout.write(`风险: ${escapeUnsafeText(proposal.risk)}\n`);
  io.stdout.write(`需要人工审批: ${proposal.needsApproval ? "是" : "否"}\n`);
  io.stdout.write(`preview_hash: ${escapeUnsafeText(proposal.previewHash)}\n`);
  io.stdout.write("以下摘要由 dq_core 生成，不是模型自述：\n");
  io.stdout.write(displayJson(proposal.summary) + "\n");
}

class ReviewedBackend implements DqToolBackend {
  #inner: DqToolBackend;
  #bridge: PythonBridge;
  #io: CliIO;
  #audit: AuditLog;
  #reviews = new Map<string, ReviewRecord>();

  constructor(inner: DqToolBackend, bridge: PythonBridge, io: CliIO, audit: AuditLog) {
    this.#inner = inner;
    this.#bridge = bridge;
    this.#io = io;
    this.#audit = audit;
  }

  async callTool(tool: ToolName, args: Record<string, unknown>, options: { signal?: AbortSignal } = {}): Promise<unknown> {
    if (tool === "propose_plan") {
      const result = await this.#inner.callTool(tool, args, options);
      const proposal = proposalView(result);
      if (!proposal) return result;
      if (!proposal.needsApproval) return result;
      const decision = await this.#review(proposal);
      this.#reviews.set(proposal.proposalId, { proposal, decision });
      return {
        ...objectValue(result),
        host_review: {
          decision,
          note: decision === "approved"
            ? "人已批准该预览；提交仍必须由宿主执行，模型拿不到审批凭据。"
            : "人已拒绝该预览；不要调用 commit_plan。",
        },
      };
    }

    if (tool === "commit_plan") {
      const proposalId = String(args.proposal_id ?? "");
      const review = this.#reviews.get(proposalId);
      if (review?.decision === "rejected") {
        this.#audit.write("approval.commit_blocked", { proposalId, reason: "rejected" });
        throw new BridgeError("user_rejected", "the human rejected this proposal", { proposal_id: proposalId });
      }
      if (review?.decision === "approved") {
        this.#reviews.delete(proposalId);
        const committed = await this.#bridge.approveAndCommit(proposalId, {
          expectedPreviewHash: review.proposal.previewHash,
        });
        this.#audit.write("approval.commit", { proposalId, result: clipAudit(committed) });
        return committed;
      }
      return await this.#inner.callTool(tool, args, options);
    }

    return await this.#inner.callTool(tool, args, options);
  }

  async askUser(question: string, options: string[] | undefined, signal?: AbortSignal): Promise<string> {
    this.#audit.write("user.question", { question, options: options ?? null });
    let prompt = `\n[agent 提问] ${escapeUnsafeText(question)}\n`;
    if (options?.length) {
      prompt += options.map((option, index) => `  ${index + 1}. ${escapeUnsafeText(option)}`).join("\n") + "\n";
    }
    prompt += "回答 > ";
    let answer: string;
    try {
      answer = await this.#io.readLine(prompt);
    } catch (error) {
      if (error instanceof CliEofError) throw new BridgeError("ask_user_cancelled", "terminal input ended");
      throw error;
    }
    this.#audit.write("user.answer", { answer });
    return answer;
  }

  async #review(proposal: ProposalView): Promise<ReviewDecision> {
    renderProposal(this.#io, proposal);
    let decision: ReviewDecision = "rejected";
    let reason = "non_tty";
    if (this.#io.isTTY) {
      const prefix = proposal.previewHash.slice(0, 6);
      let answer = "";
      try {
        answer = await this.#io.readLine(
          `\n审批：输入 preview_hash 前 6 位 ${prefix} 表示批准，输入 n 表示拒绝: `,
        );
      } catch (error) {
        if (!(error instanceof CliEofError)) throw error;
        reason = "eof";
      }
      if (answer.trim().toLowerCase() === prefix.toLowerCase()) {
        decision = "approved";
        reason = "hash_prefix_match";
      } else {
        reason = answer.trim().toLowerCase() === "n" ? "explicit_reject" : "confirmation_mismatch";
      }
    }
    this.#audit.write("approval.decision", {
      proposalId: proposal.proposalId,
      previewHash: proposal.previewHash,
      risk: proposal.risk,
      decision,
      reason,
    });
    this.#io.stdout.write(decision === "approved"
      ? "已记录批准；模型仍需调用 commit_plan，真正的提交由宿主执行。\n"
      : "已拒绝；数据不会改变。\n");
    return decision;
  }
}

function attachEventRenderer(session: Awaited<ReturnType<typeof createDqSession>>, io: CliIO, audit: AuditLog): () => void {
  return session.subscribe((event: any) => {
    if (event.type === "message_update" && event.assistantMessageEvent?.type === "text_delta") {
      const delta = event.assistantMessageEvent.delta;
      if (typeof delta === "string") io.stdout.write(escapeUnsafeText(delta));
      return;
    }
    if (event.type === "message_end") {
      const text = messageText(event.message);
      if (text) audit.write("assistant.message", { text });
      return;
    }
    if (event.type === "tool_execution_start") {
      const name = String(event.toolName ?? "unknown");
      io.stdout.write(`\n[tool] ${escapeUnsafeText(name)}\n`);
      audit.write("tool.start", { tool: name, args: clipAudit(event.args) });
      return;
    }
    if (event.type === "tool_execution_end") {
      const name = String(event.toolName ?? "unknown");
      io.stdout.write(`[tool ${escapeUnsafeText(name)}: ${event.isError ? "error" : "ok"}]\n`);
      audit.write("tool.end", {
        tool: name,
        isError: Boolean(event.isError),
        result: clipAudit(event.result),
      });
      return;
    }
    if (event.type === "agent_settled") {
      audit.write("agent.settled", { aborted: Boolean(event.aborted) });
      if (event.aborted) io.stdout.write("\n[本轮被中止]\n");
      else io.stdout.write("\n");
      return;
    }
    if (event.type === "auto_retry_start" || event.type === "auto_retry_end" || event.type === "compaction_start" || event.type === "compaction_end") {
      audit.write(`pi.${event.type}`, {});
    }
  });
}

async function runPrompt(
  session: Awaited<ReturnType<typeof createDqSession>>,
  io: CliIO,
  audit: AuditLog,
  text: string,
): Promise<boolean> {
  audit.write("user.message", { text });
  io.stdout.write(`\n你> ${escapeUnsafeText(text)}\n`);
  let turnError: string | undefined;
  const unsubscribe = session.subscribe((event: any) => {
    if (event.type !== "message_end" || event.message?.role !== "assistant") return;
    const stopReason = event.message.stopReason;
    if (stopReason !== "error" && stopReason !== "aborted") return;
    turnError = typeof event.message.errorMessage === "string" && event.message.errorMessage
      ? event.message.errorMessage
      : `本轮以 ${stopReason} 结束`;
  });
  try {
    await session.prompt(text);
    await session.waitForIdle();
  } catch (error) {
    turnError = error instanceof Error ? error.message : String(error);
  } finally {
    unsubscribe();
  }
  if (turnError) {
    audit.write("agent.error", { message: turnError });
    io.stderr.write(`\n模型本轮失败: ${escapeUnsafeText(turnError)}\n`);
    return false;
  }
  return true;
}

export async function runCli(argv: string[] = process.argv.slice(2), dependencies: CliDependencies = {}): Promise<number> {
  const io = dependencies.io ?? createTerminalIO();
  const env = dependencies.env ?? process.env;
  let session: Awaited<ReturnType<typeof createDqSession>> | null = null;
  let audit: AuditLog | null = null;
  let exitCode = 0;

  try {
    const options = parseCliArgs(argv, env);
    if (options.help) {
      io.stdout.write(HELP);
      return 0;
    }
    if (!io.isTTY) {
      io.stderr.write("ERROR tty_required: 交互式 CLI 必须在终端中运行；不会从管道读取批准。\n");
      return 2;
    }
    if (!options.task && !options.once) {
      // An interactive shell may start without a first task.
    } else if (options.once && !options.task) {
      throw new CliUsageError("--once 需要任务文本");
    }
    if (!options.model) throw new CliUsageError("缺少 --model provider/model");

    const bridge = new PythonBridge({
      pythonPath: options.pythonPath,
      workspace: options.workspace,
      mode: options.mode,
    });
    audit = new AuditLog(options.workspace, bridge.runId);
    audit.write("session.start", {
      workspace: options.workspace,
      mode: options.mode,
      model: options.model,
      agentDir: options.agentDir,
    });

    const status = await bridge.workspaceStatus();
    const { modelRuntime, model } = await resolveModel(options.agentDir, options.model);
    const backend = new ReviewedBackend(bridgeBackend(bridge, undefined), bridge, io, audit);
    session = await createDqSession({
      cwd: options.workspace,
      agentDir: options.agentDir,
      model,
      modelRuntime,
      backend,
    });
    const detach = attachEventRenderer(session, io, audit);

    io.stdout.write("dq 数据质量智能体\n");
    io.stdout.write(`工作区: ${escapeUnsafeText(status.workspace)}\n`);
    io.stdout.write(`档位: ${options.mode === "review" ? "逐提案审批档（review）" : "风险分级档（guarded）"}\n`);
    io.stdout.write(`模型: ${escapeUnsafeText(options.model)}\n`);
    io.stdout.write(`HEAD: ${escapeUnsafeText(status.head)}\n`);
    io.stdout.write("输入 /help 查看人类命令；审批必须输入预览哈希前缀。\n");

    if (options.task) {
      const turnOk = await runPrompt(session, io, audit, options.task);
      if (options.once) {
        exitCode = turnOk ? 0 : 1;
        return exitCode;
      }
    }

    while (true) {
      let line: string;
      try {
        line = await io.readLine("\ndq> ");
      } catch (error) {
        if (error instanceof CliEofError) break;
        throw error;
      }
      const command = line.trim();
      if (!command) continue;
      if (command === "/quit" || command === "/exit") break;
      if (command === "/help") {
        io.stdout.write(HELP);
        continue;
      }
      if (command === "/status") {
        printStatus(io, await bridge.workspaceStatus());
        continue;
      }
      if (command.startsWith("/revert")) {
        const target = command.slice("/revert".length).trim();
        if (!target) {
          io.stderr.write("用法: /revert <version>\n");
          continue;
        }
        const current = (await bridge.workspaceStatus()).head;
        let confirmed = "";
        try {
          confirmed = await io.readLine(`回滚会把 HEAD 从 ${escapeUnsafeText(current)} 移到 ${escapeUnsafeText(target)}。再次输入目标版本确认: `);
        } catch (error) {
          if (error instanceof CliEofError) continue;
          throw error;
        }
        if (confirmed.trim() !== target) {
          io.stdout.write("确认不一致，回滚取消。\n");
          audit.write("host.revert_cancelled", { target });
          continue;
        }
        const reverted = await bridge.revert(target, { reason: "user command" });
        audit.write("host.revert", { target, result: clipAudit(reverted) });
        io.stdout.write(`已回滚到 ${escapeUnsafeText(target)}。\n`);
        continue;
      }
      if (command.startsWith("/")) {
        io.stderr.write(`未知的人类命令 ${command}；没有发送给模型。输入 /help 查看命令。\n`);
        continue;
      }
      await runPrompt(session, io, audit, command);
    }

    detach();
    return exitCode;
  } catch (error) {
    if (error instanceof CliUsageError) {
      io.stderr.write(`ERROR cli_usage: ${error.message}\n`);
      io.stderr.write("使用 --help 查看用法。\n");
      exitCode = 2;
    } else if (error instanceof BridgeError) {
      io.stderr.write(`ERROR ${error.code}: ${escapeUnsafeText(error.message)}\n`);
      if (Object.keys(error.details).length) io.stderr.write(displayJson(error.details) + "\n");
      exitCode = 1;
    } else {
      const message = error instanceof Error ? error.message : String(error);
      io.stderr.write(`ERROR ${escapeUnsafeText(message)}\n`);
      exitCode = 1;
    }
    return exitCode;
  } finally {
    if (session) session.dispose();
    if (audit) {
      try {
        audit.write("session.end", { exitCode });
      } catch {
        // The shell is already ending; never hide the original failure.
      }
      io.stdout.write(`\n事件日志: ${audit.path}\n`);
    }
    io.close();
  }
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : "";
if (invokedPath && invokedPath === resolve(fileURLToPath(import.meta.url))) {
  runCli().then((code) => {
    process.exitCode = code;
  }).catch((error) => {
    process.stderr.write(String(error) + "\n");
    process.exitCode = 1;
  });
}