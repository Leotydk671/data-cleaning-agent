/**
 * Rich terminal presentation for the dq agent CLI.
 *
 * This module is pure rendering logic: no real TTY and no process globals.
 * `terminal-ui.ts` connects the document model to pi-tui, and `cli.ts` talks to
 * it through the optional CliPresenter interface. Approval and question
 * semantics stay in their existing renderers; this layer only frames, colours
 * and groups that text for human display.
 */
import {
  stripTerminalSequences,
  truncateToWidth,
  visibleWidth,
  wrapTextWithAnsi,
} from "@earendil-works/pi-tui";

export type NoticeLevel = "info" | "success" | "warning" | "error";
export type CardKind = "approval" | "question" | "fallback" | "help" | "status" | "info" | "plain";

export interface BannerInfo {
  workspace: string;
  mode: string;
  model: string;
  head: string;
}

export interface ToolStartInfo {
  id: string | null;
  name: string;
  args: unknown;
}

export interface ToolEndInfo {
  id: string | null;
  name: string;
  result: unknown;
  isError: boolean;
}

export interface CliPresenter {
  startBanner(info: BannerInfo): void;
  userMessage(text: string): void;
  assistantDelta(delta: string): void;
  assistantEnd(): void;
  toolStart(info: ToolStartInfo): void;
  toolEnd(info: ToolEndInfo): void;
  notice(text: string, level?: NoticeLevel): void;
  turnSettled(aborted: boolean): void;
}

export interface TerminalTheme {
  readonly enabled: boolean;
  brand(text: string): string;
  title(text: string): string;
  accent(text: string): string;
  accentBold(text: string): string;
  user(text: string): string;
  success(text: string): string;
  successBold(text: string): string;
  warning(text: string): string;
  warningBold(text: string): string;
  error(text: string): string;
  errorBold(text: string): string;
  info(text: string): string;
  dim(text: string): string;
  bold(text: string): string;
  toolName(text: string): string;
  toolSummary(text: string): string;
  toolDetail(text: string): string;
  border(text: string): string;
  code(text: string): string;
  old(text: string): string;
  new(text: string): string;
  approval(text: string): string;
  question(text: string): string;
  questionBold(text: string): string;
  fallback(text: string): string;
  risk(level: string, text: string): string;
}

function sgr(open: string, close: string, enabled: boolean, text: string): string {
  return enabled && text ? `\x1b[${open}m${text}\x1b[${close}m` : text;
}

export function createTerminalTheme(enabled = true): TerminalTheme {
  const fg = (code: string, text: string) => sgr(`38;5;${code}`, "39", enabled, text);
  const boldFg = (code: string, text: string) => sgr(`1;38;5;${code}`, "22;39", enabled, text);
  const riskColors: Record<string, string> = {
    R0: "108",
    R1: "108",
    R2: "179",
    R3: "167",
    R4: "167",
    R5: "167",
  };
  return {
    enabled,
    brand: (text) => boldFg("109", text),
    title: (text) => boldFg("110", text),
    accent: (text) => fg("110", text),
    accentBold: (text) => boldFg("110", text),
    user: (text) => boldFg("110", text),
    success: (text) => fg("108", text),
    successBold: (text) => boldFg("108", text),
    warning: (text) => fg("179", text),
    warningBold: (text) => boldFg("179", text),
    error: (text) => fg("167", text),
    errorBold: (text) => boldFg("167", text),
    info: (text) => fg("110", text),
    dim: (text) => fg("244", text),
    bold: (text) => sgr("1", "22", enabled, text),
    toolName: (text) => boldFg("147", text),
    toolSummary: (text) => fg("250", text),
    toolDetail: (text) => fg("246", text),
    border: (text) => fg("239", text),
    code: (text) => fg("109", text),
    old: (text) => fg("167", text),
    new: (text) => fg("108", text),
    approval: (text) => fg("110", text),
    question: (text) => fg("179", text),
    questionBold: (text) => boldFg("179", text),
    fallback: (text) => fg("167", text),
    risk: (level, text) => boldFg(riskColors[level] ?? "250", text),
  };
}

/** Strip all ANSI/OSC control sequences from a rendered line. */
export function stripAnsi(text: string): string {
  return stripTerminalSequences(text);
}

/**
 * Escape terminal control sequences, bidi overrides and zero-width direction
 * marks before untrusted or model text is placed in the transcript.
 */
export function sanitizeDisplay(value: string): string {
  return String(value ?? "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/\t/g, "  ")
    .replace(/[\u0000-\u0008\u000B-\u001F\u007F-\u009F]/g, (character) =>
      "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0"))
    .replace(/[\u061C\u200B-\u200F\u202A-\u202E\u2060\u2066-\u2069\uFEFF]/g, (character) =>
      "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0"));
}

function asObject(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function truncateChars(text: string, max: number): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length <= max ? flat : flat.slice(0, Math.max(1, max - 1)) + "…";
}

function shortVersion(value: string | null, keep = 10): string {
  if (!value) return "";
  return value.length <= keep ? value : value.slice(0, keep) + "…";
}

function compactRange(value: string): string {
  const match = /^([^→]+)→([^→]+)$/.exec(value);
  return match && match[1] === match[2] ? match[1] : value;
}

function parseMaybeJson(value: unknown): unknown {
  if (typeof value !== "string") return value;
  const trimmed = value.trim();
  if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
    try {
      return JSON.parse(trimmed);
    } catch {
      return value;
    }
  }
  return value;
}

function contentTextOf(record: Record<string, unknown>): string {
  const content = record.content;
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((part) => {
      const item = asObject(part);
      return item && item.type === "text" && typeof item.text === "string" ? item.text : "";
    })
    .filter(Boolean)
    .join("");
}

/**
 * Unwrap the shapes Pi uses for tool results: `details.result`,
 * `structuredContent`, or JSON embedded in a text content item.
 */
export function unwrapToolResult(value: unknown): unknown {
  let current: unknown = value;
  for (let depth = 0; depth < 4; depth += 1) {
    const parsed = parseMaybeJson(current);
    if (parsed !== current) {
      current = parsed;
      continue;
    }
    const record = asObject(current);
    if (!record) return current;
    const details = asObject(record.details);
    if (details) {
      if (details.result !== undefined) {
        current = details.result;
        continue;
      }
      if (details.error !== undefined) {
        current = details.error;
        continue;
      }
    }
    if (record.structuredContent !== undefined && record.structuredContent !== null) {
      current = record.structuredContent;
      continue;
    }
    const text = contentTextOf(record);
    if (text) {
      current = text;
      continue;
    }
    return current;
  }
  return current;
}

function errorSummaryOf(result: unknown): string {
  const record = asObject(result);
  if (record) {
    const details = asObject(record.details);
    const error = asObject(details?.error) ?? asObject(record.error);
    if (error) {
      const code = asString(error.code) ?? "";
      const message = asString(error.message) ?? "";
      if (message) return code ? `${code}: ${message}` : message;
      if (code) return code;
    }
    const text = contentTextOf(record);
    if (text) {
      const first = text.split("\n")[0].replace(/^ERROR\s+/i, "").trim();
      if (first) return truncateChars(first, 160);
    }
  }
  const unwrapped = unwrapToolResult(result);
  const body = asObject(unwrapped);
  if (body) {
    const code = asString(body.code);
    const message = asString(body.message);
    if (message) return code ? `${code}: ${message}` : message;
    if (code) return code;
  }
  if (typeof unwrapped === "string") {
    return truncateChars(unwrapped.split("\n")[0].replace(/^ERROR\s+/i, ""), 160);
  }
  return "工具执行失败";
}

const QUESTION_KIND_LABEL: Record<string, string> = {
  scope: "范围",
  ambiguity: "歧义",
  evidence_gap: "证据缺口",
  preference: "偏好",
  conflict: "冲突",
};

function compactJson(value: unknown, max = 90): string {
  let text: string;
  try {
    text = JSON.stringify(value);
  } catch {
    text = String(value);
  }
  if (typeof text !== "string") text = String(value);
  return truncateChars(text, max);
}

function collectColumns(value: unknown, limit = 3): string {
  const columns = asArray(value)
    .map((item) => (typeof item === "string" ? item : null))
    .filter((item): item is string => Boolean(item));
  if (!columns.length) return "";
  const shown = columns.slice(0, limit).join(", ");
  return columns.length > limit ? `${shown} +${columns.length - limit}` : shown;
}

function unwrapArgs(rawArgs: unknown): Record<string, unknown> {
  const parsed = parseMaybeJson(rawArgs);
  return asObject(parsed) ?? {};
}

/** One-line argument summary used by collapsed tool cards. */
export function summarizeArgs(toolName: string, rawArgs: unknown): string {
  const args = unwrapArgs(rawArgs);
  if (toolName === "inspect") {
    const columns = Array.isArray(args.columns) ? collectColumns(args.columns, 3) : "";
    return columns ? `列 ${columns}` : "全列";
  }
  if (toolName === "profile") {
    const parts: string[] = [];
    if (typeof args.column === "string") parts.push(`列 ${truncateChars(args.column, 24)}`);
    const keys = collectColumns(args.keys, 3);
    if (keys) parts.push(`键 ${keys}`);
    if (typeof args.date_column === "string") parts.push(`日期 ${truncateChars(args.date_column, 24)}`);
    if (typeof args.category_column === "string") parts.push(`类别 ${truncateChars(args.category_column, 24)}`);
    if (Array.isArray(args.sentinels) && args.sentinels.length) parts.push(`哨兵 ${args.sentinels.length} 个`);
    return parts.length ? parts.join(" · ") : "基础统计";
  }
  if (toolName === "detect") {
    return typeof args.k === "number" ? `全表扫描 · k=${args.k}` : "全表扫描";
  }
  if (toolName === "propose_plan") {
    const plan = asObject(args.plan) ?? args;
    const steps = asArray(plan.steps);
    const ops = [...new Set(
      steps
        .map((step) => asString(asObject(step)?.op))
        .filter((item): item is string => Boolean(item)),
    )];
    const columns: string[] = [];
    for (const step of steps) {
      const column = asString(asObject(step)?.column);
      if (column) columns.push(column);
    }
    const parts = [`${steps.length} 步`];
    if (ops.length) {
      parts.push(ops.slice(0, 3).join(" / ") + (ops.length > 3 ? ` +${ops.length - 3}` : ""));
    }
    const columnText = collectColumns(columns, 3);
    if (columnText) parts.push(`列 ${columnText}`);
    return parts.join(" · ");
  }
  if (toolName === "verify") {
    const assertions = asArray(args.assertions);
    const kinds = [...new Set(
      assertions
        .map((assertion) => asString(asObject(assertion)?.kind))
        .filter((item): item is string => Boolean(item)),
    )];
    const parts = [`${assertions.length} 条断言`];
    if (kinds.length) {
      parts.push(kinds.slice(0, 3).join(" / ") + (kinds.length > 3 ? ` +${kinds.length - 3}` : ""));
    }
    return parts.join(" · ");
  }
  if (toolName === "ask_user") {
    const kind = asString(args.kind) ?? "";
    const label = QUESTION_KIND_LABEL[kind] ?? kind;
    const question = asString(args.question) ?? "等待回答";
    return (label ? `${label} · ` : "") + truncateChars(question, 70);
  }
  return Object.keys(args).length ? compactJson(args, 90) : "";
}

function columnCountOf(value: unknown): number {
  if (Array.isArray(value)) return value.length;
  const body = asObject(value);
  return body ? Object.keys(body).length : 0;
}

/** One-line result summary used by collapsed tool cards. */
export function summarizeToolResult(toolName: string, rawResult: unknown, isError = false): string {
  if (isError) return errorSummaryOf(rawResult);
  const result = unwrapToolResult(rawResult);
  const body = asObject(result);
  if (toolName === "inspect") {
    if (!body) return typeof result === "string" ? truncateChars(result, 120) : "样本已返回";
    const sample = asArray(body.sample);
    const view = asObject(body.view);
    const columns = view ? asArray(view.columns) : asArray(body.columns);
    const parts = [`${sample.length} 行样本`];
    if (columns.length) parts.push(`${columns.length} 列`);
    return parts.join(" · ");
  }
  if (toolName === "profile") {
    if (!body) return "统计完成";
    const columnCount = columnCountOf(body.columns ?? body.stats);
    const evidence = body.evidence_ids ?? body.evidence;
    let evidenceCount = 0;
    if (Array.isArray(evidence)) evidenceCount = evidence.length;
    else {
      const evidenceRecord = asObject(evidence);
      if (evidenceRecord) {
        evidenceCount = Object.values(evidenceRecord).filter((item) => item !== null && item !== undefined).length;
      }
    }
    const parts: string[] = [];
    if (columnCount) parts.push(`${columnCount} 列统计`);
    if (evidenceCount) parts.push(`${evidenceCount} 项证据`);
    return parts.length ? parts.join(" · ") : "统计完成";
  }
  if (toolName === "detect") {
    if (!body) return "检测完成";
    const scope = asObject(body.detection_scope);
    const findings = typeof scope?.finding_count === "number" ? scope.finding_count : asArray(body.issues).length;
    const unresolved = typeof scope?.unresolved_finding_count === "number" ? scope.unresolved_finding_count : null;
    const parts = [`${findings} 项发现`];
    if (unresolved !== null) parts.push(`${unresolved} 项待处理`);
    return parts.join(" · ");
  }
  if (toolName === "verify") {
    if (!body) return "验证完成";
    const results = asArray(body.results);
    const total = results.length;
    const passed = results.filter((item) => {
      const record = asObject(item);
      return record ? record.ok === true || record.passed === true : false;
    }).length;
    const failed = Math.max(0, total - passed);
    if (!total && typeof body.ok === "boolean") return body.ok ? "通过" : "未通过";
    if (!total) return "验证完成";
    return `${passed}/${total} 通过${failed ? ` · ${failed} 项失败` : ""}`;
  }
  if (toolName === "propose_plan") {
    if (!body) return "计划已处理";
    const modelView = asObject(body.model_view);
    const risk = asString(body.risk) ?? asString(modelView?.risk) ?? "";
    const action = asObject(body.host_action);
    const decision = asString(action?.decision) ?? "";
    const committed = action?.committed === true;
    const riskText = risk ? `风险 ${risk}` : "";
    if (committed) {
      return "已提交";
    }
    if (decision === "rejected") return ["已拒绝", riskText].filter(Boolean).join(" · ");
    if (decision === "approved") return ["已批准", riskText].filter(Boolean).join(" · ");
    const summary = asString(body.summary) ?? asString(modelView?.summary) ?? "";
    return [riskText, truncateChars(summary, 90)].filter(Boolean).join(" · ") || "提案已返回";
  }
  if (toolName === "ask_user") {
    if (!body) return "已返回回答";
    const answer = asString(body.answer) ?? "（空）";
    const suffix = body.source === "default" ? "（保守回退）" : "";
    return "已记录：" + truncateChars(answer, 90) + suffix;
  }
  if (!body) return typeof result === "string" ? truncateChars(result, 120) : "完成";
  if (typeof body.ok === "boolean") return body.ok ? "ok" : "未通过";
  return compactJson(body, 100);
}

function detailLinesOf(value: unknown, maxLines = 18, maxChars = 3000): string[] {
  const parsed = parseMaybeJson(value);
  let text: string;
  if (typeof parsed === "string") {
    text = sanitizeDisplay(parsed);
  } else {
    try {
      text = sanitizeDisplay(JSON.stringify(parsed, null, 2) ?? String(parsed));
    } catch {
      text = sanitizeDisplay(String(parsed));
    }
  }
  if (text.length > maxChars) text = text.slice(0, maxChars) + "\n…（已截断，其余见事件日志）";
  const lines = text.split("\n");
  if (lines.length > maxLines) return [...lines.slice(0, maxLines), "…（其余见事件日志）"];
  return lines;
}

const PROMPT_START_MARKER = "\x1b]133;A\x07";

function fitWidth(line: string, width: number): string {
  const safeWidth = Math.max(0, Math.floor(width));
  if (safeWidth === 0) return "";
  if (visibleWidth(line) <= safeWidth) return line + " ".repeat(safeWidth - visibleWidth(line));
  return truncateToWidth(line, safeWidth, "…", true);
}

function trimBlankEdges(text: string): string {
  const lines = text.split("\n");
  while (lines.length && !lines[0].trim()) lines.shift();
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return lines.join("\n");
}

function wrapSanitized(text: string, width: number): string[] {
  const safeWidth = Math.max(1, Math.floor(width));
  const output: string[] = [];
  for (const line of text.split("\n")) {
    if (!line) {
      output.push("");
      continue;
    }
    const wrapped = wrapTextWithAnsi(line, safeWidth);
    if (wrapped.length) output.push(...wrapped);
    else output.push("");
  }
  return output;
}

function wrapStyled(text: string, width: number): string[] {
  const safeWidth = Math.max(1, Math.floor(width));
  const output: string[] = [];
  for (const line of text.split("\n")) {
    if (!line) {
      output.push("");
      continue;
    }
    const wrapped = wrapTextWithAnsi(line, safeWidth);
    if (wrapped.length) output.push(...wrapped);
    else output.push("");
  }
  return output;
}

function styleInlineCode(line: string, theme: TerminalTheme): string {
  let styled = line.replace(/`[^`\n]+`/g, (match) => theme.code(match));
  styled = styled.replace(/\*\*[^*\n]+\*\*/g, (match) => theme.bold(match));
  return styled;
}

function styleAssistantMarkdown(line: string, theme: TerminalTheme): string {
  let styled = line.replace(/`([^`\n]+)`/g, (_, content: string) => theme.code(content));
  styled = styled.replace(/\*\*([^*\n]+)\*\*/g, (_, content: string) => theme.bold(content));
  return styled;
}

function frameLines(inner: string[], width: number, color: (text: string) => string): string[] {
  if (width < 8) return inner.map((line) => fitWidth(line, width));
  const innerWidth = width - 4;
  const border = "─".repeat(Math.max(0, width - 2));
  const lines = [color(`╭${border}╮`)];
  for (const line of inner) {
    lines.push(color("│") + " " + fitWidth(line, innerWidth) + " " + color("│"));
  }
  lines.push(color(`╰${border}╯`));
  return lines;
}

function formatDuration(milliseconds: number): string {
  const safe = Math.max(0, milliseconds);
  if (safe < 1000) return `${Math.round(safe)}ms`;
  if (safe < 60000) return `${(safe / 1000).toFixed(1)}s`;
  const minutes = Math.floor(safe / 60000);
  const seconds = Math.floor((safe % 60000) / 1000);
  return `${minutes}m${seconds}s`;
}

function compactWorkspacePath(value: string, maxChars: number): string {
  const safe = sanitizeDisplay(value);
  if (safe.length <= maxChars) return safe;
  const parts = safe.split(/[\\/]+/).filter(Boolean);
  const separator = safe.includes("\\") ? "\\" : "/";
  const drive = safe.match(/^[A-Za-z]:/)?.[0] ?? (safe.startsWith("/") ? "" : "");
  if (parts.length >= 2) {
    const tail = parts.slice(-2).join(separator);
    const prefix = drive ? `${drive}${separator}…${separator}` : `…${separator}`;
    const compact = prefix + tail;
    if (compact.length <= maxChars) return compact;
  }
  return "…" + safe.slice(-Math.max(1, maxChars - 1));
}

interface ApprovalCardData {
  proposalId: string | null;
  risk: string | null;
  dataset: string | null;
  rows: string | null;
  columns: string | null;
  impact: string | null;
  percent: string | null;
  previewHash: string | null;
  writesTo: string | null;
  baseVersion: string | null;
  stepRows: string[];
  stepsOmitted: string | null;
  evidenceLegend: string | null;
  riskCode: string | null;
  riskLines: string[];
  miscLines: string[];
  changeTitle: string | null;
  changeRows: string[];
  changesOmitted: string | null;
  summaryLine: string | null;
  approveLine: string | null;
  approvePrefix: string | null;
  rejectLine: string | null;
  viewLine: string | null;
}

function parseApprovalCard(text: string): ApprovalCardData | null {
  const rawLines = text.split("\n");
  const headerIndex = rawLines.findIndex((line) => /^==+\s*数据质量变更审批/.test(line.trim()));
  if (headerIndex < 0) return null;
  const header = rawLines[headerIndex].trim();
  const headerMatch = header.match(
    /^==+\s*数据质量变更审批(?:\s+(prop_[A-Za-z0-9]+))?.*?(?:风险\s*(R[0-5]))?\s*=*$/,
  );
  const data: ApprovalCardData = {
    proposalId: headerMatch?.[1] ?? null,
    risk: headerMatch?.[2] ?? null,
    dataset: null,
    rows: null,
    columns: null,
    impact: null,
    percent: null,
    previewHash: null,
    writesTo: null,
    baseVersion: null,
    stepRows: [],
    stepsOmitted: null,
    evidenceLegend: null,
    riskCode: null,
    riskLines: [],
    miscLines: [],
    changeTitle: null,
    changeRows: [],
    changesOmitted: null,
    summaryLine: null,
    approveLine: null,
    approvePrefix: null,
    rejectLine: null,
    viewLine: null,
  };
  let section: "meta" | "steps" | "risk" | "extra" | "changes" | "footer" = "meta";
  for (const raw of rawLines.slice(headerIndex + 1)) {
    const line = raw.trim();
    if (!line || /^-{20,}$/.test(line)) continue;
    const leading = raw.length - raw.trimStart().length;
    if (/^数据集\s+/.test(line)) {
      const match = line.match(/^数据集\s+(\S+)\s+行\s+(\S+)\s+列\s+(\S+)/);
      if (match) {
        data.dataset = match[1];
        data.rows = match[2];
        data.columns = match[3];
      }
      continue;
    }
    if (/^影响\s+/.test(line)) {
      const match = line.match(/^影响\s+(\S+)\s+单元格\s+\(([^)]+)\)\s+preview_hash\s+([0-9a-f]+(?:…|\.\.\.)?)/);
      if (match) {
        data.impact = match[1];
        data.percent = match[2];
        data.previewHash = match[3];
      }
      continue;
    }
    if (/^写入\s+/.test(line)) {
      const match = line.match(/^写入\s+(\S+)\s+base_version\s+(\S+)/);
      if (match) {
        data.writesTo = match[1];
        data.baseVersion = match[2];
      }
      continue;
    }
    if (/^步骤\s+列\s+操作/.test(line)) {
      section = "steps";
      continue;
    }
    if (section === "steps") {
      if (/^\d+\s{2,}/.test(line)) {
        data.stepRows.push(line);
        continue;
      }
      if (/^… 另有/.test(line)) {
        data.stepsOmitted = line;
        continue;
      }
      if (/^证据标记：/.test(line)) {
        data.evidenceLegend = line;
        section = "meta";
        continue;
      }
    }
    if (section === "meta" && data.evidenceLegend && leading >= 4) {
      data.evidenceLegend += "\n" + line;
      continue;
    }
    if (/^风险\s{2,}/.test(line)) {
      const match = line.match(/^风险\s{2,}(.+)$/);
      if (match) data.riskCode = match[1].trim();
      section = "risk";
      continue;
    }
    if (section === "risk") {
      if (leading >= 4 || /^… 另有/.test(line)) {
        data.riskLines.push(line);
        continue;
      }
      if (!/^变换清单\s/.test(line)) section = "extra";
    }
    if (/^变换清单\s/.test(line)) {
      section = "changes";
      data.changeTitle = line;
      continue;
    }
    if (section === "changes") {
      if (line.includes("  →  ")) {
        data.changeRows.push(line);
        continue;
      }
      if (/^… 另有/.test(line)) {
        data.changesOmitted = line;
        continue;
      }
    }
    if (/^卡片摘要\s/.test(line)) {
      data.summaryLine = line;
      section = "footer";
      continue;
    }
    if (/^批准：/.test(line)) {
      data.approveLine = line;
      const match = line.match(/本次\s+([0-9a-f]{6})/i);
      if (match) data.approvePrefix = match[1];
      section = "footer";
      continue;
    }
    if (/^拒绝：/.test(line)) {
      data.rejectLine = line;
      section = "footer";
      continue;
    }
    if (/^查看：/.test(line)) {
      data.viewLine = line;
      section = "footer";
      continue;
    }
    if (section !== "footer") data.miscLines.push(line);
  }
  if (!data.approvePrefix && data.previewHash) {
    const match = data.previewHash.match(/^[0-9a-f]{6}/i);
    if (match) data.approvePrefix = match[0];
  }
  const known = Boolean(
    data.proposalId || data.dataset || data.impact || data.stepRows.length ||
    data.riskCode || data.changeRows.length || data.risk,
  );
  return known ? data : null;
}

type TranscriptBlock =
  | { kind: "banner"; info: BannerInfo }
  | { kind: "user"; text: string }
  | { kind: "assistant"; text: string; streaming: boolean }
  | { kind: "input"; label: string; text: string }
  | {
      kind: "tool";
      id: string | null;
      name: string;
      argsSummary: string;
      argsDetail: string[];
      resultSummary: string;
      resultDetail: string[];
      status: "running" | "ok" | "error";
      startedAt: number;
      endedAt: number | null;
      waitingForApproval: boolean;
      approvalWaitMs: number;
      approvalWaitStartedAt: number | null;
    }
  | { kind: "card"; cardKind: CardKind; text: string }
  | { kind: "notice"; level: NoticeLevel; text: string };

export interface TranscriptDocumentOptions {
  theme?: TerminalTheme;
  showToolDetails?: boolean;
}

/**
 * Bounded-width transcript model used by the alternate-screen viewport.
 * It has no dependency on process globals, so tests and previews can render it
 * directly at any width.
 */
export class TranscriptDocument {
  readonly theme: TerminalTheme;
  #blocks: TranscriptBlock[] = [];
  #showDetails: boolean;
  #version = 0;
  #cacheVersion = -1;
  #cacheWidth = -1;
  #cachedLines: string[] | null = null;

  constructor(options: TranscriptDocumentOptions = {}) {
    this.theme = options.theme ?? createTerminalTheme(true);
    this.#showDetails = Boolean(options.showToolDetails);
  }

  get toolDetailsExpanded(): boolean {
    return this.#showDetails;
  }

  get blockCount(): number {
    return this.#blocks.length;
  }

  invalidate(): void {
    this.#version += 1;
  }

  setToolDetails(show: boolean): void {
    if (this.#showDetails === show) return;
    this.#showDetails = show;
    this.invalidate();
  }

  toggleToolDetails(): boolean {
    this.setToolDetails(!this.#showDetails);
    return this.#showDetails;
  }

  #finishApprovalWait(timestamp = Date.now()): void {
    for (let index = this.#blocks.length - 1; index >= 0; index -= 1) {
      const block = this.#blocks[index];
      if (block.kind !== "tool") continue;
      if (block.waitingForApproval && block.approvalWaitStartedAt !== null) {
        block.approvalWaitMs += Math.max(0, timestamp - block.approvalWaitStartedAt);
        block.approvalWaitStartedAt = null;
        block.waitingForApproval = false;
      }
      if (block.status === "running") break;
    }
  }

  #finishAssistant(): void {
    const last = this.#blocks[this.#blocks.length - 1];
    if (last?.kind === "assistant" && last.streaming) last.streaming = false;
  }

  addBanner(info: BannerInfo): void {
    this.#blocks.push({ kind: "banner", info });
    this.invalidate();
  }

  addUser(text: string): void {
    this.#finishAssistant();
    this.#blocks.push({ kind: "user", text });
    this.invalidate();
  }

  addInput(label: string, text: string): void {
    this.#finishAssistant();
    if (/审批/.test(label)) this.#finishApprovalWait();
    this.#blocks.push({ kind: "input", label, text });
    this.invalidate();
  }

  addCard(cardKind: CardKind, text: string): void {
    this.#finishAssistant();
    if (cardKind === "approval" || cardKind === "fallback") {
      this.#finishApprovalWait();
      for (let index = this.#blocks.length - 1; index >= 0; index -= 1) {
        const block = this.#blocks[index];
        if (block.kind !== "tool") continue;
        if (block.status === "running" && block.name === "propose_plan") {
          block.waitingForApproval = true;
          block.approvalWaitStartedAt = Date.now();
        }
        break;
      }
    }
    this.#blocks.push({ kind: "card", cardKind, text });
    this.invalidate();
  }

  addNotice(text: string, level: NoticeLevel = "info"): void {
    const clean = text.trim();
    if (!clean) return;
    if (clean === "已批准；宿主将用完整 preview_hash 提交。") return;
    this.#finishAssistant();
    this.#blocks.push({ kind: "notice", level, text });
    this.invalidate();
  }

  assistantDelta(delta: string): void {
    if (!delta) return;
    const last = this.#blocks[this.#blocks.length - 1];
    if (last?.kind === "assistant" && last.streaming) {
      last.text += delta;
    } else {
      this.#blocks.push({ kind: "assistant", text: delta, streaming: true });
    }
    this.invalidate();
  }

  assistantEnd(): void {
    this.#finishAssistant();
    this.invalidate();
  }

  toolStart(info: ToolStartInfo): void {
    this.#finishAssistant();
    this.#blocks.push({
      kind: "tool",
      id: info.id,
      name: info.name,
      argsSummary: summarizeArgs(info.name, info.args),
      argsDetail: detailLinesOf(info.args),
      resultSummary: "",
      resultDetail: [],
      status: "running",
      startedAt: Date.now(),
      endedAt: null,
      waitingForApproval: false,
      approvalWaitMs: 0,
      approvalWaitStartedAt: null,
    });
    this.invalidate();
  }

  toolEnd(info: ToolEndInfo): void {
    let match: Extract<TranscriptBlock, { kind: "tool" }> | null = null;
    for (let index = this.#blocks.length - 1; index >= 0; index -= 1) {
      const block = this.#blocks[index];
      if (block.kind !== "tool" || block.status !== "running") continue;
      if (info.id && block.id === info.id) {
        match = block;
        break;
      }
      if (!match && block.name === info.name) match = block;
    }
    const resultSummary = summarizeToolResult(info.name, info.result, info.isError);
    const resultDetail = detailLinesOf(unwrapToolResult(info.result));
    const now = Date.now();
    if (match) {
      if (match.approvalWaitStartedAt !== null) {
        match.approvalWaitMs += Math.max(0, now - match.approvalWaitStartedAt);
        match.approvalWaitStartedAt = null;
      }
      match.status = info.isError ? "error" : "ok";
      match.resultSummary = resultSummary;
      match.resultDetail = resultDetail;
      match.endedAt = now;
      match.waitingForApproval = false;
    } else {
      this.#blocks.push({
        kind: "tool",
        id: info.id,
        name: info.name,
        argsSummary: "",
        argsDetail: [],
        resultSummary,
        resultDetail,
        status: info.isError ? "error" : "ok",
        startedAt: now,
        endedAt: now,
        waitingForApproval: false,
        approvalWaitMs: 0,
        approvalWaitStartedAt: null,
      });
    }
    this.invalidate();
  }

  turnSettled(aborted: boolean): void {
    this.#finishAssistant();
    if (aborted) this.addNotice("本轮已中止", "warning");
    else this.invalidate();
  }

  render(width: number): string[] {
    const safeWidth = Math.max(1, Math.floor(width || 80));
    if (this.#cachedLines && this.#cacheVersion === this.#version && this.#cacheWidth === safeWidth) {
      return [...this.#cachedLines];
    }
    const lines: string[] = [];
    for (let index = 0; index < this.#blocks.length; index += 1) {
      if (index > 0) lines.push("");
      lines.push(...this.#renderBlock(this.#blocks[index], safeWidth));
    }
    const rendered = lines.map((line) => fitWidth(line, safeWidth));
    this.#cacheVersion = this.#version;
    this.#cacheWidth = safeWidth;
    this.#cachedLines = rendered;
    return [...rendered];
  }

  #renderBlock(block: TranscriptBlock, width: number): string[] {
    if (block.kind === "banner") return this.#renderBanner(block.info, width);
    if (block.kind === "user") return this.#renderUser(block.text, width);
    if (block.kind === "assistant") return this.#renderAssistant(block, width);
    if (block.kind === "input") return this.#renderInput(block.label, block.text, width);
    if (block.kind === "tool") return this.#renderTool(block, width);
    if (block.kind === "card") return this.#renderCard(block.cardKind, block.text, width);
    return this.#renderNotice(block.level, block.text, width);
  }

  #renderBanner(info: BannerInfo, width: number): string[] {
    const t = this.theme;
    const innerWidth = Math.max(1, width - 4);
    const title = t.brand("◆ DQ AGENT") + t.dim(" · ") + t.title("数据质量智能体");
    const modeLine = t.dim("模式 ") + sanitizeDisplay(info.mode) +
      t.dim(" · 模型 ") + sanitizeDisplay(info.model);
    const workspaceLine = t.dim("工作区 ") + compactWorkspacePath(info.workspace, 52) +
      t.dim(" · HEAD ") + sanitizeDisplay(shortVersion(info.head, 14) || "?");
    const inner: string[] = [];
    for (const line of [title, modeLine, workspaceLine]) {
      inner.push(...wrapStyled(line, innerWidth));
    }
    return frameLines(inner, width, (text) => t.border(text));
  }

  #renderUser(text: string, width: number): string[] {
    const t = this.theme;
    const safe = sanitizeDisplay(text || "（空）");
    const innerWidth = Math.max(1, width - 2);
    const body: string[] = [];
    for (const rawLine of safe.split("\n")) {
      body.push(...wrapStyled(t.bold(rawLine), innerWidth));
    }
    const output = body.map((line, index) =>
      index === 0 ? t.accentBold("❯ ") + line : "  " + line);
    if (output.length) output[0] = PROMPT_START_MARKER + output[0];
    return output.map((line) => fitWidth(line, width));
  }

  #renderAssistant(
    block: Extract<TranscriptBlock, { kind: "assistant" }>,
    width: number,
  ): string[] {
    const t = this.theme;
    const innerWidth = Math.max(1, width - 2);
    const output = [t.brand("◆ dq") + t.dim("  助手")];
    const safe = sanitizeDisplay(block.text);
    const styledLines: string[] = [];
    let inFence = false;
    for (const rawLine of safe.split("\n")) {
      const trimmed = rawLine.trimStart();
      if (trimmed.startsWith("```")) {
        const opening = !inFence;
        inFence = !inFence;
        styledLines.push(t.dim(opening ? "┌ 代码" : "└"));
        continue;
      }
      if (inFence) {
        styledLines.push(t.code(rawLine));
        continue;
      }
      if (/^#{1,6}\s/.test(trimmed)) {
        styledLines.push(t.title(rawLine.replace(/^(\s*)#{1,6}\s+/, "$1")));
        continue;
      }
      let line = rawLine;
      const bullet = line.match(/^(\s*)([-*+]|\d+\.)(\s+)/);
      if (bullet) {
        line = bullet[1] + t.accentBold(bullet[2]) + bullet[3] + line.slice(bullet[0].length);
      }
      styledLines.push(styleAssistantMarkdown(line, t));
    }
    const lastStyled = styledLines.length - 1;
    for (let lineIndex = 0; lineIndex < styledLines.length; lineIndex += 1) {
      const wrapped = wrapStyled(styledLines[lineIndex], innerWidth);
      if (!wrapped.length) {
        output.push("  " + " ".repeat(innerWidth));
        continue;
      }
      for (let partIndex = 0; partIndex < wrapped.length; partIndex += 1) {
        let line = "  " + wrapped[partIndex];
        if (
          block.streaming && lineIndex === lastStyled &&
          partIndex === wrapped.length - 1 && visibleWidth(line) < width
        ) {
          line += t.accent("▌");
        }
        output.push(line);
      }
    }
    return output.map((line) => fitWidth(line, width));
  }

  #renderInput(label: string, text: string, width: number): string[] {
    const t = this.theme;
    const prefix = t.dim("↳ ") + t.info(sanitizeDisplay(label)) + t.dim("  ");
    const prefixWidth = visibleWidth(prefix);
    const bodyWidth = Math.max(1, width - prefixWidth);
    const hasValue = text.length > 0;
    const safe = sanitizeDisplay(hasValue ? text : "（空）");
    const styled = hasValue ? t.accent(safe) : t.dim(safe);
    const body = wrapStyled(styled, bodyWidth);
    const output = body.map((line, index) =>
      index === 0 ? prefix + line : " ".repeat(prefixWidth) + line);
    return output.map((line) => fitWidth(line, width));
  }

  #trimDetail(lines: string[]): string[] {
    const cleaned = trimBlankEdges(lines.join("\n"));
    return cleaned ? cleaned.split("\n") : [];
  }

  #renderTool(block: Extract<TranscriptBlock, { kind: "tool" }>, width: number): string[] {
    const t = this.theme;
    const marker = t.dim(this.#showDetails ? "▾" : "▸");
    const icon = block.status === "running"
      ? t.warning("◌")
      : block.status === "error"
        ? t.error("✗")
        : t.success("✓");
    const name = sanitizeDisplay(block.name);
    const argsSummary = sanitizeDisplay(block.argsSummary);
    const resultSummary = sanitizeDisplay(block.resultSummary);
    let header = `${marker} ${icon} ${t.toolName(name)}`;
    if (argsSummary) header += ` ${t.dim("·")} ${t.toolSummary(argsSummary)}`;
    if (block.status === "running") {
      header += ` ${t.dim("→")} ${t.warning(block.waitingForApproval ? "等待审批…" : "运行中…")}`;
    } else if (resultSummary) {
      header += ` ${t.dim("→")} ${
        block.status === "error" ? t.error(resultSummary) : t.toolSummary(resultSummary)
      }`;
    }
    if (block.endedAt !== null) {
      const elapsed = Math.max(0, block.endedAt - block.startedAt - block.approvalWaitMs);
      header += ` ${t.dim("· " + formatDuration(elapsed))}`;
    }
    const output = [fitWidth(header, width)];
    if (!this.#showDetails) return output;

    const detailWidth = Math.max(1, width - 4);
    const maxDetailLines = 28;
    let detailCount = 0;
    const addSection = (label: string, lines: string[]): void => {
      const cleaned = this.#trimDetail(lines);
      if (!cleaned.length || detailCount >= maxDetailLines) return;
      output.push(fitWidth("  " + t.dim("├ " + label), width));
      for (const rawLine of cleaned) {
        const wrapped = wrapStyled(t.toolDetail(rawLine), detailWidth);
        for (const line of wrapped) {
          if (detailCount >= maxDetailLines) {
            output.push(fitWidth("  " + t.dim("└ …（其余见事件日志）"), width));
            return;
          }
          output.push(fitWidth("  " + t.dim("│ ") + line, width));
          detailCount += 1;
        }
      }
    };
    addSection("参数", block.argsDetail);
    addSection("结果", block.resultDetail);
    return output;
  }

  #renderNotice(level: NoticeLevel, text: string, width: number): string[] {
    const t = this.theme;
    const clean = trimBlankEdges(sanitizeDisplay(text));
    if (!clean) return [];
    const icon = level === "error"
      ? t.error("✗")
      : level === "warning"
        ? t.warning("!")
        : level === "success"
          ? t.success("✓")
          : t.info("ℹ");
    const innerWidth = Math.max(1, width - 2);
    const output: string[] = [];
    let first = true;
    for (const rawLine of clean.split("\n")) {
      if (!rawLine) {
        output.push("");
        continue;
      }
      const styled = level === "error"
        ? t.error(rawLine)
        : level === "warning"
          ? t.warning(rawLine)
          : level === "success"
            ? t.success(rawLine)
            : styleInlineCode(rawLine, t);
      for (const wrapped of wrapStyled(styled, innerWidth)) {
        if (first) {
          output.push(icon + " " + wrapped);
          first = false;
        } else {
          output.push("  " + wrapped);
        }
      }
    }
    return output.map((line) => fitWidth(line, width));
  }

  #styleApprovalHeader(
    kind: "approval" | "fallback",
    rawLine: string,
    riskLevel: string | undefined,
    innerWidth: number,
  ): string {
    const t = this.theme;
    const match = rawLine.match(
      /^=+\s*(数据质量变更审批|审批视图回退)(?:\s+(prop_[A-Za-z0-9]+))?.*?(?:风险\s*(?:等级[:：]?\s*)?(R[0-5]))?\s*=*$/,
    );
    if (!match) {
      const tone = kind === "approval" ? t.approval : t.fallback;
      return t.bold(tone(rawLine));
    }
    const label = sanitizeDisplay(match[1]);
    const proposalId = match[2] ? sanitizeDisplay(match[2]) : null;
    const level = match[3] ?? riskLevel;
    const tone = kind === "approval" ? t.approval : t.fallback;
    let left = tone(`◆ ${label}`);
    if (proposalId) left += t.dim("  ") + t.dim(proposalId);
    if (!level) return left;
    const right = t.risk(level, `风险 ${level}`);
    const gap = Math.max(2, innerWidth - visibleWidth(left) - visibleWidth(right));
    return left + " ".repeat(gap) + right;
  }

  #styleApprovalChangeLine(rawLine: string): string | null {
    const t = this.theme;
    const separator = "  →  ";
    const arrowIndex = rawLine.indexOf(separator);
    if (arrowIndex < 0) return null;
    let left = rawLine.slice(0, arrowIndex);
    let right = rawLine.slice(arrowIndex + separator.length);
    let quoteIndex = 0;
    left = left.replace(/"(?:[^"\\]|\\.)*"/g, (match) => {
      const styled = quoteIndex === 0 ? t.code(match) : t.old(match);
      quoteIndex += 1;
      return styled;
    });
    left = left.replace(/(^|\s)(r\d+)(?=\s)/, (_, space: string, row: string) => space + t.dim(row));
    right = right.replace(/"(?:[^"\\]|\\.)*"/g, (match) => t.new(match));
    right = right.replace(/<none>/g, (match) => t.dim(match));
    return left + t.dim(separator) + right;
  }

  #styleApprovalStepRow(row: string): string {
    const t = this.theme;
    const parts = row.split(/\s{2,}/).map((part) => part.trim()).filter(Boolean);
    if (parts.length >= 5) {
      const number = parts[0];
      const column = parts[1];
      const summary = parts.slice(2, parts.length - 2).join(" · ");
      const evidence = parts[parts.length - 2];
      const changed = parts[parts.length - 1];
      const evidenceText = evidence === "人工" ? t.warning(evidence) : evidence;
      return [
        "  " + t.dim(number),
        t.code(column),
        summary,
        t.dim("证据 ") + evidenceText,
        t.dim(changed + " 格"),
      ].join("  ");
    }
    return "  " + row;
  }

  #renderApprovalSummaryCard(card: ApprovalCardData, width: number): string[] {
    const t = this.theme;
    const innerWidth = width >= 8 ? width - 4 : width;
    const inner: string[] = [];
    const title = t.accent("◆ 数据质量变更审批");
    const risk = card.risk ? t.risk(card.risk, `风险 ${card.risk}`) : "";
    if (risk) {
      const gap = Math.max(2, innerWidth - visibleWidth(title) - visibleWidth(risk));
      inner.push(title + " ".repeat(gap) + risk);
    } else {
      inner.push(title);
    }
    if (card.dataset || card.rows || card.columns) {
      let line = "";
      if (card.dataset) line += t.dim("数据集 ") + card.dataset;
      if (card.rows) line += (line ? "   " : "") + t.dim("行 ") + compactRange(card.rows);
      if (card.columns) line += (line ? "   " : "") + t.dim("列 ") + compactRange(card.columns);
      inner.push(line);
    }
    if (card.impact || card.previewHash) {
      const parts: string[] = [];
      if (card.impact) {
        parts.push(t.dim("影响 ") + card.impact + t.dim(` 单元格 (${card.percent ?? "?"})`));
      }
      if (card.previewHash) {
        parts.push(t.code("preview_hash") + " " + t.accent(card.previewHash));
      }
      inner.push(parts.join("   "));
    }
    if (card.writesTo) inner.push(t.dim("写入 ") + card.writesTo);
    if (card.stepRows.length) {
      inner.push(t.border("─".repeat(innerWidth)));
      inner.push(t.dim("步骤"));
      for (const row of card.stepRows.slice(0, 3)) {
        for (const wrapped of wrapStyled(this.#styleApprovalStepRow(row), innerWidth)) inner.push(wrapped);
      }
      if (card.stepRows.length > 3) {
        inner.push(t.dim(`  … 另有 ${card.stepRows.length - 3} 步（Ctrl+O 查看全部）`));
      }
      if (card.stepsOmitted) inner.push(t.dim("  " + card.stepsOmitted));
    }
    if (card.riskCode || card.riskLines.length) {
      inner.push(t.border("─".repeat(innerWidth)));
      if (card.riskCode) {
        inner.push(t.dim("风险  ") + t.toolSummary(card.riskCode));
      }
      for (const line of card.riskLines) {
        const styled = /^…/.test(line) ? t.dim(line) : t.toolSummary(line);
        for (const wrapped of wrapStyled("  " + styled, innerWidth)) inner.push(wrapped);
      }
    }
    for (const line of card.miscLines) {
      const styled = /^(结构|残差|假设与限制|做不到)/.test(line) ? t.dim(line) : t.toolSummary(line);
      for (const wrapped of wrapStyled(styled, innerWidth)) inner.push(wrapped);
    }
    if (card.changeTitle || card.changeRows.length) {
      inner.push(t.border("─".repeat(innerWidth)));
      if (card.changeTitle) inner.push(t.dim(card.changeTitle));
      for (const row of card.changeRows.slice(0, 3)) {
        const styled = this.#styleApprovalChangeLine(row) ?? styleInlineCode(row, t);
        for (const wrapped of wrapStyled("  " + styled, innerWidth)) inner.push(wrapped);
      }
      if (card.changeRows.length > 3) {
        inner.push(t.dim(`  … 另有 ${card.changeRows.length - 3} 条变更样本（Ctrl+O 查看全部）`));
      }
      if (card.changesOmitted) inner.push(t.dim("  " + card.changesOmitted));
    }
    inner.push(t.border("─".repeat(innerWidth)));
    if (card.approvePrefix) {
      const action = t.dim("批准：输入 preview_hash 前 6 位（本次 ") +
        t.accent(card.approvePrefix) +
        t.dim("）  ·  n 拒绝  ·  ? 命令");
      for (const wrapped of wrapStyled(action, innerWidth)) inner.push(wrapped);
    } else if (card.approveLine) {
      for (const wrapped of wrapStyled(
        this.#styleCardLine("approval", card.approveLine, card.risk ?? undefined, innerWidth),
        innerWidth,
      )) inner.push(wrapped);
    }
    return frameLines(inner, width, (text) => t.border(text));
  }

  #styleCardLine(kind: CardKind, rawLine: string, riskLevel: string | undefined, innerWidth: number): string {
    const t = this.theme;
    let line = styleInlineCode(rawLine, t);
    if (kind === "approval" || kind === "fallback") {
      if (/^数据集\s/.test(rawLine) || /^影响\s/.test(rawLine) || /^写入\s/.test(rawLine)) {
        line = rawLine.replace(/^(数据集|影响|写入)\s/, (match) => t.dim(match));
        line = line.replace(/(\s{2,})(行|列)(\s+)/g, (_, gap: string, key: string, after: string) =>
          gap + t.dim(key) + after);
        line = line.replace(/(preview_hash\s+)([0-9a-f]+…)/i, (_, label: string, value: string) =>
          t.code(label.trim()) + " " + t.accent(value));
        line = line.replace(/(base_version\s+)(v_[0-9a-f]+)/, (_, label: string, value: string) =>
          t.dim(label) + t.code(value));
        return line;
      }
      if (/^步骤\s+列\s+操作/.test(rawLine)) return t.dim(rawLine);
      if (/^风险\s{2,}/.test(rawLine)) {
        const match = rawLine.match(/^(风险)(\s{2,})(.*)$/);
        if (match) {
          const reason = riskLevel ? t.risk(riskLevel, match[3]) : t.error(match[3]);
          return t.dim(match[1]) + match[2] + reason;
        }
      }
      if (/^变换清单\s/.test(rawLine)) {
        return rawLine.replace(/^(变换清单)(\s+)(\S+)/, (_, label: string, gap: string, count: string) =>
          t.dim(label) + gap + t.dim(count));
      }
      if (/^卡片摘要\s/.test(rawLine)) {
        return rawLine.replace(
          /^(卡片摘要)(\s+)([0-9a-f]{12})(.*)$/,
          (_, label: string, gap: string, hash: string, tail: string) =>
            t.dim(label) + gap + t.code(hash) + t.dim(tail),
        );
      }
      if (/^批准：/.test(rawLine)) {
        line = t.success("批准：") + rawLine.slice("批准：".length);
        line = line.replace(/\bpreview_hash\b/g, (match) => t.code(match));
        line = line.replace(/（本次\s+([0-9a-f]{6})）/g, (_, prefix: string) =>
          t.dim("（本次 ") + t.accent(prefix) + t.dim("）"));
        return line;
      }
      if (/^(拒绝：|查看：)/.test(rawLine)) {
        const label = rawLine.startsWith("拒绝：") ? "拒绝：" : "查看：";
        let rest = rawLine.slice(label.length);
        rest = rest.replace(/\b(preview_hash|reject|n|s 1|r|h|d|\?)\b/g, (match) => t.accent(match));
        return t.dim(label) + rest;
      }
      if (/^证据标记：/.test(rawLine)) return t.dim(rawLine);
      const changeLine = this.#styleApprovalChangeLine(rawLine);
      if (changeLine) return changeLine;
      if (/^\d+\s{2,}/.test(rawLine)) {
        line = rawLine.replace(/"(?:[^"\\]|\\.)*"/g, (match) => t.code(match));
        line = line.replace(/(\s)(人工)(\s)/, (_, before: string, marker: string, after: string) =>
          before + t.warning(marker) + after);
        return line;
      }
      if (/^\s{6,}\S/.test(rawLine)) return t.toolDetail(rawLine);
      line = line.replace(/\b(R[0-5])\b/g, (match) => t.risk(riskLevel ?? match, match));
      line = line.replace(/preview_hash\s+[0-9a-f]{4,}(?:…|\.\.\.)?/gi, (match) => t.code(match));
      return line;
    }
    if (kind === "question") {
      if (/\[(主动|阻塞)澄清\]/.test(line)) line = t.questionBold(line);
      line = line.replace(/^(\s*)(\d+\.)/, (_, space: string, number: string) =>
        space + t.accentBold(number));
      line = line.replace(/（推荐）/g, (match) => t.success(match));
      line = line.replace(/\[写入需另行审批\]/g, (match) => t.dim(match));
      if (/^(理由|为什么问|注意|影响范围)/.test(line)) line = t.questionBold(line);
      return line;
    }
    if (kind === "help") {
      if (/：\s*$/.test(line) || /^(安全边界|会话内的人类命令|选项|用法)/.test(line)) {
        line = t.title(line);
      }
      line = line.replace(/^(\s+)(\/[^\s]+)/, (_, space: string, command: string) =>
        space + t.accentBold(command));
      return line;
    }
    if (kind === "status") {
      if (/^HEAD:/.test(line)) line = t.accentBold(line);
      else if (/^版本:/.test(line)) line = t.info(line);
      return line;
    }
    return line;
  }

  #renderCard(kind: CardKind, rawText: string, width: number): string[] {
    const t = this.theme;
    const clean = trimBlankEdges(sanitizeDisplay(rawText));
    if (!clean) return [];
    if (kind === "plain") {
      return wrapSanitized(clean, width).map((line) =>
        fitWidth(styleInlineCode(line, t), width));
    }
    const riskMatch = /\b(R[0-5])\b/.exec(clean);
    const cardWidth = Math.max(8, Math.min(width, 112));
    if (kind === "approval" && !this.#showDetails) {
      const parsed = parseApprovalCard(clean);
      if (parsed) return this.#renderApprovalSummaryCard(parsed, cardWidth);
    }
    const borderColor: (text: string) => string = (text) => t.border(text);
    const innerWidth = cardWidth >= 8 ? cardWidth - 4 : cardWidth;
    const styled: string[] = [];
    for (const rawLine of clean.split("\n")) {
      if (kind === "question" && /^数字=选择/.test(rawLine.trim())) continue;
      if ((kind === "approval" || kind === "fallback") && /^-{20,}$/.test(rawLine.trim())) {
        styled.push(t.border("─".repeat(innerWidth)));
        continue;
      }
      if ((kind === "approval" || kind === "fallback") && /^==+\s*(数据质量变更审批|审批视图回退)/.test(rawLine.trim())) {
        styled.push(...wrapStyled(
          this.#styleApprovalHeader(kind, rawLine.trim(), riskMatch?.[1], innerWidth),
          innerWidth,
        ));
        continue;
      }
      for (const wrappedLine of wrapSanitized(rawLine, innerWidth)) {
        styled.push(this.#styleCardLine(kind, wrappedLine, riskMatch?.[1], innerWidth));
      }
    }
    return frameLines(styled, cardWidth, borderColor);
  }
}
