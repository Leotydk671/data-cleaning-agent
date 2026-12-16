/**
 * The only place that knows how the Node host talks to dq_core.
 *
 * Wire contract (dq.bridge.v0, documented in agent/protocol/):
 *   one process per call, one JSON request on stdin, one JSON envelope on stdout.
 *
 * Everything Python-ish stops here: the rest of the host only sees
 * `callTool(...)` returning a plain object or throwing a BridgeError.
 * Adding NDJSON progress later must not change these signatures: a progress
 * channel is an extra option here, not a new transport for callers.
 */
import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { platform } from "node:process";
import type { ToolName } from "./manifest.ts";

export const BRIDGE_VERSION = "dq.bridge.v0";
export const WORKER_PROTOCOL_VERSION = "dq.worker.v1";
export const BRIDGE_MODULE = "dq_core.bridge";

const DEFAULT_TIMEOUT_MS = 120_000;
const MAX_STDOUT_BYTES = 8 * 1024 * 1024;
const MAX_STDERR_BYTES = 64 * 1024;

export type Autonomy = "review" | "guarded";
export type BridgeKind = "tool" | "host_approve_commit" | "host_export_preview_diff" | "host_export_dataset" | "host_revert" | "host_status" | "host_record_user_decision" | "host_estimate_effect";

export interface PythonBridgeOptions {
  pythonPath: string;
  workspace: string;
  mode: Autonomy;
  runId?: string;
  timeoutMs?: number;
  env?: Record<string, string | undefined>;
}

export interface CallOptions {
  signal?: AbortSignal;
}

export interface ApprovalOptions extends CallOptions {
  approver?: string;
  expectedPreviewHash?: string;
  expectedProposalSummarySha256?: string;
}

export interface RevertOptions extends CallOptions {
  reason?: string;
  actor?: string;
}

export interface ExportDatasetOptions extends CallOptions {
  report?: string;
  waivers?: string[];
  waiverReason?: string;
}

export interface UserDecisionPayload {
  question_id: string;
  question: string;
  answer_text: string;
  option_index: number;
  option_label: string;
  option_effect: string;
  column: string;
  kind: "domain_bound" | "approve_modify";
  lower?: number;
  upper?: number;
  replacement?: string | number | boolean | null;
  source: "user";
}

export interface UserDecisionResult {
  evidence_id: string;
  decision_id: string;
  base_version: string;
}

export interface WorkspaceStatus {
  workspace: string;
  dataset_id: string;
  head: string;
  versions: Array<{ version: string; kind: string | null; parent: string | null }>;
  event_count: number;
}

/** A failure that carries the dq error code, whatever layer produced it. */
export class BridgeError extends Error {
  code: string;
  details: Record<string, unknown>;
  requestId: string | null;

  constructor(
    code: string,
    message: string,
    details: Record<string, unknown> = {},
    requestId: string | null = null,
  ) {
    super(message);
    this.name = "BridgeError";
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

export class PythonBridge {
  #pythonPath: string;
  #workspace: string;
  #mode: Autonomy;
  #timeoutMs: number;
  #env: Record<string, string | undefined>;
  #runId: string;
  #requestPrefix: string;
  #counter = 0;
  #queue: Promise<unknown> = Promise.resolve();

  constructor(options: PythonBridgeOptions) {
    if (!options || typeof options.pythonPath !== "string" || !options.pythonPath) {
      throw new BridgeError("bridge_config", "pythonPath is required");
    }
    if (typeof options.workspace !== "string" || !options.workspace) {
      throw new BridgeError("bridge_config", "workspace is required");
    }
    if (options.mode !== "review" && options.mode !== "guarded") {
      throw new BridgeError("bridge_config", "mode must be review or guarded");
    }
    if (options.timeoutMs !== undefined && (!Number.isInteger(options.timeoutMs) || options.timeoutMs <= 0)) {
      throw new BridgeError("bridge_config", "timeoutMs must be a positive integer");
    }
    this.#pythonPath = options.pythonPath;
    this.#workspace = options.workspace;
    this.#mode = options.mode;
    this.#timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.#env = { ...process.env, ...(options.env ?? {}) };
    this.#runId = options.runId ?? newRunId();
    this.#requestPrefix = randomBytes(3).toString("hex");
  }

  /** Stable for the whole conversation: proposals are stored under this id. */
  get runId(): string {
    return this.#runId;
  }

  get mode(): Autonomy {
    return this.#mode;
  }

  /** Call one of the six model-visible domain tools and return its result. */
  async callTool(tool: ToolName, args: Record<string, unknown> = {}, options: CallOptions = {}): Promise<unknown> {
    const requestId = this.#nextRequestId();
    const envelope = await this.#enqueue(() =>
      this.#invoke(
        requestId,
        "tool",
        {
          protocol_version: WORKER_PROTOCOL_VERSION,
          request_id: requestId,
          tool,
          args,
        },
        false,
        options.signal,
      ),
    );
    return unwrapToolResult(envelope, requestId);
  }

  /**
   * Approval is a host action: the approval token is minted and consumed inside
   * the Python process and never crosses this boundary.
   */
  approveAndCommit(proposalId: string, options: ApprovalOptions = {}): Promise<unknown> {
    const requestId = this.#nextRequestId();
    const payload: Record<string, unknown> = { proposal_id: proposalId };
    if (options.approver !== undefined) payload.approver = options.approver;
    if (options.expectedPreviewHash !== undefined) {
      payload.expected_preview_hash = options.expectedPreviewHash;
    }
    if (options.expectedProposalSummarySha256 !== undefined) {
      payload.expected_proposal_summary_sha256 = options.expectedProposalSummarySha256;
    }
    return this.#enqueue(() =>
      this.#invoke(requestId, "host_approve_commit", payload, true, options.signal),
    );
  }

  /**
   * Export a verified preview diff to a host-owned text file. This is not a
   * model tool; Python checks the full preview hash before writing anything.
   */
  exportPreviewDiff(
    proposalId: string,
    expectedPreviewHash: string,
    options: CallOptions = {},
  ): Promise<unknown> {
    if (typeof proposalId !== "string" || !proposalId) {
      throw new BridgeError("invalid_preview_export", "proposalId must be a non-empty string");
    }
    if (typeof expectedPreviewHash !== "string" || expectedPreviewHash.length !== 64) {
      throw new BridgeError("invalid_preview_export", "expectedPreviewHash must be a full hash");
    }
    const requestId = this.#nextRequestId();
    return this.#enqueue(() =>
      this.#invoke(
        requestId,
        "host_export_preview_diff",
        { proposal_id: proposalId, expected_preview_hash: expectedPreviewHash },
        true,
        options.signal,
      ),
    );
  }

  /**
   * Move HEAD back to an ancestor. This is a host-only action and is never
   * registered as a model tool. The immutable data versions are not rewritten.
   */
  /**
   * Write a transport export through the host-side quality gate. This is a
   * human command, never a model tool; the Python kernel decides whether the
   * current HEAD is allowed to leave the workspace.
   */
  exportDataset(output: string, options: ExportDatasetOptions = {}): Promise<unknown> {
    if (typeof output !== "string" || !output || output.length > 4096) {
      throw new BridgeError("invalid_export", "output must be a non-empty string of at most 4096 characters");
    }
    if (options.report !== undefined && (typeof options.report !== "string" || !options.report || options.report.length > 4096)) {
      throw new BridgeError("invalid_export", "report must be a non-empty string or omitted");
    }
    const waivers = options.waivers ?? [];
    if (!Array.isArray(waivers) || waivers.length > 20 || waivers.some((item) => typeof item !== "string" || item.length > 200)) {
      throw new BridgeError("invalid_export", "waivers must contain at most 20 short strings");
    }
    if (options.waiverReason !== undefined && (typeof options.waiverReason !== "string" || options.waiverReason.length > 500)) {
      throw new BridgeError("invalid_export", "waiverReason must be a string of at most 500 characters");
    }
    const requestId = this.#nextRequestId();
    const payload: Record<string, unknown> = { output, waivers };
    if (options.report !== undefined) payload.report = options.report;
    if (options.waiverReason !== undefined) payload.waiver_reason = options.waiverReason;
    return this.#enqueue(() =>
      this.#invoke(requestId, "host_export_dataset", payload, true, options.signal),
    );
  }

  /**
   * Record a structured user decision selected in ask_user. This is a host
   * action: Python writes the evidence record, and the model only receives
   * the evidence id it may cite in a later plan.
   */
  async recordUserDecision(payload: UserDecisionPayload, options: CallOptions = {}): Promise<UserDecisionResult> {
    const requestId = this.#nextRequestId();
    const result = await this.#enqueue(() =>
      this.#invoke(
        requestId,
        "host_record_user_decision",
        payload as unknown as Record<string, unknown>,
        true,
        options.signal,
      ),
    );
    if (result === null || typeof result !== "object" || Array.isArray(result)) {
      throw new BridgeError("bridge_bad_envelope", "user decision result is not an object", {}, requestId);
    }
    const body = result as Record<string, unknown>;
    if (
      typeof body.evidence_id !== "string" ||
      typeof body.decision_id !== "string" ||
      typeof body.base_version !== "string"
    ) {
      throw new BridgeError("bridge_bad_envelope", "user decision result has the wrong shape", {}, requestId);
    }
    return { evidence_id: body.evidence_id, decision_id: body.decision_id, base_version: body.base_version };
  }

  /**
   * Ask the engine for the row arithmetic behind an approval option. The model
   * declares intent; the host owns the counts.
   */
  async estimateEffect(spec: Record<string, unknown>, options: CallOptions = {}): Promise<Record<string, unknown>> {
    const requestId = this.#nextRequestId();
    const result = await this.#enqueue(() =>
      this.#invoke(requestId, "host_estimate_effect", { spec }, true, options.signal),
    );
    if (result === null || typeof result !== "object" || Array.isArray(result)) {
      throw new BridgeError("bridge_bad_envelope", "effect estimate result is not an object", {}, requestId);
    }
    return result as Record<string, unknown>;
  }

  revert(targetVersion: string, options: RevertOptions = {}): Promise<unknown> {
    if (typeof targetVersion !== "string" || !targetVersion) {
      throw new BridgeError("invalid_revert", "targetVersion must be a non-empty string");
    }
    if (options.reason !== undefined && (typeof options.reason !== "string" || !options.reason || options.reason.length > 500)) {
      throw new BridgeError("invalid_revert", "reason must be a non-empty string of at most 500 characters");
    }
    if (options.actor !== undefined && (typeof options.actor !== "string" || !options.actor)) {
      throw new BridgeError("invalid_revert", "actor must be a non-empty string");
    }
    const requestId = this.#nextRequestId();
    const payload: Record<string, unknown> = { target_version: targetVersion };
    if (options.reason !== undefined) payload.reason = options.reason;
    if (options.actor !== undefined) payload.actor = options.actor;
    return this.#enqueue(() =>
      this.#invoke(requestId, "host_revert", payload, true, options.signal),
    );
  }

  /** Read-only workspace state for the human shell; not a model-visible tool. */
  async workspaceStatus(options: CallOptions = {}): Promise<WorkspaceStatus> {
    const requestId = this.#nextRequestId();
    const result = await this.#enqueue(() =>
      this.#invoke(requestId, "host_status", {}, true, options.signal),
    );
    if (result === null || typeof result !== "object" || Array.isArray(result)) {
      throw new BridgeError("bridge_bad_envelope", "status result is not an object", {}, requestId);
    }
    return result as WorkspaceStatus;
  }

  #nextRequestId(): string {
    this.#counter += 1;
    return `req_${this.#requestPrefix}_${this.#counter}`;
  }

  /**
   * One in-flight call at a time. Tool calls are independent on disk, but the
   * run ledger and preview directories are shared, so serializing keeps the
   * observable order deterministic and costs little at ~1 s per cold start.
   */
  #enqueue<T>(task: () => Promise<T>): Promise<T> {
    const run = this.#queue.then(task, task);
    this.#queue = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  async #invoke(
    requestId: string,
    kind: BridgeKind,
    payload: Record<string, unknown>,
    allowHostActions: boolean,
    signal?: AbortSignal,
  ): Promise<unknown> {
    if (signal?.aborted) {
      throw new BridgeError("bridge_aborted", "the bridge call was aborted before it started", {}, requestId);
    }

    const envelope = {
      bridge_version: BRIDGE_VERSION,
      request_id: requestId,
      kind,
      run_id: this.#runId,
      timeout_ms: this.#timeoutMs,
      payload,
    };
    const argv = ["-m", BRIDGE_MODULE, "--workspace", this.#workspace, "--mode", this.#mode];
    if (allowHostActions) argv.push("--allow-host-actions");

    const child = spawn(this.#pythonPath, argv, {
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
      env: { ...this.#env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
    });

    const stdoutChunks: Buffer[] = [];
    const stderrChunks: Buffer[] = [];
    let stdoutBytes = 0;
    let stderrBytes = 0;

    return await new Promise<unknown>((resolve, reject) => {
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | undefined;

      const finish = (action: () => void) => {
        if (settled) return;
        settled = true;
        if (timer !== undefined) clearTimeout(timer);
        if (signal) signal.removeEventListener("abort", onAbort);
        action();
      };
      const fail = (error: BridgeError, kill = true) => {
        const wasPending = !settled;
        finish(() => reject(error));
        if (wasPending && kill) killTree(child.pid);
      };
      const onAbort = () => {
        fail(new BridgeError("bridge_aborted", "the bridge call was aborted", {}, requestId));
      };

      timer = setTimeout(() => {
        fail(
          new BridgeError(
            "bridge_timeout",
            `python bridge did not answer within ${this.#timeoutMs} ms`,
            { kind, timeoutMs: this.#timeoutMs },
            requestId,
          ),
        );
      }, this.#timeoutMs);
      // A watchdog must never be the reason a finished process stays alive.
      timer.unref?.();
      if (signal) signal.addEventListener("abort", onAbort, { once: true });

      child.on("error", (error: Error) => {
        fail(
          new BridgeError(
            "bridge_spawn_failed",
            "could not start the python bridge: " + error.message,
            { pythonPath: this.#pythonPath },
            requestId,
          ),
          false,
        );
      });

      child.stdout.on("data", (chunk: Buffer) => {
        stdoutBytes += chunk.length;
        if (stdoutBytes > MAX_STDOUT_BYTES) {
          fail(
            new BridgeError("bridge_output_too_large", "bridge stdout exceeded the size limit", {
              limitBytes: MAX_STDOUT_BYTES,
            }, requestId),
          );
          return;
        }
        stdoutChunks.push(chunk);
      });
      child.stderr.on("data", (chunk: Buffer) => {
        if (stderrBytes >= MAX_STDERR_BYTES) return;
        stderrBytes += chunk.length;
        stderrChunks.push(chunk);
      });
      // A child that dies early closes the pipe; the close handler reports why.
      child.stdin.on("error", () => {});
      child.stdout.on("error", () => {});
      child.stderr.on("error", () => {});

      child.on("close", (exitCode, signalName) => {
        finish(() => {
          const stdout = Buffer.concat(stdoutChunks).toString("utf8");
          const stderr = Buffer.concat(stderrChunks).toString("utf8");
          try {
            resolve(this.#decode(stdout, stderr, exitCode, signalName, requestId));
          } catch (error) {
            reject(error);
          }
        });
      });

      child.stdin.end(JSON.stringify(envelope), "utf8");
    });
  }

  #decode(
    stdout: string,
    stderr: string,
    exitCode: number | null,
    signalName: string | null,
    requestId: string,
  ): unknown {
    const lines = stdout
      .split("\n")
      .map((line) => (line.endsWith("\r") ? line.slice(0, -1) : line))
      .filter((line) => line.trim() !== "");
    if (lines.length !== 1) {
      throw new BridgeError(
        "bridge_bad_output",
        `expected exactly one JSON line on stdout, got ${lines.length}`,
        { exitCode, signal: signalName, stdout: clip(stdout), stderr: clip(stderr) },
        requestId,
      );
    }

    let envelope: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(lines[0]);
      if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("not an object");
      }
      envelope = parsed as Record<string, unknown>;
    } catch (error) {
      throw new BridgeError(
        "bridge_bad_json",
        "bridge stdout is not a JSON object: " + (error as Error).message,
        { stdout: clip(stdout), stderr: clip(stderr) },
        requestId,
      );
    }

    if (envelope.bridge_version !== BRIDGE_VERSION) {
      throw new BridgeError(
        "bridge_version_mismatch",
        "bridge replied with a different protocol version",
        { expected: BRIDGE_VERSION, actual: envelope.bridge_version },
        requestId,
      );
    }
    if (envelope.request_id !== requestId) {
      throw new BridgeError(
        "bridge_request_mismatch",
        "bridge reply does not belong to this request",
        { expected: requestId, actual: envelope.request_id },
        requestId,
      );
    }
    if (envelope.ok === true) {
      return envelope.result;
    }
    if (envelope.ok === false) {
      const body = envelope.error;
      const error = (body !== null && typeof body === "object" ? body : {}) as Record<string, unknown>;
      throw new BridgeError(
        typeof error.code === "string" ? error.code : "bridge_error",
        typeof error.message === "string" ? error.message : "the python bridge reported a failure",
        (error.details !== null && typeof error.details === "object" && !Array.isArray(error.details)
          ? (error.details as Record<string, unknown>)
          : {}),
        requestId,
      );
    }
    throw new BridgeError(
      "bridge_bad_envelope",
      "bridge envelope has no boolean ok field",
      { envelope: clip(JSON.stringify(envelope)) },
      requestId,
    );
  }
}

/**
 * The worker wraps every result in its own envelope. The model only needs the
 * result, but the envelope is still checked so a mismatch cannot pass silently.
 */
function unwrapToolResult(value: unknown, requestId: string): unknown {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new BridgeError("bridge_bad_envelope", "tool result is not an object", {}, requestId);
  }
  const body = value as Record<string, unknown>;
  if (body.protocol_version !== WORKER_PROTOCOL_VERSION) {
    throw new BridgeError(
      "bridge_version_mismatch",
      "worker replied with a different protocol version",
      { expected: WORKER_PROTOCOL_VERSION, actual: body.protocol_version },
      requestId,
    );
  }
  if (body.ok !== true) {
    throw new BridgeError("bridge_bad_envelope", "tool result is not marked ok", {}, requestId);
  }
  return body.result;
}

function newRunId(): string {
  const stamp = new Date().toISOString().replace(/[-:.TZ]/g, "").slice(0, 14);
  return `run_${stamp}_${randomBytes(4).toString("hex")}`;
}

function clip(text: string, limit = 2000): string {
  return text.length <= limit ? text : text.slice(0, limit) + "...";
}

/** python may start grandchildren; on Windows only a tree kill is reliable. */
function killTree(pid: number | undefined): void {
  if (pid === undefined) return;
  if (platform === "win32") {
    spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
    return;
  }
  try {
    process.kill(-pid, "SIGKILL");
  } catch {
    try {
      process.kill(pid, "SIGKILL");
    } catch {
      // already gone
    }
  }
}