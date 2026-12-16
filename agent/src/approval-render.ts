/**
 * Human-facing approval rendering and the CLI command state machine.
 *
 * This module does not calculate risk and does not decide whether a commit is
 * safe. It turns the core-generated approval_view into text and turns typed
 * commands into actions. The full preview hash is always sent to the Python
 * backend; the six-character prefix here only proves that the human saw it.
 */

import {
  DEFAULT_EVIDENCE_LABELS,
  EVIDENCE_STATUSES,
  describeEvidence,
  type EvidenceLabels,
  type EvidenceStatus,
} from "./approval-labels.ts";

export type { EvidenceStatus } from "./approval-labels.ts";

export type TypedValueType = "string" | "number" | "bool" | "datetime" | "null";

export interface TypedValue {
  type: TypedValueType;
  text: string | null;
  trunc: boolean;
}

export interface ApprovalView {
  schema_version: 1;
  proposal_id: string;
  preview_hash: string;
  proposal_summary_sha256: string;
  target: {
    kind: string;
    dataset_id: string;
    base_version: string;
    writes_to: string;
  };
  risk: {
    level: string;
    reasons: Array<{ code: string; message: string; step_id: string | null }>;
    reasons_omitted: number;
  };
  impact: {
    rows_before: number;
    rows_after: number;
    columns_before: number;
    columns_after: number;
    cells_before: number;
    changed_cells: number;
    removed_rows: number;
    added_rows: number;
    removed_columns: string[];
    removed_columns_omitted: number;
    added_columns: string[];
    added_columns_omitted: number;
    changed_cells_by_column: Array<{ column: string; count: number }>;
    changed_cells_by_column_omitted: number;
  };
  steps: Array<{
    step_id: string;
    column: string | null;
    op: string;
    summary: string;
    changed_cells: number;
    evidence_ids: string[];
    evidence_status: EvidenceStatus;
    evidence_kinds: string[];
    postcondition_ok?: boolean | null;
  }>;
  residual_total?: number;
  residuals?: Array<{
    column: string;
    type: string | null;
    residual_count: number;
    parse_rate: number;
    samples: string[];
  }>;
  steps_omitted: number;
  changes: {
    shown: Array<{
      step_id: string;
      row_id: number | null;
      column: string | null;
      before: TypedValue;
      after: TypedValue;
    }>;
    omitted: number;
  };
  warnings: Array<{ code: string; message: string; step_id: string | null }>;
  warnings_omitted: number;
  assumptions?: string[];
  assumptions_omitted?: number;
  semantic_commitments?: string[];
  semantic_commitments_omitted?: number;
  unexpressible?: { reason: string; detail: string } | null;
  diff_ref: { kind: string; run_id: string };
}

export interface ApprovalState {
  attempts: number;
}

export type ApprovalAction =
  | { kind: "approve" }
  | { kind: "reject"; reason: "user" }
  | { kind: "reject"; reason: "max_attempts" }
  | { kind: "export_diff" }
  | { kind: "show"; section: "help" | "risk" | "hash" }
  | { kind: "show"; section: "step"; index: number }
  | { kind: "invalid"; message: string };

export interface ApprovalTransition {
  state: ApprovalState;
  action: ApprovalAction;
}

const UNSAFE_CHARACTER = /[\u0000-\u001F\u007F-\u009F\u061C\u200B-\u200F\u2028-\u202E\u2060-\u2069\uFEFF]/;

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function integer(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function stringArray(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) return null;
  return value as string[];
}

function typedValue(value: unknown): TypedValue | null {
  const body = record(value);
  if (!body) return null;
  if (body.type === "null") return { type: "null", text: null, trunc: false };
  if (
    body.type !== "string" && body.type !== "number" &&
    body.type !== "bool" && body.type !== "datetime"
  ) return null;
  if (typeof body.text !== "string" || typeof body.trunc !== "boolean") return null;
  return { type: body.type, text: body.text, trunc: body.trunc };
}

function reasonArray(value: unknown): ApprovalView["risk"]["reasons"] | null {
  if (!Array.isArray(value)) return null;
  const rows: ApprovalView["risk"]["reasons"] = [];
  for (const item of value) {
    const body = record(item);
    if (!body || typeof body.code !== "string" || typeof body.message !== "string") return null;
    if (body.step_id !== null && typeof body.step_id !== "string") return null;
    rows.push({ code: body.code, message: body.message, step_id: body.step_id as string | null });
  }
  return rows;
}

/** Validate just enough structure to render safely; unknown schemas fall back. */
export function parseApprovalView(raw: unknown): ApprovalView | null {
  const body = record(raw);
  if (!body || body.schema_version !== 1) return null;
  const proposalId = text(body.proposal_id);
  const previewHash = text(body.preview_hash);
  const summaryHash = text(body.proposal_summary_sha256);
  const target = record(body.target);
  const risk = record(body.risk);
  const impact = record(body.impact);
  const diffRef = record(body.diff_ref);
  if (!proposalId || !previewHash || !summaryHash || !target || !risk || !impact || !diffRef) return null;

  const reasons = reasonArray(risk.reasons);
  const warnings = reasonArray(body.warnings);
  if (!reasons || !warnings || typeof risk.level !== "string") return null;
  const reasonsOmitted = integer(risk.reasons_omitted);
  const warningsOmitted = integer(body.warnings_omitted);
  if (reasonsOmitted === null || warningsOmitted === null) return null;

  const numericFields = [
    "rows_before", "rows_after", "columns_before", "columns_after", "cells_before",
    "changed_cells", "removed_rows", "added_rows", "removed_columns_omitted",
    "added_columns_omitted", "changed_cells_by_column_omitted",
  ] as const;
  const numbers: Record<string, number> = {};
  for (const key of numericFields) {
    const value = integer(impact[key]);
    if (value === null) return null;
    numbers[key] = value;
  }
  const removedColumns = stringArray(impact.removed_columns);
  const addedColumns = stringArray(impact.added_columns);
  if (!removedColumns || !addedColumns || !Array.isArray(impact.changed_cells_by_column)) return null;
  const byColumn: Array<{ column: string; count: number }> = [];
  for (const item of impact.changed_cells_by_column) {
    const row = record(item);
    const count = row ? integer(row.count) : null;
    if (!row || typeof row.column !== "string" || count === null) return null;
    byColumn.push({ column: row.column, count });
  }

  if (!Array.isArray(body.steps)) return null;
  const changesBody = record(body.changes);
  if (!changesBody || !Array.isArray(changesBody.shown)) return null;
  const changesOmitted = integer(changesBody.omitted);
  if (changesOmitted === null) return null;
  const steps: ApprovalView["steps"] = [];
  for (const item of body.steps) {
    const row = record(item);
    if (!row || typeof row.step_id !== "string" || typeof row.op !== "string" || typeof row.summary !== "string") return null;
    if (row.column !== null && typeof row.column !== "string") return null;
    const changed = integer(row.changed_cells);
    const evidence = stringArray(row.evidence_ids);
    if (changed === null || !evidence) return null;
    const evidenceStatus = row.evidence_status === undefined ? "unknown" : row.evidence_status;
    if (typeof evidenceStatus !== "string" || !EVIDENCE_STATUSES.includes(evidenceStatus as EvidenceStatus)) return null;
    const evidenceKinds = row.evidence_kinds === undefined ? [] : stringArray(row.evidence_kinds);
    if (!evidenceKinds) return null;
    steps.push({
      step_id: row.step_id,
      column: row.column as string | null,
      op: row.op,
      summary: row.summary,
      changed_cells: changed,
      evidence_ids: evidence,
      evidence_status: evidenceStatus as EvidenceStatus,
      evidence_kinds: evidenceKinds,
    });
  }
  const changes: ApprovalView["changes"] = { shown: [], omitted: changesOmitted };
  for (const item of changesBody.shown) {
    const row = record(item);
    if (!row || typeof row.step_id !== "string") return null;
    if (row.column !== null && typeof row.column !== "string") return null;
    if (row.row_id !== null && integer(row.row_id) === null) return null;
    const before = typedValue(row.before);
    const after = typedValue(row.after);
    if (!before || !after) return null;
    changes.shown.push({
      step_id: row.step_id,
      row_id: row.row_id as number | null,
      column: row.column as string | null,
      before,
      after,
    });
  }
  const stepsOmitted = integer(body.steps_omitted);
  if (stepsOmitted === null) return null;
  const assumptions = body.assumptions === undefined ? [] : stringArray(body.assumptions);
  if (!assumptions) return null;
  const commitments = body.semantic_commitments === undefined ? [] : stringArray(body.semantic_commitments);
  if (!commitments) return null;
  const commitmentsOmitted = body.semantic_commitments_omitted === undefined
    ? 0
    : integer(body.semantic_commitments_omitted);
  if (commitmentsOmitted === null) return null;
  const assumptionsOmitted = body.assumptions_omitted === undefined
    ? 0
    : integer(body.assumptions_omitted);
  if (assumptionsOmitted === null) return null;
  let unexpressible: ApprovalView["unexpressible"] = null;
  if (body.unexpressible !== undefined && body.unexpressible !== null) {
    const raw = record(body.unexpressible);
    if (!raw || typeof raw.reason !== "string" || typeof raw.detail !== "string") return null;
    unexpressible = { reason: raw.reason, detail: raw.detail };
  }
  if (typeof target.kind !== "string" || typeof target.dataset_id !== "string" ||
      typeof target.base_version !== "string" || typeof target.writes_to !== "string") return null;
  if (typeof diffRef.kind !== "string" || typeof diffRef.run_id !== "string") return null;
  let residuals: ApprovalView["residuals"] = [];
  if (body.residuals !== undefined) {
    const raw = body.residuals;
    if (!Array.isArray(raw)) return null;
    residuals = [];
    for (const item of raw) {
      const row = record(item);
      if (!row || typeof row.column !== "string") return null;
      const count = integer(row.residual_count);
      const rate = typeof row.parse_rate === "number" && Number.isFinite(row.parse_rate) ? row.parse_rate : 0;
      if (count === null) return null;
      residuals.push({
        column: row.column,
        type: typeof row.type === "string" ? row.type : null,
        residual_count: count,
        parse_rate: rate,
        samples: stringArray(row.samples) ?? [],
      });
    }
  }
  const residualTotal = body.residual_total === undefined ? 0 : integer(body.residual_total);
  if (residualTotal === null) return null;

  return {
    schema_version: 1,
    proposal_id: proposalId,
    preview_hash: previewHash,
    proposal_summary_sha256: summaryHash,
    target: {
      kind: target.kind,
      dataset_id: target.dataset_id,
      base_version: target.base_version,
      writes_to: target.writes_to,
    },
    risk: { level: risk.level, reasons, reasons_omitted: reasonsOmitted },
    impact: {
      rows_before: numbers.rows_before,
      rows_after: numbers.rows_after,
      columns_before: numbers.columns_before,
      columns_after: numbers.columns_after,
      cells_before: numbers.cells_before,
      changed_cells: numbers.changed_cells,
      removed_rows: numbers.removed_rows,
      added_rows: numbers.added_rows,
      removed_columns: removedColumns,
      removed_columns_omitted: numbers.removed_columns_omitted,
      added_columns: addedColumns,
      added_columns_omitted: numbers.added_columns_omitted,
      changed_cells_by_column: byColumn,
      changed_cells_by_column_omitted: numbers.changed_cells_by_column_omitted,
    },
    steps,
    steps_omitted: stepsOmitted,
    changes,
    warnings,
    warnings_omitted: warningsOmitted,
    assumptions,
    assumptions_omitted: assumptionsOmitted,
    semantic_commitments: commitments,
    semantic_commitments_omitted: commitmentsOmitted,
    unexpressible,
    ...(body.residual_total !== undefined || body.residuals !== undefined
      ? { residual_total: residualTotal, residuals }
      : {}),
    diff_ref: { kind: diffRef.kind, run_id: diffRef.run_id },
  };
}

/** Escape terminal controls, line separators and invisible direction/zero-width marks. */
export function sanitize(value: string): string {
  let output = "";
  for (const character of value) {
    const codepoint = character.codePointAt(0)!;
    if (UNSAFE_CHARACTER.test(character) || (codepoint >= 0xD800 && codepoint <= 0xDFFF)) {
      output += "\\u" + codepoint.toString(16).padStart(4, "0");
    } else {
      output += character;
    }
  }
  return output;
}

function codepointWidth(codepoint: number): number {
  if (codepoint === 0) return 0;
  if (
    (codepoint >= 0x0300 && codepoint <= 0x036F) ||
    (codepoint >= 0x1AB0 && codepoint <= 0x1AFF) ||
    (codepoint >= 0x1DC0 && codepoint <= 0x1DFF) ||
    (codepoint >= 0x20D0 && codepoint <= 0x20FF) ||
    (codepoint >= 0xFE00 && codepoint <= 0xFE0F) ||
    (codepoint >= 0xFE20 && codepoint <= 0xFE2F)
  ) return 0;
  if (
    (codepoint >= 0x1100 && codepoint <= 0x115F) ||
    (codepoint >= 0x2E80 && codepoint <= 0xA4CF) ||
    (codepoint >= 0xAC00 && codepoint <= 0xD7A3) ||
    (codepoint >= 0xF900 && codepoint <= 0xFAFF) ||
    (codepoint >= 0xFE10 && codepoint <= 0xFE19) ||
    (codepoint >= 0xFE30 && codepoint <= 0xFE6F) ||
    (codepoint >= 0xFF00 && codepoint <= 0xFF60) ||
    (codepoint >= 0xFFE0 && codepoint <= 0xFFE6) ||
    (codepoint >= 0x1F300 && codepoint <= 0x1FAFF) ||
    (codepoint >= 0x20000 && codepoint <= 0x3FFFD)
  ) return 2;
  return 1;
}

export function displayWidth(value: string): number {
  let width = 0;
  for (const character of value) width += codepointWidth(character.codePointAt(0)!);
  return width;
}

export function truncateDisplay(value: string, width: number): string {
  if (width <= 0) return "";
  if (displayWidth(value) <= width) return value;
  if (width === 1) return "…";
  let output = "";
  let used = 0;
  for (const character of value) {
    const next = codepointWidth(character.codePointAt(0)!);
    if (used + next > width - 1) break;
    output += character;
    used += next;
  }
  return output + "…";
}

function pad(value: string, width: number): string {
  const clipped = truncateDisplay(value, width);
  return clipped + " ".repeat(Math.max(0, width - displayWidth(clipped)));
}

function rule(width: number): string {
  return "-".repeat(Math.max(20, width));
}

function wrap(value: string, width: number, indent: string): string[] {
  const clean = sanitize(value);
  const output: string[] = [];
  let current = "";
  for (const character of clean) {
    if (displayWidth(current + character) > width) {
      if (current) output.push(indent + current);
      current = character;
    } else {
      current += character;
    }
  }
  if (current) output.push(indent + current);
  return output.length ? output : [indent];
}

function quoteTyped(value: TypedValue): string {
  if (value.type === "null") return "<null>";
  const rendered = sanitize(value.text ?? "");
  const suffix = value.trunc ? "…" : "";
  if (value.type === "string") return `"${rendered.replace(/"/g, '\\"')}"${suffix}`;
  return `<${value.type} ${rendered}>${suffix}`;
}

function dataLabel(value: string | null): string {
  return value === null ? "<none>" : `"${sanitize(value).replace(/"/g, '\\"')}"`;
}

function percent(changed: number, total: number): string {
  if (total <= 0) return "0%";
  const value = (changed / total) * 100;
  return `${value.toFixed(2).replace(/\.00$/, "").replace(/(\.\d)0$/, "$1")}%`;
}

function shortHash(hash: string): string {
  return sanitize(hash.slice(0, 6));
}

function evidenceMarker(status: EvidenceStatus, labels: EvidenceLabels): string {
  return labels[status].marker;
}

function evidenceDescription(step: ApprovalView["steps"][number], labels: EvidenceLabels): string {
  const kinds = step.evidence_kinds.map((item) => sanitize(item));
  const ids = step.evidence_ids.map((item) => sanitize(item));
  return describeEvidence(
    labels[step.evidence_status],
    kinds,
    ids,
  );
}

export function renderApprovalCard(
  view: ApprovalView,
  columns = 100,
  labels: EvidenceLabels = DEFAULT_EVIDENCE_LABELS,
): string {
  const width = Math.max(64, Math.min(120, columns));
  const impact = view.impact;
  const titleLeft = `== 数据质量变更审批  ${sanitize(view.proposal_id)} `;
  const titleRight = ` 风险 ${sanitize(view.risk.level)} ==`;
  const left = truncateDisplay(titleLeft, Math.max(12, width - displayWidth(titleRight) - 3));
  const header = left + "=".repeat(Math.max(2, width - displayWidth(left) - displayWidth(titleRight))) + titleRight;
  const lines: string[] = [header];
  lines.push(truncateDisplay(
    `数据集 ${sanitize(view.target.dataset_id)}   ` +
    `行 ${impact.rows_before}→${impact.rows_after}   ` +
    `列 ${impact.columns_before}→${impact.columns_after}`,
    width,
  ));
  lines.push(truncateDisplay(
    `影响 ${impact.changed_cells}/${impact.cells_before} 单元格 (${percent(impact.changed_cells, impact.cells_before)})` +
    `   preview_hash ${shortHash(view.preview_hash)}…（h 查看完整）`,
    width,
  ));
  lines.push(truncateDisplay(
    `写入 ${sanitize(view.target.writes_to)}   base_version ${sanitize(view.target.base_version)}`,
    width,
  ));
  lines.push(rule(width));

  const columnWidth = width >= 96 ? 22 : 16;
  const summaryWidth = width >= 96 ? 42 : 30;
  lines.push(`${pad("步骤", 6)}${pad("列", columnWidth)}${pad("操作", summaryWidth)}${pad("证据", 8)}改动`);
  view.steps.forEach((step, index) => {
    lines.push(
      pad(String(index + 1), 6) +
      pad(step.column === null ? "<none>" : dataLabel(step.column), columnWidth) +
      pad(sanitize(step.summary), summaryWidth) +
      pad(evidenceMarker(step.evidence_status, labels), 8) +
      String(step.changed_cells),
    );
  });
  if (view.steps_omitted > 0) lines.push(`… 另有 ${view.steps_omitted} 个步骤未展示`);
  if (view.steps.length) {
    lines.push(...wrap(
      `证据标记：${labels.required_present.marker}=已附证据未核实真伪；` +
      `${labels.required_missing.marker}=要求但缺失；` +
      `${labels.no_independent_evidence.marker}=人工指定值；` +
      `${labels.not_required.marker}=确定性变换`,
      width - 6,
      "      ",
    ));
  }
  lines.push(rule(width));

  const riskRows = view.risk.reasons.slice(0, 3);
  if (riskRows.length) {
    lines.push(`风险  ${sanitize(riskRows[0].code)}`);
    for (const reason of riskRows.slice(0, 1)) {
      lines.push(...wrap(reason.message, width - 6, "      "));
    }
    if (view.risk.reasons.length > 1 || view.risk.reasons_omitted > 0) {
      lines.push(`      另有 ${view.risk.reasons.length - 1 + view.risk.reasons_omitted} 条风险说明（r 查看）`);
    }
  } else {
    lines.push("风险  无额外风险说明");
  }
  if (impact.removed_rows || impact.added_rows || impact.removed_columns.length || impact.added_columns.length) {
    const structural = [
      impact.removed_rows ? `删除行 ${impact.removed_rows}` : "",
      impact.added_rows ? `新增行 ${impact.added_rows}` : "",
      impact.removed_columns.length ? `删除列 ${impact.removed_columns.length + impact.removed_columns_omitted}` : "",
      impact.added_columns.length ? `新增列 ${impact.added_columns.length + impact.added_columns_omitted}` : "",
    ].filter(Boolean).join("  ");
    lines.push(`结构  ${structural}`);
  }
  if ((view.residual_total ?? 0) > 0) {
    lines.push(rule(width));
    lines.push(`残差 ${view.residual_total} 个单元格仍无法按列合同读出（导出前必须显式豁免）`);
    for (const row of (view.residuals ?? []).slice(0, 5)) {
      const samples = row.samples.length ? `  例：${row.samples.map(sanitize).join("、")}` : "";
      lines.push(...wrap(
        `- ${dataLabel(row.column)}（${row.type ?? "?"}）残差 ${row.residual_count}，可解析率 ${(row.parse_rate * 100).toFixed(1)}%${samples}`,
        width - 2,
        "  ",
      ));
    }
  }
  const commitments = view.semantic_commitments ?? [];
  const assumptions = view.assumptions ?? [];
  const assumptionsOmitted = (view.semantic_commitments_omitted ?? 0) + (view.assumptions_omitted ?? 0);
  const unexpressible = view.unexpressible ?? null;
  if (commitments.length || assumptions.length || unexpressible) {
    lines.push(rule(width));
    lines.push("假设与限制（批准即确认）");
    for (const item of [...commitments, ...assumptions]) {
      lines.push(...wrap(`- ${item}`, width - 4, "  "));
    }
    if (assumptionsOmitted > 0) {
      lines.push(`  … 另有 ${assumptionsOmitted} 条假设未展示`);
    }
    if (unexpressible) {
      lines.push(...wrap(`做不到：${unexpressible.reason}`, width - 4, "  "));
      if (unexpressible.detail) {
        lines.push(...wrap(unexpressible.detail, width - 8, "      "));
      }
    }
  }
  lines.push(rule(width));

  lines.push(`变换清单 ${view.changes.shown.length}/${view.changes.shown.length + view.changes.omitted}`);
  if (!view.changes.shown.length) {
    lines.push("  没有可展示的逐步变更样本");
  }
  for (const change of view.changes.shown) {
    const row = change.row_id === null ? "-" : `r${change.row_id}`;
    const column = change.column === null ? "<none>" : dataLabel(change.column);
    const before = quoteTyped(change.before);
    const after = quoteTyped(change.after);
    const prefix = `  ${row}  ${column}  `;
    lines.push(truncateDisplay(`${prefix}${before}  →  ${after}`, width));
  }
  if (view.changes.omitted > 0) {
    lines.push(`  … 另有 ${view.changes.omitted} 个逐步变更事件；d 导出全部已校验 diff`);
  }
  lines.push(rule(width));
  lines.push(truncateDisplay(`卡片摘要 ${sanitize(view.proposal_summary_sha256).slice(0, 12)}（仅供核对，不是批准凭证）`, width));
  lines.push(truncateDisplay(`批准：输入上面 preview_hash 的前 6 位（本次 ${sanitize(view.preview_hash).slice(0, 6)}）`, width));
  lines.push(truncateDisplay("拒绝：输入 n 或 reject；帮助：输入 ?", width));
  lines.push(truncateDisplay("查看：s 1 看第 1 步；r 看风险；h 看完整哈希；d 导出 diff", width));
  return lines.join("\n") + "\n";
}

export function renderStepDetails(
  view: ApprovalView,
  index: number,
  labels: EvidenceLabels = DEFAULT_EVIDENCE_LABELS,
): string {
  const step = view.steps[index];
  if (!step) return `没有第 ${index + 1} 个步骤。\n`;
  const lines = [
    `步骤 ${index + 1}：${sanitize(step.step_id)}`,
    `列：${step.column === null ? "<none>" : dataLabel(step.column)}`,
    `操作：${sanitize(step.op)} ${sanitize(step.summary)}`,
    `改动单元格：${step.changed_cells}`,
    `证据：${evidenceDescription(step, labels)}`,
  ];
  const events = view.changes.shown.filter((change) => change.step_id === step.step_id);
  if (events.length) {
    lines.push("样本：");
    for (const change of events) {
      lines.push(
        `  ${change.row_id === null ? "-" : `r${change.row_id}`} ${change.column === null ? "<none>" : dataLabel(change.column)} ` +
        `${quoteTyped(change.before)} → ${quoteTyped(change.after)}`,
      );
    }
  }
  return lines.join("\n") + "\n";
}

export function renderRiskDetails(view: ApprovalView): string {
  const lines = [`风险等级：${sanitize(view.risk.level)}`];
  if (!view.risk.reasons.length) lines.push("没有额外风险说明。");
  view.risk.reasons.forEach((reason, index) => {
    lines.push(`${index + 1}. ${sanitize(reason.code)}${reason.step_id ? `（${sanitize(reason.step_id)}）` : ""}`);
    lines.push(`   ${sanitize(reason.message)}`);
  });
  if (view.risk.reasons_omitted) lines.push(`… 另有 ${view.risk.reasons_omitted} 条风险说明未展示。`);
  if (view.warnings.length && JSON.stringify(view.warnings) !== JSON.stringify(view.risk.reasons)) {
    lines.push("警告：");
    for (const warning of view.warnings) {
      lines.push(`- ${sanitize(warning.code)}：${sanitize(warning.message)}`);
    }
  }
  if (view.warnings_omitted) lines.push(`… 另有 ${view.warnings_omitted} 条警告未展示。`);
  return lines.join("\n") + "\n";
}

export function renderHelp(): string {
  return [
    "approve：输入 preview_hash 的前 6 位（大小写不敏感）",
    "n / reject / q：拒绝，数据不变",
    "d：由 Python 校验完整哈希后导出全部 diff 文件，并显示路径",
    "s 1：查看第 1 步详情（s 2 看第 2 步，以此类推）",
    "r：查看全部风险说明",
    "h：查看完整 preview_hash",
    "?：显示本帮助",
    "空行或未知命令不会批准，也不消耗重试次数。",
  ].join("\n") + "\n";
}

export function renderFullHash(view: ApprovalView): string {
  return `preview_hash ${sanitize(view.preview_hash)}\n`;
}

export function renderFallback(value: unknown, columns = 100): string {
  const width = Math.max(64, Math.min(120, columns));
  let json = "";
  try {
    json = JSON.stringify(value, null, 2) ?? String(value);
  } catch {
    json = String(value);
  }
  const lines = json.split("\n").slice(0, 80).map((line) => truncateDisplay(sanitize(line), width));
  if (json.split("\n").length > 80) lines.push("… [fallback truncated ]");
  return [
    "== 审批视图回退：approval_view 缺失或版本未知 ==",
    "以下为 dq_core 原始摘要；仍必须输入 preview_hash 前 6 位批准。",
    ...lines,
  ].join("\n") + "\n";
}

export function nextApprovalAction(
  input: string,
  state: ApprovalState,
  previewHash: string,
  stepCount: number,
): ApprovalTransition {
  const command = input.trim();
  const lower = command.toLowerCase();
  const prefix = previewHash.slice(0, 6).toLowerCase();
  if (lower === "n" || lower === "reject" || lower === "q") {
    return { state, action: { kind: "reject", reason: "user" } };
  }
  if (lower === "d") return { state, action: { kind: "export_diff" } };
  if (lower === "r") return { state, action: { kind: "show", section: "risk" } };
  if (lower === "h") return { state, action: { kind: "show", section: "hash" } };
  if (lower === "?") return { state, action: { kind: "show", section: "help" } };
  if (lower === "s") return { state, action: { kind: "invalid", message: "用法：s <步骤编号>" } };
  if (lower.startsWith("s ")) {
    const raw = command.slice(2).trim();
    if (/^\d+$/.test(raw)) {
      const index = Number(raw) - 1;
      if (index >= 0 && index < stepCount) {
        return { state, action: { kind: "show", section: "step", index } };
      }
      return { state, action: { kind: "invalid", message: `步骤编号必须在 1-${stepCount} 之间。` } };
    }
    return { state, action: { kind: "invalid", message: "用法：s <步骤编号>" } };
  }
  if (lower === prefix) {
    return { state, action: { kind: "approve" } };
  }
  if (/^[0-9a-f]+$/i.test(command)) {
    const attempts = state.attempts + 1;
    if (attempts >= 3) {
      return { state: { attempts }, action: { kind: "reject", reason: "max_attempts" } };
    }
    return {
      state: { attempts },
      action: { kind: "invalid", message: `哈希前缀不匹配；还可尝试 ${3 - attempts} 次。` },
    };
  }
  return {
    state,
    action: { kind: "invalid", message: "未批准。请输入 6 位哈希前缀，或输入 ? 查看命令。" },
  };
}
