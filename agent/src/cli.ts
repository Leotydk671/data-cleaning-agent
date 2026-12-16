/**
 * Thin human-facing shell for the dq agent.
 *
 * The model sees only the six registered dq tools. Approval, status, revert
 * and quit are host commands handled here; they are never sent to the model.
 * The model has no commit tool: after the host allows a proposal, the host
 * calls `approveAndCommit` itself.
 *
 * Approval is deliberately fail-closed: it requires a TTY and the first six
 * characters of the core-generated preview hash. A wrong prefix is retried at
 * most three times; `n`, blank input, EOF, or any non-TTY path mean "not approved".
 */
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { fileURLToPath } from "node:url";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import {
  nextApprovalAction,
  parseApprovalView,
  renderApprovalCard,
  renderFallback,
  renderFullHash,
  renderHelp,
  renderRiskDetails,
  renderStepDetails,
  type ApprovalState,
} from "./approval-render.ts";
import {
  DEFAULT_EVIDENCE_LABELS,
  loadEvidenceLabels,
  type EvidenceLabels,
} from "./approval-labels.ts";
import { createDqSession, SYSTEM_PROMPT_SHA256 } from "./host.ts";
import { checkModelView, modelViewMatchesProposal, type ModelView } from "./model-view.ts";
import type { ToolName } from "./manifest.ts";
import { BridgeError, PythonBridge, type Autonomy } from "./python-bridge.ts";
import {
  bridgeBackend,
  toolContractSha256,
  type DqToolBackend,
  type ToolCallContext,
} from "./tools.ts";
import {
  DEFAULT_LABEL,
  parseInput,
  renderCard,
  renderDecisionsMarkdown,
  renderFreeTextConfirmation,
  renderNote,
  renderRisk,
  renderWhy,
  validateRequest,
  type AskUserOption,
  type AskUserRequest,
  type AskUserResult,
  type AuditRecord,
  type CardContext,
  type QuestionDefault,
  type ToolCallFact,
} from "./question.ts";
import { clipAudit, displayJson, isClippedAudit, sha256Json } from "./audit-format.ts";
import { CliEofError, CliUsageError } from "./cli-errors.ts";
import { createRichTerminalIO } from "./terminal-ui.ts";
import type { CliPresenter } from "./terminal-render.ts";

export { CliEofError, CliUsageError } from "./cli-errors.ts";

function numberValue(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

/** Render an engine-computed estimate; the model never supplies these counts. */
function describeEstimate(estimate: Record<string, unknown>): string {
  const before = numberValue(estimate.rows_before);
  const after = numberValue(estimate.rows_after);
  if (estimate.kind === "drop_duplicates") {
    return (
      "预计删除 " + numberValue(estimate.rows_to_remove) + " 行，" +
      before + " → " + after + " 行（重复组 " + numberValue(estimate.duplicate_groups) +
      "，涉及 " + numberValue(estimate.duplicate_rows) + " 行；引擎按当前版本计算）"
    );
  }
  if (estimate.kind === "rows_matching") {
    return (
      "预计影响 " + numberValue(estimate.matched_rows) + " 行，" +
      before + " → " + after + " 行（引擎按当前版本计算）"
    );
  }
  return "引擎已计算影响行数";
}

const HELP = `dq 数据质量智能体（最薄 CLI）

用法：
  node src/cli.ts --workspace <工作区> --model <provider/model> [任务文本]

选项：
  --workspace <path>   已初始化的 dq 工作区（默认 .dq）
  --mode <mode>        review（逐提案审批档，默认）或 guarded（风险分级档）
  --model <id>         模型引用，例如 anthropic/claude-...；必须配置在 agentDir
  --agent-dir <path>   模型与凭据配置目录（默认 agent/.pi-agent）
  --labels <path>      审批卡证据文案配置（默认读 <agent-dir>/approval-labels.json，可缺省）
  --python <path>      dq_core 使用的 Python（默认项目内 .conda）
  --once               只处理首个任务，然后退出
  --max-questions <n>  每次 run 最多问几个非阻塞问题（默认 8，1..50）
  --task <text>        任务文本；也可以直接写位置参数
  --help               显示本说明

会话内的人类命令（不会发送给模型）：
  /status              显示 HEAD、版本和事件数
  /revert <version>    回滚 HEAD；需要再次输入目标版本确认
  /quit                退出
  /help                显示命令

安全边界：
  - 只有模型可见的 6 个工具能被模型调用；revert 和 commit 都不是模型工具。
  - 审批发生在 propose_plan 预览之后；批准后由宿主直接提交。
  - 批准必须输入 preview_hash 前 6 位；没有 --yes，也不从管道读取批准。
  - 输入 n、空行、错误前缀或遇到 EOF 都视为拒绝，数据不变。
`;

export interface CliIO {
  stdout: NodeJS.WritableStream;
  stderr: NodeJS.WritableStream;
  isTTY: boolean;
  readLine(prompt: string): Promise<string>;
  close(): void;
  presenter?: CliPresenter;
  handleSigint?(): void;
}

export interface CliDependencies {
  io?: CliIO;
  env?: NodeJS.ProcessEnv;
}

interface CliOptions {
  workspace: string;
  mode: Autonomy;
  model?: string;
  agentDir: string;
  labels?: string;
  pythonPath: string;
  once: boolean;
  maxQuestions: number;
  task?: string;
  help: boolean;
}

interface ProposalView {
  proposalId: string;
  previewHash: string;
  risk: string;
  needsApproval: boolean;
  summary: Record<string, unknown>;
  approvalView: Record<string, unknown> | null;
}

interface ReviewOutcome {
  decision: ReviewDecision;
  proposalSummarySha256?: string;
}

type ReviewDecision = "approved" | "rejected";
type HostDecision = ReviewDecision | "not_required";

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
  if (existsSync(bundled)) return bundled;
  return process.platform === "win32" ? "python" : "python3";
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
    maxQuestions: 8,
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
    } else if (argument === "--max-questions") {
      const [value, next] = optionValue(argv, index, argument);
      const parsed = Number(value);
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 50) {
        throw new CliUsageError("--max-questions 必须是 1..50 的整数");
      }
      options.maxQuestions = parsed;
      index = next;
    } else if (argument.startsWith("--max-questions=")) {
      const parsed = Number(argument.slice("--max-questions=".length));
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 50) {
        throw new CliUsageError("--max-questions 必须是 1..50 的整数");
      }
      options.maxQuestions = parsed;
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
    } else if (argument === "--labels") {
      [options.labels, index] = optionValue(argv, index, argument);
    } else if (argument.startsWith("--labels=")) {
      options.labels = argument.slice("--labels=".length);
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
  options.pythonPath = /[\\/]/.test(options.pythonPath) ? resolve(options.pythonPath) : options.pythonPath;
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

function integerValue(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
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
  return {
    proposalId,
    previewHash,
    risk,
    needsApproval,
    summary,
    approvalView: objectValue(body.approval_view),
  };
}

function hostActionResult(
  modelView: ModelView | null,
  proposal: ProposalView,
  hostAction: Record<string, unknown>,
): Record<string, unknown> {
  if (modelView) return { ...modelView, host_action: hostAction };
  return {
    schema_version: 0,
    proposal_id: proposal.proposalId,
    needs_approval: proposal.needsApproval,
    risk: { level: proposal.risk },
    summary: `${proposal.risk} · 提案已生成`,
    card_sha12: null,
    host_action: hostAction,
  };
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

function usageSnapshot(message: unknown): Record<string, unknown> {
  const body = objectValue(message);
  const usage = objectValue(body?.usage);
  if (!usage) {
    return {
      available: false,
      input: null,
      output: null,
      cache_read: null,
      cache_write: null,
      reasoning: null,
      total_tokens: null,
      provider: stringValue(body?.provider),
      model: stringValue(body?.model),
      response_id: stringValue(body?.responseId),
    };
  }
  const input = integerValue(usage.input);
  const output = integerValue(usage.output);
  const cacheRead = integerValue(usage.cacheRead);
  const cacheWrite = integerValue(usage.cacheWrite);
  const reportedTotal = integerValue(usage.totalTokens);
  const total = reportedTotal ?? (
    input !== null || output !== null
      ? (input ?? 0) + (output ?? 0) + (cacheRead ?? 0) + (cacheWrite ?? 0)
      : null
  );
  return {
    available: [input, output, total].some((value) => value !== null && value > 0),
    input: input ?? null,
    output: output ?? null,
    cache_read: cacheRead ?? null,
    cache_write: cacheWrite ?? null,
    reasoning: integerValue(usage.reasoning) ?? null,
    total_tokens: total ?? null,
    provider: stringValue(body?.provider),
    model: stringValue(body?.model),
    response_id: stringValue(body?.responseId),
  };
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

function powershellLiteral(value: string): string {
  return "'" + escapeUnsafeText(value).replace(/'/g, "''") + "'";
}

function posixLiteral(value: string): string {
  return "'" + escapeUnsafeText(value).replace(/'/g, "'\"'\"'") + "'";
}

function openedWithHint(path: string): string {
  if (process.platform === "win32") return `notepad ${powershellLiteral(path)}`;
  if (process.platform === "darwin") return `open -t ${posixLiteral(path)}`;
  return `xdg-open ${posixLiteral(path)}`;
}

class AuditLog {
  readonly path: string;
  readonly runId: string;
  readonly decisionsPath: string;
  readonly #directory: string;
  #sequence = 0;

  constructor(workspace: string, runId: string) {
    const directory = join(workspace, ".state", "agent-cli");
    mkdirSync(directory, { recursive: true });
    this.#directory = directory;
    this.runId = runId;
    this.path = join(directory, runId + ".jsonl");
    this.decisionsPath = join(directory, runId + ".decisions.md");
  }

  explainPath(questionId: string): string {
    return join(this.#directory, this.runId + "." + questionId + ".explain.md");
  }

  write(type: string, data: Record<string, unknown> = {}): number {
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
    return this.#sequence;
  }
}

const QUESTION_BUDGET = 8;

function isEmptyResult(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length === 0;
  return false;
}

/** Column/table names only; never cell values. */
function collectTargets(args: Record<string, unknown>): string[] {
  const targets: string[] = [];
  for (const key of ["column", "name"]) {
    const value = args[key];
    if (typeof value === "string" && value) targets.push(value);
  }
  for (const key of ["columns", "keys"]) {
    const value = args[key];
    if (Array.isArray(value)) {
      for (const item of value) if (typeof item === "string" && item) targets.push(item);
    }
  }
  return [...new Set(targets)].slice(0, 8);
}

function printExportResult(io: CliIO, value: unknown): void {
  const body = objectValue(value);
  if (!body) {
    io.stdout.write(displayJson(value) + "\n");
    return;
  }
  const path = stringValue(body.path);
  const report = stringValue(body.report_path);
  io.stdout.write("\n?????transport????????\n");
  if (path) io.stdout.write(`  CSV: ${escapeUnsafeText(path)}\n`);
  if (report) io.stdout.write(`  ??: ${escapeUnsafeText(report)}\n`);
  if (stringValue(body.version)) io.stdout.write(`  ??: ${escapeUnsafeText(String(body.version))}\n`);
  io.stdout.write(`  ??: ${String(body.row_count ?? "?")}  ??: ${Array.isArray(body.columns) ? body.columns.length : "?"}\n`);
  const checks = Array.isArray(body.checks) ? body.checks : [];
  for (const raw of checks) {
    const check = objectValue(raw);
    if (!check || check.status === "pass") continue;
    const fingerprint = stringValue(check.fingerprint);
    io.stdout.write(`  ?? ${escapeUnsafeText(String(check.code))}: ${escapeUnsafeText(String(check.status))}${fingerprint ? ` fp=${escapeUnsafeText(fingerprint)}` : ""}\n`);
  }
  const waivers = Array.isArray(body.waivers) ? body.waivers : [];
  for (const raw of waivers) {
    const waiver = objectValue(raw);
    if (!waiver) continue;
    io.stdout.write(`  ?? ${escapeUnsafeText(String(waiver.check))}: ${escapeUnsafeText(String(waiver.reason ?? ""))}\n`);
  }
  const limitations = Array.isArray(body.limitations) ? body.limitations.slice(0, 3) : [];
  for (const limitation of limitations) {
    io.stdout.write(`  - ${escapeUnsafeText(String(limitation))}\n`);
  }
}

function unquoteArgument(value: string): string {
  const text = value.trim();
  if (text.length >= 2 && ((text.startsWith('"') && text.endsWith('"')) || (text.startsWith("'") && text.endsWith("'")))) {
    return text.slice(1, -1);
  }
  return text;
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

function terminalColumns(io: CliIO): number {
  const columns = (io.stdout as NodeJS.WriteStream).columns;
  return typeof columns === "number" && columns > 0 ? columns : 100;
}

/**
 * Host-side policy around `propose_plan`.
 *
 * The model may propose, but it cannot commit. Once the plan is previewed and
 * the host policy allows it, this class calls `approveAndCommit` directly. The
 * approval token is minted and consumed inside the Python process; it never
 * enters the model context. `host_action` is an observation of what the host
 * did, not an instruction that the model must trust or act on.
 */
class HostPolicyBackend implements DqToolBackend {
  #inner: DqToolBackend;
  #bridge: PythonBridge;
  #verifyStats: { ok: number; failed: number; columns: Set<string> } = { ok: 0, failed: 0, columns: new Set() };
  #io: CliIO;
  #audit: AuditLog;
  #toolCalls = new Map<string, ToolCallFact>();
  #questionIndex = 0;
  #questionSeq = 0;
  #activeQuestionId: string | null = null;
  #maxQuestions: number;
  #labels: EvidenceLabels;
  #interactiveTail: Promise<void> = Promise.resolve();

  constructor(
    inner: DqToolBackend,
    bridge: PythonBridge,
    io: CliIO,
    audit: AuditLog,
    maxQuestions = QUESTION_BUDGET,
    labels: EvidenceLabels = DEFAULT_EVIDENCE_LABELS,
  ) {
    this.#inner = inner;
    this.#bridge = bridge;
    this.#io = io;
    this.#audit = audit;
    this.#maxQuestions = maxQuestions;
    this.#labels = labels;
  }

  #interactive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.#interactiveTail.then(work, work);
    this.#interactiveTail = next.then(() => undefined, () => undefined);
    return next;
  }

  async callTool(tool: ToolName, args: Record<string, unknown>, options: ToolCallContext = {}): Promise<unknown> {
    const toolCallId = options.toolCallId ?? ("call_" + (this.#toolCalls.size + 1));
    const targets = collectTargets(args);
    this.#toolCalls.set(toolCallId, {
      toolCallId,
      tool,
      sequence: this.#toolCalls.size + 1,
      targets,
    });
    this.#audit.write("tool.call", {
      tool_call_id: toolCallId,
      tool,
      arg_keys: Object.keys(args).sort(),
      args_sha256: sha256Json(args),
      targets,
    });
    try {
      const result = tool === "propose_plan"
        ? await this.#interactive(() => this.#callToolInner(tool, args, options))
        : await this.#callToolInner(tool, args, options);
      if (tool === "verify") this.#recordVerify(result);
      this.#audit.write("tool.result", {
        tool_call_id: toolCallId,
        tool,
        ok: true,
        result_sha256: sha256Json(result),
        result_empty: isEmptyResult(result),
      });
      return result;
    } catch (error) {
      this.#audit.write("tool.result", {
        tool_call_id: toolCallId,
        tool,
        ok: false,
        error_code: error instanceof BridgeError
          ? error.code
          : error instanceof Error ? "non_bridge_error" : "unknown_error",
      });
      throw error;
    }
  }

  #recordVerify(result: unknown): void {
    const body = objectValue(result);
    if (!body) return;
    const results = Array.isArray(body.results) ? body.results : [];
    for (const item of results) {
      const row = objectValue(item);
      if (!row) continue;
      if (row.ok === true) {
        this.#verifyStats.ok += 1;
        if (Array.isArray(row.columns)) {
          for (const column of row.columns) {
            if (typeof column === "string") this.#verifyStats.columns.add(column);
          }
        }
      } else {
        this.#verifyStats.failed += 1;
      }
    }
  }

  /**
   * Host-side claim check. This never rewrites the model's text; it appends a
   * note the human can see, because a claim of "everything was removed" is
   * only as good as the assertion behind it.
   */
  claimWarnings(text: string): string[] {
    const universal = /(所有|全部|均已|已全部|每一列|每一行|完全修复|完全清除|every column|all columns|all cells|fully repaired|problem-free)/i.test(text);
    const modelling = /(适合建模|可直接用于建模|ready for modell?ing|suitable for modell?ing)/i.test(text);
    const warnings: string[] = [];
    if (universal && this.#verifyStats.ok === 0) {
      warnings.push("正文含全称结论，但本次会话没有任何通过的 verify 断言支撑它。");
    }
    if (universal && this.#verifyStats.failed > 0) {
      warnings.push("正文含全称结论，但本次会话存在失败的 verify 断言。");
    }
    if (modelling) {
      warnings.push("正文称数据适合建模，但本次会话没有跑任何下游建模评测。");
    }
    return warnings;
  }

  async #callToolInner(tool: ToolName, args: Record<string, unknown>, options: ToolCallContext = {}): Promise<unknown> {
    if (tool !== "propose_plan") {
      return await this.#inner.callTool(tool, args, options);
    }

    const result = await this.#inner.callTool(tool, args, options);
    const proposal = proposalView(result);
    if (!proposal) {
      this.#audit.write("approval.proposal_invalid", {});
      throw new BridgeError("invalid_proposal_result", "propose_plan returned an unrecognized result");
    }
    const body = objectValue(result);
    const checkedModelView = checkModelView(body?.model_view);
    if (checkedModelView.state === "invalid") {
      this.#audit.write("approval.model_view_invalid", { proposalId: proposal.proposalId });
      throw new BridgeError("invalid_model_view", "propose_plan returned an invalid model_view");
    }
    const modelView = checkedModelView.state === "valid" ? checkedModelView.view : null;
    if (modelView === null) {
      this.#audit.write("approval.model_view_missing", { proposalId: proposal.proposalId });
    } else if (!modelViewMatchesProposal(modelView, {
      proposal_id: proposal.proposalId,
      needs_approval: proposal.needsApproval,
      risk: proposal.risk,
      proposal_summary_sha256: stringValue(body?.proposal_summary_sha256) ?? undefined,
      dataset_id: stringValue(body?.dataset_id) ?? undefined,
      base_version: stringValue(body?.base_version) ?? undefined,
    })) {
      this.#audit.write("approval.model_view_mismatch", { proposalId: proposal.proposalId });
      throw new BridgeError("model_view_mismatch", "model_view disagrees with the proposal");
    }

    let decision: HostDecision;
    let review: ReviewOutcome | null = null;
    if (proposal.needsApproval) {
      review = await this.#review(proposal);
      decision = review.decision;
      if (decision === "rejected") {
        this.#audit.write("approval.commit_skipped", {
          proposalId: proposal.proposalId,
          reason: "rejected",
        });
        return hostActionResult(modelView, proposal, { decision, committed: false });
      }
    } else {
      if (this.#bridge.mode === "review") {
        this.#audit.write("approval.policy_mismatch", { proposalId: proposal.proposalId });
        throw new BridgeError(
          "policy_mismatch",
          "review mode returned a proposal that does not require approval",
          { proposal_id: proposal.proposalId },
        );
      }
      decision = "not_required";
      this.#audit.write("approval.not_required", { proposalId: proposal.proposalId });
      this.#io.stdout.write("该计划无需人工审批；宿主直接提交。\n");
    }

    const committed = await this.#bridge.approveAndCommit(proposal.proposalId, {
      expectedPreviewHash: proposal.previewHash,
      expectedProposalSummarySha256: review?.proposalSummarySha256,
    });
    this.#audit.write("approval.commit", {
      proposalId: proposal.proposalId,
      decision,
      result: clipAudit(committed),
    });
    const commitBody = objectValue(committed);
    const version = commitBody ? stringValue(commitBody.version) : null;
    const risk = commitBody ? stringValue(commitBody.risk) : null;
    this.#io.stdout.write(version
      ? `已提交：${escapeUnsafeText(version)}${risk ? `（风险 ${escapeUnsafeText(risk)}）` : ""}\n`
      : "已提交。\n");
    const commitBodyFinal = objectValue(committed);
    const committedVersion = commitBodyFinal ? stringValue(commitBodyFinal.version) : null;
    const committedRisk = commitBodyFinal ? stringValue(commitBodyFinal.risk) : null;
    return hostActionResult(modelView, proposal, {
      decision,
      committed: true,
      commit: {
        version: committedVersion && /^v_[0-9a-f]{24}$/.test(committedVersion) ? committedVersion : null,
        risk: committedRisk && /^R[0-5]$/.test(committedRisk) ? committedRisk : null,
        already_committed: commitBodyFinal ? boolValue(commitBodyFinal.already_committed) : null,
      },
    });
  }

  async askUser(raw: AskUserRequest, options: ToolCallContext = {}): Promise<AskUserResult> {
    return await this.#interactive(() => this.#askUserInner(raw, options));
  }

  async #askUserInner(raw: AskUserRequest, options: ToolCallContext = {}): Promise<AskUserResult> {
    const validated = validateRequest(raw, {
      toolCalls: this.#toolCalls,
      questionIndex: this.#questionIndex + 1,
    });
    const request = await this.#resolveEffects(validated);
    if (!request.blocking && this.#questionIndex >= this.#maxQuestions) {
      this.#audit.write("question.budget_exhausted", { question_index: this.#questionIndex + 1 });
      throw new BridgeError(
        "question_budget_exhausted",
        "this run already asked " + this.#questionIndex + " questions; merge what is left into one question, or continue with read-only tools",
      );
    }
    this.#questionIndex += 1;
    this.#questionSeq += 1;
    const questionId = "q_" + String(this.#questionSeq).padStart(3, "0") + "_" + randomUUID().replace(/-/g, "").slice(0, 6);
    this.#activeQuestionId = questionId;
    const ctx: CardContext = { questionId, index: this.#questionIndex, toolCalls: this.#toolCalls };
    this.#audit.write("question.asked", {
      question_id: questionId,
      question_index: this.#questionIndex,
      question: request.question,
      kind: request.kind,
      blocking: request.blocking,
      default: request.default,
      reason: request.reason,
      checked: request.checked,
      options: request.options,
      origin: "agent_initiated",
      tool_call_id: options.toolCallId ?? null,
    });
    this.#io.stdout.write(renderCard(request, ctx));
    try {
      for (;;) {
        let line: string;
        try {
          line = await this.#io.readLine("回答 > ");
        } catch (error) {
          if (error instanceof CliEofError) {
            this.#audit.write("question.cancelled", { question_id: questionId, reason: "eof" });
            this.#writeDecisions();
            throw new BridgeError("ask_user_cancelled", "terminal input ended");
          }
          throw error;
        }
        const input = parseInput(line, request.options.length);
        if (input.kind === "empty") {
          if (request.blocking) {
            this.#io.stdout.write("这是阻塞问题，必须选择，或先看 why / risk。\n");
            continue;
          }
          return this.#applyDefault(questionId, request);
        }
        if (input.kind === "choose") {
          const option = request.options[input.index - 1];
          const text = input.index + ". " + option.label;
          let decisionId: string | null = null;
          this.#audit.write("question.answered", {
            question_id: questionId,
            choice_index: input.index,
            choice_label: option.label,
            source: "user",
            answer: text,
          });
          if (option.decision) {
            const recorded = await this.#bridge.recordUserDecision({
              question_id: questionId,
              question: request.question,
              answer_text: text,
              option_index: input.index,
              option_label: option.label,
              option_effect: option.effect,
              column: option.decision.column,
              kind: option.decision.kind,
              ...(option.decision.kind === "domain_bound" && option.decision.lower !== undefined
                ? { lower: option.decision.lower }
                : {}),
              ...(option.decision.kind === "domain_bound" && option.decision.upper !== undefined
                ? { upper: option.decision.upper }
                : {}),
              ...(option.decision.kind === "approve_modify"
                ? { replacement: option.decision.replacement as string | number | boolean | null }
                : {}),
              source: "user",
            });
            decisionId = recorded.decision_id;
            this.#audit.write("question.decision_recorded", {
              question_id: questionId,
              evidence_id: recorded.evidence_id,
              decision_id: recorded.decision_id,
              base_version: recorded.base_version,
            });
          }
          this.#writeDecisions();
          return {
            question_id: questionId,
            answer: text,
            choice: { index: input.index, label: option.label },
            source: "user",
            approval: false,
            ...(decisionId ? { decision_id: decisionId } : {}),
          };
        }
        if (input.kind === "why") {
          if (input.index !== null && (input.index < 1 || input.index > request.options.length)) {
            this.#io.stdout.write("没有第 " + input.index + " 个选项。\n");
            continue;
          }
          this.#audit.write("question.viewed_reason", { question_id: questionId, option_index: input.index });
          this.#io.stdout.write(renderWhy(request, ctx, input.index));
          continue;
        }
        if (input.kind === "risk") {
          this.#audit.write("question.viewed_risk", { question_id: questionId });
          this.#io.stdout.write(renderRisk(request));
          continue;
        }
        if (input.kind === "note") {
          const notePath = this.#audit.explainPath(questionId);
          writeFileSync(notePath, renderNote(request, ctx, questionId), "utf8");
          this.#audit.write("question.note_exported", { question_id: questionId, path: notePath });
          this.#io.stdout.write("已导出：" + notePath + "\n");
          continue;
        }
        if (input.kind === "skip") {
          if (request.blocking) {
            this.#io.stdout.write("阻塞问题不能跳过；必须回答。\n");
            continue;
          }
          return this.#applyDefault(questionId, request);
        }
        if (input.kind === "help") {
          this.#io.stdout.write("数字=选择；why=理由；why N=第 N 项后果；risk=影响；note=导出说明"
            + (request.blocking ? "" : "；skip=保守回退") + "\n");
          continue;
        }
        const loweredFree = input.text.toLowerCase();
        if (loweredFree === "confirm" || loweredFree === "edit") {
          this.#io.stdout.write("这里没有待确认或待修改的内容；请直接输入答案，或输入数字选择选项。\n");
          continue;
        }
        this.#io.stdout.write(renderFreeTextConfirmation(input.text));
        let confirmed: string;
        try {
          confirmed = await this.#io.readLine("确认 > ");
        } catch (error) {
          if (error instanceof CliEofError) {
            this.#audit.write("question.cancelled", { question_id: questionId, reason: "eof" });
            this.#writeDecisions();
            throw new BridgeError("ask_user_cancelled", "terminal input ended");
          }
          throw error;
        }
        if (confirmed.trim().toLowerCase() !== "confirm") {
          this.#audit.write("question.free_text_discarded", { question_id: questionId });
          this.#io.stdout.write("未记录。请重新选择，或输入你要的答案。\n");
          continue;
        }
        this.#audit.write("question.free_text", { question_id: questionId, text: input.text, confirmed: true });
        this.#writeDecisions();
        return { question_id: questionId, answer: input.text, choice: null, source: "free_text", approval: false };
      }
    } finally {
      this.#activeQuestionId = null;
    }
  }

  async #resolveEffects(request: AskUserRequest): Promise<AskUserRequest> {
    if (!request.options.some((option) => option.estimate)) return request;
    const options: AskUserOption[] = [];
    for (const option of request.options) {
      if (!option.estimate) {
        options.push(option);
        continue;
      }
      const estimate = await this.#bridge.estimateEffect(option.estimate as unknown as Record<string, unknown>);
      options.push({ ...option, effect: describeEstimate(estimate) });
    }
    return { ...request, options };
  }

  #applyDefault(questionId: string, request: AskUserRequest): AskUserResult {
    const value = request.default as QuestionDefault;
    const label = DEFAULT_LABEL[value];
    this.#audit.write("question.defaulted", { question_id: questionId, default: value });
    this.#writeDecisions();
    this.#io.stdout.write("已采用保守回退：" + label + "（这是默认值，不是你的确认；没有写入任何数据）。\n");
    return { question_id: questionId, answer: label, choice: null, source: "default", approval: false };
  }

  interrupt(reason: string): void {
    if (!this.#activeQuestionId) return;
    this.#audit.write("question.cancelled", { question_id: this.#activeQuestionId, reason });
    this.#activeQuestionId = null;
    this.#writeDecisions();
  }

  finalizeDecisions(): void {
    this.#writeDecisions();
  }

  #writeDecisions(): void {
    try {
      const text = readFileSync(this.#audit.path, "utf8");
      const records: AuditRecord[] = [];
      for (const line of text.split("\n")) {
        if (!line.trim()) continue;
        try {
          records.push(JSON.parse(line) as AuditRecord);
        } catch {
          // A crash may leave a half-written last line; keep everything before it.
        }
      }
      writeFileSync(this.#audit.decisionsPath, renderDecisionsMarkdown(records, this.#audit.runId), "utf8");
    } catch {
      // Derived view only; never fail a run because it could not be written.
    }
  }

  #finishReview(proposal: ProposalView, decision: ReviewDecision, reason: string, summaryHash?: string): ReviewOutcome {
    this.#audit.write("approval.decision", {
      proposalId: proposal.proposalId,
      previewHash: proposal.previewHash,
      risk: proposal.risk,
      decision,
      reason,
    });
    this.#io.stdout.write(decision === "approved"
      ? "已批准；宿主将用完整 preview_hash 提交。\n"
      : "已拒绝；数据不会改变。\n");
    return decision === "approved"
      ? { decision, proposalSummarySha256: summaryHash }
      : { decision };
  }

  async #review(proposal: ProposalView): Promise<ReviewOutcome> {
    const columns = terminalColumns(this.#io);
    const view = parseApprovalView(proposal.approvalView);
    if (!view || view.proposal_id !== proposal.proposalId || view.preview_hash !== proposal.previewHash) {
      const reason = !view ? "view_missing_or_invalid" : "view_result_mismatch";
      return await this.#reviewFallback(proposal, reason);
    }
    this.#audit.write("approval_view_shown", {
      proposalId: proposal.proposalId,
      previewHash: proposal.previewHash,
      proposalSummarySha256: view.proposal_summary_sha256,
      schemaVersion: view.schema_version,
    });
    this.#io.stdout.write("\n" + renderApprovalCard(view, columns, this.#labels));
    if (!this.#io.isTTY) {
      this.#audit.write("approval_unavailable_non_tty", { proposalId: proposal.proposalId });
      return this.#finishReview(proposal, "rejected", "non_tty");
    }

    let state: ApprovalState = { attempts: 0 };
    while (true) {
      let answer: string;
      try {
        answer = await this.#io.readLine("审批 > ");
      } catch (error) {
        if (!(error instanceof CliEofError)) throw error;
        this.#audit.write("approval_aborted", { proposalId: proposal.proposalId, reason: "eof" });
        return this.#finishReview(proposal, "rejected", "eof");
      }
      const transition = nextApprovalAction(answer, state, view.preview_hash, view.steps.length);
      if (transition.state.attempts > state.attempts) {
        this.#audit.write("approval_prefix_mismatch", {
          proposalId: proposal.proposalId,
          attempt: transition.state.attempts,
        });
      }
      state = transition.state;
      const action = transition.action;
      if (action.kind === "approve") {
        this.#audit.write("approval_prefix_ok", { proposalId: proposal.proposalId, attempt: state.attempts + 1 });
        return this.#finishReview(proposal, "approved", "hash_prefix_match", view.proposal_summary_sha256);
      }
      if (action.kind === "reject") {
        this.#audit.write("approval_rejected", {
          proposalId: proposal.proposalId,
          reason: action.reason,
        });
        return this.#finishReview(proposal, "rejected", action.reason === "max_attempts" ? "max_attempts" : "explicit_reject");
      }
      if (action.kind === "invalid") {
        this.#io.stdout.write(`\n${escapeUnsafeText(action.message)}\n`);
        continue;
      }
      if (action.kind === "export_diff") {
        try {
          const exported = await this.#bridge.exportPreviewDiff(proposal.proposalId, proposal.previewHash);
          const body = objectValue(exported);
          const path = body ? stringValue(body.path) : null;
          if (!path) {
            throw new BridgeError("diff_export_failed", "导出结果中没有文件路径");
          }
          const lines = body ? integerValue(body.lines) : null;
          this.#audit.write("diff_exported", { proposalId: proposal.proposalId, path, lines });
          this.#io.stdout.write(`\n已导出已校验 diff：${escapeUnsafeText(path)}\n`);
          if (lines !== null) this.#io.stdout.write(`共 ${lines} 行。\n`);
          this.#io.stdout.write(`查看（不自动打开）：${openedWithHint(path)}\n`);
        } catch (error) {
          const message = error instanceof BridgeError
            ? `${error.code}: ${error.message}`
            : error instanceof Error ? error.message : String(error);
          this.#audit.write("diff_export_failed", { proposalId: proposal.proposalId, error: message });
          this.#io.stdout.write(`\n导出失败：${escapeUnsafeText(message)}\n`);
        }
        continue;
      }
      if (action.section === "help") {
        this.#audit.write("view_section_shown", { proposalId: proposal.proposalId, section: "help" });
        this.#io.stdout.write("\n" + renderHelp());
      } else if (action.section === "risk") {
        this.#audit.write("view_section_shown", { proposalId: proposal.proposalId, section: "risk" });
        this.#io.stdout.write("\n" + renderRiskDetails(view));
      } else if (action.section === "hash") {
        this.#audit.write("view_section_shown", { proposalId: proposal.proposalId, section: "hash" });
        this.#io.stdout.write("\n" + renderFullHash(view));
      } else {
        this.#audit.write("view_section_shown", {
          proposalId: proposal.proposalId,
          section: "step",
          step: action.index + 1,
        });
        this.#io.stdout.write("\n" + renderStepDetails(view, action.index, this.#labels));
      }
    }
  }

  async #reviewFallback(proposal: ProposalView, reason: string): Promise<ReviewOutcome> {
    const columns = terminalColumns(this.#io);
    this.#audit.write("approval_view_fallback", { proposalId: proposal.proposalId, reason });
    this.#io.stdout.write("\n" + renderFallback(proposal.summary, columns));
    if (!this.#io.isTTY) {
      this.#audit.write("approval_unavailable_non_tty", { proposalId: proposal.proposalId });
      return this.#finishReview(proposal, "rejected", "non_tty");
    }
    const prefix = proposal.previewHash.slice(0, 6);
    let attempts = 0;
    while (true) {
      let answer: string;
      try {
        answer = await this.#io.readLine(
          `\n审批（回退视图）：输入 preview_hash 前 6 位 ${prefix} 表示批准，输入 n 表示拒绝: `,
        );
      } catch (error) {
        if (!(error instanceof CliEofError)) throw error;
        this.#audit.write("approval_aborted", { proposalId: proposal.proposalId, reason: "eof" });
        return this.#finishReview(proposal, "rejected", "eof");
      }
      const normalized = answer.trim().toLowerCase();
      if (normalized === prefix.toLowerCase()) {
        this.#audit.write("approval_prefix_ok", { proposalId: proposal.proposalId, attempt: attempts + 1 });
        return this.#finishReview(proposal, "approved", "hash_prefix_match");
      }
      if (normalized === "n" || normalized === "reject" || normalized === "q") {
        this.#audit.write("approval_rejected", { proposalId: proposal.proposalId, reason: "user" });
        return this.#finishReview(proposal, "rejected", "explicit_reject");
      }
      if (/^[0-9a-f]+$/i.test(answer.trim())) {
        attempts += 1;
        this.#audit.write("approval_prefix_mismatch", {
          proposalId: proposal.proposalId,
          attempt: attempts,
        });
        if (attempts >= 3) {
          this.#audit.write("approval_rejected", { proposalId: proposal.proposalId, reason: "max_attempts" });
          return this.#finishReview(proposal, "rejected", "max_attempts");
        }
        this.#io.stdout.write(`哈希前缀不匹配；还可尝试 ${3 - attempts} 次。\n`);
        continue;
      }
      this.#io.stdout.write("未批准。请输入 6 位哈希前缀，或输入 n 拒绝。\n");
    }
  }
}

function attachEventRenderer(
  session: Awaited<ReturnType<typeof createDqSession>>,
  io: CliIO,
  audit: AuditLog,
  claims?: { claimWarnings: (text: string) => string[] },
): () => void {
  return session.subscribe((event: any) => {
    if (event.type === "message_update" && event.assistantMessageEvent?.type === "text_delta") {
      const delta = event.assistantMessageEvent.delta;
      if (typeof delta === "string") {
        if (io.presenter) io.presenter.assistantDelta(delta);
        else io.stdout.write(escapeUnsafeText(delta));
      }
      return;
    }
    if (event.type === "message_end") {
      const role = typeof event.message?.role === "string" ? event.message.role : "unknown";
      if (role === "assistant") {
        io.presenter?.assistantEnd();
        const text = messageText(event.message);
        if (text) audit.write("assistant.message", { text });
        if (text && claims) {
          const warnings = claims.claimWarnings(text);
          if (warnings.length) {
            audit.write("claim.audit", { warnings });
            const warningText = "[host] 声明核验：\n" + warnings.map((line) => "  - " + line).join("\n");
            if (io.presenter) io.presenter.notice(warningText, "warning");
            else io.stdout.write("\n" + warningText + "\n");
          }
        }
        audit.write("model.usage", usageSnapshot(event.message));
        const stopReason = typeof event.message?.stopReason === "string" ? event.message.stopReason : "unknown";
        const errorMessage = typeof event.message?.errorMessage === "string"
          ? event.message.errorMessage.slice(0, 500)
          : null;
        audit.write("pi.assistant_end", { stopReason, errorMessage });
      } else if (role !== "user") {
        audit.write("pi.message_end", { role });
      }
      return;
    }
    if (event.type === "turn_start") {
      audit.write("pi.turn_start", {
        turnIndex: typeof event.turnIndex === "number" ? event.turnIndex : null,
      });
      return;
    }
    if (event.type === "turn_end") {
      audit.write("pi.turn_end", {
        stopReason: typeof event.message?.stopReason === "string" ? event.message.stopReason : null,
      });
      return;
    }
    if (event.type === "tool_execution_start") {
      const name = String(event.toolName ?? "unknown");
      const toolCallId = typeof event.toolCallId === "string" ? event.toolCallId : null;
      const args = clipAudit(event.args);
      if (io.presenter) io.presenter.toolStart({ id: toolCallId, name, args: event.args });
      else io.stdout.write(`\n[tool] ${escapeUnsafeText(name)}\n`);
      audit.write("tool.start", {
        tool: name,
        tool_call_id: toolCallId,
        args,
        args_sha256: sha256Json(event.args),
        args_truncated: isClippedAudit(args),
      });
      return;
    }
    if (event.type === "tool_execution_end") {
      const name = String(event.toolName ?? "unknown");
      const toolCallId = typeof event.toolCallId === "string" ? event.toolCallId : null;
      if (io.presenter) {
        io.presenter.toolEnd({
          id: toolCallId,
          name,
          result: event.result,
          isError: Boolean(event.isError),
        });
      } else {
        io.stdout.write(`[tool ${escapeUnsafeText(name)}: ${event.isError ? "error" : "ok"}]\n`);
      }
      audit.write("tool.end", {
        tool: name,
        tool_call_id: toolCallId,
        isError: Boolean(event.isError),
        result: clipAudit(event.result),
      });
      return;
    }
    if (event.type === "agent_settled") {
      audit.write("agent.settled", { aborted: Boolean(event.aborted) });
      if (io.presenter) io.presenter.turnSettled(Boolean(event.aborted));
      else if (event.aborted) io.stdout.write("\n[本轮被中止]\n");
      else io.stdout.write("\n");
      return;
    }
    if (event.type === "auto_retry_start") {
      const errorMessage = typeof event.errorMessage === "string" ? event.errorMessage.slice(0, 500) : "";
      const attempt = typeof event.attempt === "number" ? event.attempt : null;
      const maxAttempts = typeof event.maxAttempts === "number" ? event.maxAttempts : null;
      const delayMs = typeof event.delayMs === "number" ? event.delayMs : null;
      audit.write("pi.auto_retry_start", { attempt, maxAttempts, delayMs, errorMessage });
      const delayText = delayMs === null ? "" : `，${Math.ceil(delayMs / 1000)} 秒后`;
      const retryText = `[模型请求失败，重试 ${attempt ?? "?"}/${maxAttempts ?? "?"}${delayText}：${escapeUnsafeText(errorMessage)}]`;
      if (io.presenter) io.presenter.notice(retryText, "warning");
      else io.stderr.write(`\n${retryText}\n`);
      return;
    }
    if (event.type === "auto_retry_end") {
      audit.write("pi.auto_retry_end", {
        success: Boolean(event.success),
        attempt: typeof event.attempt === "number" ? event.attempt : null,
        finalError: typeof event.finalError === "string" ? event.finalError.slice(0, 500) : null,
      });
      return;
    }
    if (event.type === "compaction_start" || event.type === "compaction_end") {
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
  if (!io.presenter) io.stdout.write("\n");
  let turnError: string | undefined;
  let retryAttempts = 0;
  const retryErrors: string[] = [];
  const unsubscribe = session.subscribe((event: any) => {
    if (event.type === "auto_retry_start") {
      retryAttempts += 1;
      retryErrors.push(typeof event.errorMessage === "string" ? event.errorMessage.slice(0, 500) : "");
      return;
    }
    if (event.type !== "message_end" || event.message?.role !== "assistant") return;
    const stopReason = event.message.stopReason;
    if (stopReason !== "error" && stopReason !== "aborted") {
      // Pi 在重试成功后仍会把“失败那一轮”的错误消息留在本轮历史里；
      // 只要之后有一次 assistant 成功结束，本轮就已经恢复，不能继续记成失败。
      turnError = undefined;
      return;
    }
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
    audit.write("agent.error", {
      message: turnError,
      retry_attempts: retryAttempts,
      retry_errors: retryErrors,
    });
    io.stderr.write(`\n模型本轮失败: ${escapeUnsafeText(turnError)}\n`);
    return false;
  }
  if (retryAttempts > 0) {
    audit.write("pi.retry_recovered", {
      attempts: retryAttempts,
      errors: retryErrors,
      model_projection: "pi_omitted_failed_attempt",
      note: "Pi 已把失败回合从模型投影删除；原始历史仍保留。",
    });
  }
  return true;
}

export async function runCli(argv: string[] = process.argv.slice(2), dependencies: CliDependencies = {}): Promise<number> {
  let io = dependencies.io ?? createTerminalIO();
  const env = dependencies.env ?? process.env;
  let session: Awaited<ReturnType<typeof createDqSession>> | null = null;
  let audit: AuditLog | null = null;
  let policyBackend: HostPolicyBackend | null = null;
  let exitCode = 0;
  const onSigint = () => {
    try {
      audit?.write("session.interrupted", { reason: "sigint" });
    } catch {
      // Never let cleanup hide the interrupt.
    }
    try {
      io.handleSigint?.();
    } catch {
      // Terminal restore is best-effort on an interrupt path.
    }
    policyBackend?.interrupt("sigint");
    process.exit(130);
  };
  process.once("SIGINT", onSigint);

  try {
    const options = parseCliArgs(argv, env);
    if (options.help) {
      io.stdout.write(HELP);
      return 0;
    }
    if (!dependencies.io && process.stdin.isTTY && process.stdout.isTTY) {
      io.close();
      const rich = createRichTerminalIO();
      rich.onInterrupt = onSigint;
      io = rich;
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

    const defaultLabelsPath = join(options.agentDir, "approval-labels.json");
    const labelsPath = options.labels
      ? resolve(options.labels)
      : (existsSync(defaultLabelsPath) ? defaultLabelsPath : undefined);
    const labels = labelsPath ? loadEvidenceLabels(labelsPath) : DEFAULT_EVIDENCE_LABELS;

    const bridge = new PythonBridge({
      pythonPath: options.pythonPath,
      workspace: options.workspace,
      mode: options.mode,
    });
    audit = new AuditLog(options.workspace, bridge.runId);
    const status = await bridge.workspaceStatus();
    audit.write("session.start", {
      workspace: options.workspace,
      mode: options.mode,
      model: options.model,
      agentDir: options.agentDir,
      head: status.head,
      approval_labels: labelsPath ?? "default",
      prompt_sha256: SYSTEM_PROMPT_SHA256,
      tool_contract_sha256: toolContractSha256(),
    });

    const { modelRuntime, model } = await resolveModel(options.agentDir, options.model);
    const backend = new HostPolicyBackend(
      bridgeBackend(bridge, undefined), bridge, io, audit, options.maxQuestions, labels,
    );
    policyBackend = backend;
    session = await createDqSession({
      cwd: options.workspace,
      agentDir: options.agentDir,
      model,
      modelRuntime,
      backend,
    });
    const detach = attachEventRenderer(session, io, audit, backend);

    if (io.presenter) {
      io.presenter.startBanner({
        workspace: status.workspace,
        mode: options.mode === "review" ? "逐提案审批档（review）" : "风险分级档（guarded）",
        model: options.model,
        head: status.head,
      });
    } else {
      io.stdout.write("dq 数据质量智能体\n");
      io.stdout.write(`工作区: ${escapeUnsafeText(status.workspace)}\n`);
      io.stdout.write(`档位: ${options.mode === "review" ? "逐提案审批档（review）" : "风险分级档（guarded）"}\n`);
      io.stdout.write(`模型: ${escapeUnsafeText(options.model)}\n`);
      io.stdout.write(`HEAD: ${escapeUnsafeText(status.head)}\n`);
      io.stdout.write("输入 /help 查看人类命令；审批必须输入预览哈希前缀。\n");
    }

    if (options.task) {
      if (io.presenter) io.presenter.userMessage(options.task);
      else io.stdout.write(`\n任务: ${escapeUnsafeText(options.task)}\n`);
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
      if (command.startsWith("/export")) {
        const target = unquoteArgument(command.slice("/export".length));
        if (!target) {
          io.stderr.write("??: /export <path>?????????????\n");
          continue;
        }
        try {
          const exported = await bridge.exportDataset(target);
          printExportResult(io, exported);
          audit.write("host.export", { path: target, result: clipAudit(exported) });
        } catch (error) {
          if (error instanceof BridgeError) {
            io.stderr.write(`????? ${error.code}: ${escapeUnsafeText(error.message)}\n`);
            if (Object.keys(error.details).length) io.stderr.write(displayJson(error.details) + "\n");
            audit.write("host.export_failed", { path: target, code: error.code, details: clipAudit(error.details) });
            continue;
          }
          throw error;
        }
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
    process.removeListener("SIGINT", onSigint);
    if (session) session.dispose();
    if (audit) {
      try {
        audit.write("session.end", { exitCode });
      } catch {
        // The shell is already ending; never hide the original failure.
      }
      try {
        policyBackend?.finalizeDecisions();
      } catch {
        // Derived view only.
      }
      io.stdout.write(`\n事件日志: ${audit.path}\n`);
      try {
        io.stdout.write("决策记录: " + audit.decisionsPath + "\n");
      } catch {
        // Never hide the original failure.
      }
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
