/**
 * Deterministic replay of a recorded dq agent tool trace.
 *
 * Replay never calls a model, never reads stdin for answers, and never
 * approves or commits a proposal. It re-executes the recorded domain tools
 * against a workspace and compares the observations with the recording.
 *
 * The recording is the JSONL audit file written by `cli.ts`. The important
 * events are `tool.start`, `tool.end`, `question.*`, and `approval.commit`.
 * A trace that contains a host commit is only replayed up to that commit:
 * reproducing a commit would require consuming an approval that belonged to
 * the recorded human, so replay stops instead of guessing.
 */
import { readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { TOOL_NAMES, type ToolName } from "./manifest.ts";
import { BridgeError, PythonBridge } from "./python-bridge.ts";
import { DEFAULT_LABEL, type AskUserResult, type QuestionDefault } from "./question.ts";
import { AUDIT_CLIP_MARKER, isClippedAudit, sha256Json } from "./audit-format.ts";

export type AuditRecord = Record<string, unknown>;

export class ReplayError extends Error {
  code: string;
  details: Record<string, unknown>;

  constructor(code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = "ReplayError";
    this.code = code;
    this.details = details;
  }
}

export interface ReplayOptions {
  workspace: string;
  auditPath: string;
  pythonPath: string;
  allowTruncatedArgs?: boolean;
  timeoutMs?: number;
}

export interface ReplayStepReport {
  sequence: number;
  tool: string;
  tool_call_id: string | null;
  status: "ok" | "error" | "not_executed";
  verified: boolean;
  unverified_reasons: string[];
  recorded_ok: boolean | null;
  args_sha256: string;
  result_sha256: string | null;
  comparisons: string[];
  warnings: string[];
  proposal_id: string | null;
  question_id: string | null;
}

export interface ReplayReport {
  schema_version: 1;
  ok: boolean;
  audit_path: string;
  workspace: string;
  run_id: string | null;
  head_before: string;
  head_after: string;
  stop: { reason: "end_of_trace" | "approval_commit" | "host_revert"; sequence: number | null };
  steps: ReplayStepReport[];
  unverified_steps: number;
  warnings: string[];
}

interface StartRecord {
  record: AuditRecord;
  sequence: number;
  tool: string;
  toolCallId: string | null;
  argsText: string;
  argsSha256: string | null;
  argsTruncated: boolean;
  end: EndRecord | null;
  call: AuditRecord | null;
  result: AuditRecord | null;
  question: AuditRecord | null;
}

interface EndRecord {
  record: AuditRecord;
  sequence: number;
  tool: string;
  toolCallId: string | null;
  isError: boolean;
  start: StartRecord | null;
}

function isRecord(value: unknown): value is AuditRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) ? value : null;
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function boolValue(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function sequenceOf(record: AuditRecord, fallback: number): number {
  const value = numberValue(record.sequence);
  return value === null ? fallback : value;
}

export function readAuditLog(path: string): AuditRecord[] {
  let text: string;
  try {
    text = readFileSync(path, "utf8");
  } catch (error) {
    throw new ReplayError("replay_audit_unreadable", "cannot read audit log", {
      path,
      cause: error instanceof Error ? error.message : String(error),
    });
  }
  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
  const events: AuditRecord[] = [];
  let lastSequence = 0;
  for (const [index, raw] of text.split(/\r?\n/).entries()) {
    const line = raw.trim();
    if (!line) continue;
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch {
      throw new ReplayError("replay_audit_corrupt", "audit line is not JSON", {
        path,
        line: index + 1,
      });
    }
    if (!isRecord(parsed)) {
      throw new ReplayError("replay_audit_corrupt", "audit line is not an object", {
        path,
        line: index + 1,
      });
    }
    const sequence = sequenceOf(parsed, events.length + 1);
    if (sequence <= lastSequence) {
      throw new ReplayError("replay_audit_order", "audit sequence is not strictly increasing", {
        path,
        line: index + 1,
        previous: lastSequence,
        sequence,
      });
    }
    lastSequence = sequence;
    events.push({ ...parsed, sequence });
  }
  if (!events.length) {
    throw new ReplayError("replay_audit_empty", "audit log has no events", { path });
  }
  return events;
}

function parseArgs(
  start: StartRecord,
  allowTruncated: boolean,
): { args: Record<string, unknown>; truncated: boolean } {
  let text = start.argsText;
  const truncated = start.argsTruncated || isClippedAudit(text);
  if (truncated) {
    if (!allowTruncated) {
      throw new ReplayError("replay_args_truncated", "recorded tool arguments were truncated", {
        tool: start.tool,
        sequence: start.sequence,
      });
    }
    if (!text.endsWith(AUDIT_CLIP_MARKER)) {
      throw new ReplayError("replay_args_truncated", "recorded tool arguments were truncated", {
        tool: start.tool,
        sequence: start.sequence,
      });
    }
    text = text.slice(0, -AUDIT_CLIP_MARKER.length);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new ReplayError(
      "replay_args_invalid",
      truncated
        ? "truncated arguments cannot be parsed even with allowTruncatedArgs"
        : "recorded tool arguments are not valid JSON",
      { tool: start.tool, sequence: start.sequence },
    );
  }
  if (!isRecord(parsed)) {
    throw new ReplayError("replay_args_invalid", "recorded tool arguments are not an object", {
      tool: start.tool,
      sequence: start.sequence,
    });
  }
  const actual = sha256Json(parsed);
  if (start.argsSha256 !== null && actual !== start.argsSha256) {
    throw new ReplayError("replay_args_hash_mismatch", "tool.start argument hash does not match", {
      tool: start.tool,
      sequence: start.sequence,
      recorded: start.argsSha256,
      actual,
    });
  }
  return { args: parsed, truncated };
}

function markUnverified(step: ReplayStepReport, reason: string): void {
  step.verified = false;
  if (!step.unverified_reasons.includes(reason)) step.unverified_reasons.push(reason);
}

function isEmptyVerify(args: Record<string, unknown>): boolean {
  const assertions = args.assertions;
  return !(Array.isArray(assertions) && assertions.length > 0);
}

function pairToolEvents(events: AuditRecord[]): StartRecord[] {
  const starts: StartRecord[] = [];
  const ends: EndRecord[] = [];
  const questions: AuditRecord[] = [];
  const calls: AuditRecord[] = [];
  const results: AuditRecord[] = [];

  for (const [index, record] of events.entries()) {
    const type = stringValue(record.type);
    const sequence = sequenceOf(record, index + 1);
    if (type === "tool.start") {
      const tool = stringValue(record.tool);
      const args = stringValue(record.args);
      if (!tool || args === null) {
        throw new ReplayError("replay_audit_corrupt", "tool.start is missing tool or args", { sequence });
      }
      starts.push({
        record,
        sequence,
        tool,
        toolCallId: stringValue(record.tool_call_id),
        argsText: args,
        argsSha256: stringValue(record.args_sha256),
        argsTruncated: boolValue(record.args_truncated) ?? false,
        end: null,
        call: null,
        result: null,
        question: null,
      });
    } else if (type === "tool.end") {
      const tool = stringValue(record.tool);
      if (!tool) {
        throw new ReplayError("replay_audit_corrupt", "tool.end is missing tool", { sequence });
      }
      ends.push({
        record,
        sequence,
        tool,
        toolCallId: stringValue(record.tool_call_id),
        isError: boolValue(record.isError) ?? false,
        start: null,
      });
    } else if (type === "question.asked") {
      questions.push(record);
    } else if (type === "tool.call") {
      calls.push(record);
    } else if (type === "tool.result") {
      results.push(record);
    }
  }

  const usedEnds = new Set<EndRecord>();
  const remainingStarts: StartRecord[] = [];
  for (const start of starts) {
    if (start.toolCallId !== null) {
      const end = ends.find((candidate) => !usedEnds.has(candidate) && candidate.toolCallId === start.toolCallId);
      if (end) {
        if (end.tool !== start.tool) {
          throw new ReplayError("replay_tool_id_mismatch", "tool.start and tool.end disagree on tool", {
            tool_call_id: start.toolCallId,
            start: start.tool,
            end: end.tool,
          });
        }
        start.end = end;
        end.start = start;
        usedEnds.add(end);
      } else {
        remainingStarts.push(start);
      }
    } else {
      remainingStarts.push(start);
    }
  }
  for (const start of remainingStarts) {
    const end = ends.find((candidate) =>
      !usedEnds.has(candidate)
      && candidate.tool === start.tool
      && candidate.sequence > start.sequence
    );
    if (!end) {
      throw new ReplayError("replay_unpaired_tool_start", "tool.start has no matching tool.end", {
        tool: start.tool,
        sequence: start.sequence,
      });
    }
    start.end = end;
    end.start = start;
    usedEnds.add(end);
  }
  if (usedEnds.size !== ends.length) {
    const orphan = ends.find((candidate) => !usedEnds.has(candidate));
    throw new ReplayError("replay_unpaired_tool_end", "tool.end has no matching tool.start", {
      tool: orphan?.tool ?? null,
      sequence: orphan?.sequence ?? null,
    });
  }

  // New traces carry tool_call_id on tool.call/tool.result. Older traces only
  // carry tool names, so attach those records in order per tool.
  const usedCalls = new Set<AuditRecord>();
  const usedResults = new Set<AuditRecord>();
  for (const start of starts) {
    if (start.toolCallId !== null) {
      const call = calls.find((candidate) =>
        !usedCalls.has(candidate) && candidate.tool_call_id === start.toolCallId
      );
      if (call) {
        start.call = call;
        usedCalls.add(call);
      }
      const result = results.find((candidate) =>
        !usedResults.has(candidate) && candidate.tool_call_id === start.toolCallId
      );
      if (result) {
        start.result = result;
        usedResults.add(result);
      }
    }
  }
  for (const start of starts) {
    if (start.call === null) {
      const call = calls.find((candidate) =>
        !usedCalls.has(candidate) && candidate.tool === start.tool
      );
      if (call) {
        start.call = call;
        usedCalls.add(call);
      }
    }
    if (start.result === null) {
      const result = results.find((candidate) =>
        !usedResults.has(candidate) && candidate.tool === start.tool
      );
      if (result) {
        start.result = result;
        usedResults.add(result);
      }
    }
  }

  // Match structured questions to ask_user calls. New traces carry the tool
  // call id; legacy traces are matched in order.
  const askStarts = starts.filter((start) => start.tool === "ask_user");
  const usedQuestions = new Set<AuditRecord>();
  for (const start of askStarts) {
    if (start.toolCallId !== null) {
      const question = questions.find((candidate) =>
        !usedQuestions.has(candidate) && candidate.tool_call_id === start.toolCallId
      );
      if (question) {
        start.question = question;
        usedQuestions.add(question);
      }
    }
  }
  for (const start of askStarts) {
    if (start.question !== null) continue;
    const question = questions.find((candidate) => !usedQuestions.has(candidate));
    if (question) {
      start.question = question;
      usedQuestions.add(question);
    }
  }

  return starts.sort((left, right) => left.sequence - right.sequence);
}

function findStop(events: AuditRecord[]): ReplayReport["stop"] {
  for (const record of events) {
    const type = stringValue(record.type);
    if (type === "approval.commit") {
      return { reason: "approval_commit", sequence: numberValue(record.sequence) };
    }
    if (type === "host.revert") {
      return { reason: "host_revert", sequence: numberValue(record.sequence) };
    }
  }
  return { reason: "end_of_trace", sequence: null };
}

function recordedPreviewHashFor(events: AuditRecord[], proposalId: string): string | null {
  for (const record of events) {
    const recordProposalId = stringValue(record.proposalId) ?? stringValue(record.proposal_id);
    if (recordProposalId !== proposalId) continue;
    const previewHash = stringValue(record.previewHash) ?? stringValue(record.preview_hash);
    if (previewHash !== null) return previewHash;
  }
  return null;
}

function parsePiResult(record: EndRecord | null): unknown {
  const text = record ? stringValue(record.record.result) : null;
  if (text === null) return null;
  try {
    const parsed = JSON.parse(text);
    if (!isRecord(parsed)) return parsed;
    if (parsed.structuredContent !== undefined) return parsed.structuredContent;
    const details = isRecord(parsed.details) ? parsed.details : null;
    if (details && details.result !== undefined) return details.result;
    return null;
  } catch {
    return null;
  }
}

function firstDifference(left: unknown, right: unknown, path = "$"): string | null {
  if (JSON.stringify(left) === JSON.stringify(right)) return null;
  if (Array.isArray(left) && Array.isArray(right)) {
    if (left.length !== right.length) return `${path}.length`;
    for (let index = 0; index < left.length; index += 1) {
      const found = firstDifference(left[index], right[index], `${path}[${index}]`);
      if (found !== null) return found;
    }
    return path;
  }
  if (isRecord(left) && isRecord(right)) {
    const keys = new Set([...Object.keys(left), ...Object.keys(right)]);
    for (const key of [...keys].sort()) {
      if (!(key in left) || !(key in right)) return `${path}.${key}`;
      const found = firstDifference(left[key], right[key], `${path}.${key}`);
      if (found !== null) return found;
    }
    return path;
  }
  return path;
}

function expectedQuestionResult(start: StartRecord, events: AuditRecord[]): AskUserResult | null {
  if (start.question === null) return null;
  const questionId = stringValue(start.question.question_id);
  if (!questionId) {
    throw new ReplayError("replay_question_corrupt", "question.asked is missing question_id", {
      sequence: start.sequence,
    });
  }
  const related = events.filter((record) => stringValue(record.question_id) === questionId);
  const answered = related.filter((record) => stringValue(record.type) === "question.answered").at(-1);
  const defaulted = related.filter((record) => stringValue(record.type) === "question.defaulted").at(-1);
  const freeText = related.filter((record) => stringValue(record.type) === "question.free_text").at(-1);
  const cancelled = related.find((record) => stringValue(record.type) === "question.cancelled");
  if (cancelled && !answered && !defaulted && !freeText) {
    throw new ReplayError("replay_question_cancelled", "recorded question was cancelled without an answer", {
      question_id: questionId,
    });
  }
  if (answered) {
    const index = numberValue(answered.choice_index);
    const label = stringValue(answered.choice_label);
    const answer = stringValue(answered.answer);
    if (answer === null) {
      throw new ReplayError("replay_question_corrupt", "question.answered is missing answer", {
        question_id: questionId,
      });
    }
    const recorded = related
      .filter((record) => stringValue(record.type) === "question.decision_recorded")
      .at(-1);
    const decisionId = recorded ? stringValue(recorded.decision_id) : null;
    return {
      question_id: questionId,
      answer,
      choice: index !== null && label !== null ? { index, label } : null,
      source: "user",
      approval: false,
      ...(decisionId ? { decision_id: decisionId } : {}),
    };
  }
  if (defaulted) {
    const value = stringValue(defaulted.default) as QuestionDefault | null;
    if (value === null || !(value in DEFAULT_LABEL)) {
      throw new ReplayError("replay_question_corrupt", "question.defaulted has an unknown default", {
        question_id: questionId,
      });
    }
    return {
      question_id: questionId,
      answer: DEFAULT_LABEL[value],
      choice: null,
      source: "default",
      approval: false,
    };
  }
  if (freeText) {
    const text = stringValue(freeText.text);
    if (text === null) {
      throw new ReplayError("replay_question_corrupt", "question.free_text is missing text", {
        question_id: questionId,
      });
    }
    return {
      question_id: questionId,
      answer: text,
      choice: null,
      source: "free_text",
      approval: false,
    };
  }
  throw new ReplayError("replay_question_unanswered", "recorded question has no answer", {
    question_id: questionId,
  });
}

function compareProposal(
  actual: unknown,
  expected: unknown,
  step: ReplayStepReport,
  events: AuditRecord[],
): void {
  if (!isRecord(actual) || !isRecord(expected)) {
    throw new ReplayError("replay_proposal_mismatch", "propose_plan result is not an object", {
      actual_type: typeof actual,
      expected_type: typeof expected,
    });
  }
  const actualId = stringValue(actual.proposal_id);
  const expectedId = stringValue(expected.proposal_id);
  if (actualId === null || expectedId === null) {
    throw new ReplayError("replay_proposal_missing_id", "propose_plan result has no proposal_id", {
      actual: actualId,
      expected: expectedId,
    });
  }
  step.proposal_id = actualId;
  if (actualId !== expectedId) {
    throw new ReplayError("replay_proposal_mismatch", "replayed proposal id differs from recording", {
      recorded: expectedId,
      actual: actualId,
      first_difference: firstDifference(actual, expected),
    });
  }
  const actualPreviewHash = stringValue(actual.preview_hash);
  const expectedPreviewHash = stringValue(expected.preview_hash) ?? recordedPreviewHashFor(events, actualId);
  if (expectedPreviewHash !== null) {
    if (actualPreviewHash === null) {
      throw new ReplayError("replay_proposal_mismatch", "replayed proposal has no preview_hash", {
        proposal_id: actualId,
        recorded: expectedPreviewHash,
        actual: actualPreviewHash,
      });
    }
    if (actualPreviewHash !== expectedPreviewHash) {
      throw new ReplayError("replay_proposal_mismatch", "replayed preview hash differs from recording", {
        proposal_id: actualId,
        recorded: expectedPreviewHash,
        actual: actualPreviewHash,
      });
    }
    step.comparisons.push("preview_hash");
  } else {
    markUnverified(step, "proposal_preview_hash_missing");
    step.warnings.push("recorded proposal has no preview_hash; only proposal_id was compared");
  }
  const actualModelView = isRecord(actual.model_view) ? actual.model_view : null;
  const expectedModelView = isRecord(expected.model_view) ? { ...expected.model_view } : { ...expected };
  if (expectedModelView) delete expectedModelView.host_action;
  if (actualModelView !== null && expectedModelView !== null) {
    const actualRisk = stringValue(actual.risk);
    const expectedRisk = isRecord(expectedModelView.risk) ? stringValue(expectedModelView.risk.level) : null;
    if (actualRisk !== null && expectedRisk !== null && actualRisk !== expectedRisk) {
      throw new ReplayError("replay_proposal_mismatch", "replayed proposal risk differs from recording", {
        proposal_id: actualId,
        recorded: expectedRisk,
        actual: actualRisk,
      });
    }
    const actualNeedsApproval = boolValue(actual.needs_approval);
    const expectedNeedsApproval = boolValue(expectedModelView.needs_approval);
    if (actualNeedsApproval !== null && expectedNeedsApproval !== null
      && actualNeedsApproval !== expectedNeedsApproval) {
      throw new ReplayError("replay_proposal_mismatch", "replayed needs_approval differs from recording", {
        proposal_id: actualId,
        recorded: expectedNeedsApproval,
        actual: actualNeedsApproval,
      });
    }
    const expectedTarget = isRecord(expectedModelView.target) ? expectedModelView.target : null;
    for (const key of ["dataset_id", "base_version"] as const) {
      const recorded = expectedTarget ? stringValue(expectedTarget[key]) : null;
      const current = stringValue(actual[key]);
      if (recorded !== null && current !== null && recorded !== current) {
        throw new ReplayError("replay_proposal_mismatch", "replayed proposal target differs from recording", {
          proposal_id: actualId,
          field: key,
          recorded,
          actual: current,
        });
      }
    }
    if (isRecord(expectedModelView.impact) && isRecord(actualModelView.impact)) {
      for (const [key, recorded] of Object.entries(expectedModelView.impact)) {
        if (!(key in actualModelView.impact)) continue;
        const current = actualModelView.impact[key];
        if (JSON.stringify(recorded) !== JSON.stringify(current)) {
          throw new ReplayError("replay_proposal_mismatch", "replayed proposal impact differs from recording", {
            proposal_id: actualId,
            field: `impact.${key}`,
            recorded,
            actual: current,
          });
        }
      }
      step.comparisons.push("impact_common");
    }
    step.comparisons.push("model_view_stable_fields");
  } else {
    step.warnings.push("proposal model_view was not comparable");
  }
}

function compareResult(actual: unknown, end: EndRecord | null, step: ReplayStepReport): void {
  const expected = parsePiResult(end);
  const recordedHash = step.result_sha256;
  if (expected !== null) {
    const difference = firstDifference(actual, expected);
    if (difference !== null) {
      throw new ReplayError("replay_result_mismatch", "replayed tool result differs from recording", {
        tool: step.tool,
        sequence: step.sequence,
        first_difference: difference,
      });
    }
    step.comparisons.push("structuredContent");
  } else if (recordedHash === null) {
    throw new ReplayError(
      "replay_result_unverifiable",
      "recorded tool result is not parseable and has no result hash",
      { tool: step.tool, sequence: step.sequence },
    );
  } else {
    step.warnings.push("recorded result was not parseable; only the result hash was compared");
  }
  if (recordedHash !== null) {
    const actualHash = sha256Json(actual);
    if (actualHash !== recordedHash) {
      throw new ReplayError("replay_result_hash_mismatch", "replayed result hash differs from recording", {
        tool: step.tool,
        sequence: step.sequence,
        recorded: recordedHash,
        actual: actualHash,
      });
    }
    step.comparisons.push("result_sha256");
  }
}

export async function replayRun(options: ReplayOptions): Promise<ReplayReport> {
  const auditPath = resolve(options.auditPath);
  const workspace = resolve(options.workspace);
  const events = readAuditLog(auditPath);
  const sessionStart = events.find((record) => stringValue(record.type) === "session.start") ?? null;
  const runId = sessionStart
    ? stringValue(sessionStart.run_id) ?? basename(auditPath, ".jsonl")
    : basename(auditPath, ".jsonl");
  const recordedHead = sessionStart ? stringValue(sessionStart.head) : null;
  const stop = findStop(events);
  const starts = pairToolEvents(events);
  const bridge = new PythonBridge({
    pythonPath: options.pythonPath,
    workspace,
    mode: "review",
    timeoutMs: options.timeoutMs,
  });
  const before = await bridge.workspaceStatus();
  if (recordedHead !== null && recordedHead !== before.head) {
    throw new ReplayError("replay_workspace_head_mismatch", "workspace HEAD differs from the recording", {
      recorded: recordedHead,
      actual: before.head,
    });
  }

  const report: ReplayReport = {
    schema_version: 1,
    ok: true,
    audit_path: auditPath,
    workspace,
    run_id: runId,
    head_before: before.head,
    head_after: before.head,
    stop,
    steps: [],
    unverified_steps: 0,
    warnings: [],
  };
  if (recordedHead === null) report.warnings.push("session.start has no head; workspace identity was not checked");

  for (const start of starts) {
    if (stop.sequence !== null && start.sequence >= stop.sequence) break;
    if (!TOOL_NAMES.includes(start.tool as ToolName)) {
      throw new ReplayError("replay_unknown_tool", "recorded tool is not in the model-visible inventory", {
        tool: start.tool,
        sequence: start.sequence,
      });
    }
    const parsed = parseArgs(start, options.allowTruncatedArgs ?? false);
    const args = parsed.args;
    const step: ReplayStepReport = {
      sequence: start.sequence,
      tool: start.tool,
      tool_call_id: start.toolCallId,
      status: "ok",
      verified: true,
      unverified_reasons: [],
      recorded_ok: start.result ? boolValue(start.result.ok) : null,
      args_sha256: start.argsSha256 ?? sha256Json(args),
      result_sha256: start.result ? stringValue(start.result.result_sha256) : null,
      comparisons: [],
      warnings: [],
      proposal_id: null,
      question_id: null,
    };
    if (parsed.truncated) {
      markUnverified(step, "args_truncated");
      step.warnings.push("arguments were replayed from a truncated audit record");
    }

    if (start.tool === "verify" && isEmptyVerify(args)) {
      // Runs before 2026-11-03 could record verify({}), which only walked the
      // event chain. The kernel now rejects that call, so re-executing it would
      // report a fake regression. Keep the recorded observation and say it is
      // unverified instead of pretending the old call proved something.
      step.warnings.push("legacy verify without assertions: recorded result only checked the event chain");
      markUnverified(step, "legacy_empty_verify");
      step.comparisons.push("legacy_observation");
    } else if (start.tool === "ask_user") {
      if (start.question === null) {
        const legacy = parsePiResult(start.end);
        if (!isRecord(legacy)) {
          throw new ReplayError("replay_question_unrecorded", "legacy ask_user has no recorded answer", {
            sequence: start.sequence,
          });
        }
        step.warnings.push("legacy ask_user: used the recorded observation, not a re-execution");
        markUnverified(step, "legacy_ask_user");
        step.comparisons.push("legacy_observation");
        step.question_id = stringValue(legacy.question_id);
      } else {
        const answer = expectedQuestionResult(start, events);
        step.question_id = answer?.question_id ?? null;
        if (answer === null) {
          throw new ReplayError("replay_question_unrecorded", "structured question has no answer", {
            sequence: start.sequence,
          });
        }
        compareResult(answer, start.end, step);
      }
    } else {
      const expectError = (start.result && boolValue(start.result.ok) === false)
        || (start.result === null && start.end?.isError === true);
      let actual: unknown;
      let failed: unknown = null;
      try {
        actual = await bridge.callTool(start.tool as ToolName, args);
      } catch (error) {
        failed = error;
      }
      if (expectError) {
        if (failed === null) {
          throw new ReplayError("replay_error_not_reproduced", "recording says the tool failed, but replay succeeded", {
            tool: start.tool,
            sequence: start.sequence,
          });
        }
        step.status = "error";
        const recordedCode = start.result ? stringValue(start.result.error_code) : null;
        const actualCode = failed instanceof BridgeError ? failed.code : "non_bridge_error";
        if (recordedCode !== null && recordedCode !== actualCode) {
          throw new ReplayError("replay_error_code_mismatch", "replayed error code differs from recording", {
            tool: start.tool,
            sequence: start.sequence,
            recorded: recordedCode,
            actual: actualCode,
          });
        }
        if (recordedCode !== null) {
          step.comparisons.push("error_code");
        } else {
          step.warnings.push("recorded failure has no error_code; only failure was reproduced");
          markUnverified(step, "failure_without_error_code");
        }
      } else {
        if (failed !== null) {
          const message = failed instanceof Error ? failed.message : String(failed);
          const code = failed instanceof BridgeError ? failed.code : "replay_tool_error";
          throw new ReplayError(code, "replayed tool failed although the recording succeeded: " + message, {
            tool: start.tool,
            sequence: start.sequence,
          });
        }
        if (start.tool === "propose_plan") {
          compareProposal(actual, parsePiResult(start.end), step, events);
          step.comparisons.push("proposal_id");
        } else {
          compareResult(actual, start.end, step);
        }
      }
    }
    report.steps.push(step);
  }

  const after = await bridge.workspaceStatus();
  report.head_after = after.head;
  if (after.head !== before.head) {
    throw new ReplayError("replay_mutated_head", "replay changed the workspace HEAD", {
      before: before.head,
      after: after.head,
    });
  }
  report.unverified_steps = report.steps.filter((step) => !step.verified).length;
  report.ok = report.unverified_steps === 0;
  if (!report.ok) {
    report.warnings.push(
      report.unverified_steps + " step(s) could not be fully verified; see unverified_reasons",
    );
  }
  return report;
}
