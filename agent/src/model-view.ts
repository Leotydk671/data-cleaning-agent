import { sanitize } from "./approval-render.ts";

export interface ModelView {
  schema_version: 1;
  proposal_id: string;
  needs_approval: boolean;
  risk: {
    level: string;
    reason_codes: string[];
    reasons_omitted: number;
  };
  summary: string;
  card_sha12: string;
  target: {
    dataset_id: string;
    base_version: string;
  };
  impact: {
    rows_before: number | null;
    rows_after: number | null;
    columns_before: number | null;
    columns_after: number | null;
    cells_before: number | null;
    changed_cells: number | null;
    removed_rows: number | null;
    added_rows: number | null;
    removed_column_count: number | null;
    added_column_count: number | null;
  };
  flag_codes: string[];
  flag_count: number | null;
  flags_omitted: number;
  steps_total: number | null;
}

const PROPOSAL_ID = /^prop_[0-9a-f]{24}$/;
const CODE = /^[a-z][a-z0-9_]{0,63}$/;
const SHA12 = /^[0-9a-f]{12}$/;
const RISK_LEVELS = new Set(["R0", "R1", "R2", "R3", "R4", "R5", "UNKNOWN"]);
const MAX_CODES = 12;
const MAX_SUMMARY = 400;

type Count = { ok: true; value: number | null } | { ok: false };
type RequiredCount = { ok: true; value: number } | { ok: false };

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function optionalCount(value: unknown): Count {
  if (value === null || value === undefined) return { ok: true, value: null };
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) {
    return { ok: true, value };
  }
  return { ok: false };
}

function requiredCount(value: unknown): RequiredCount {
  const parsed = optionalCount(value);
  if (!parsed.ok || parsed.value === null) return { ok: false };
  return { ok: true, value: parsed.value };
}

function boundedText(value: unknown, limit: number): string | null {
  if (typeof value !== "string") return null;
  const clean = sanitize(value);
  return clean.length > 0 && clean.length <= limit ? clean : null;
}

function codeList(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.length > MAX_CODES) return null;
  const codes: string[] = [];
  for (const item of value) {
    if (typeof item !== "string" || !CODE.test(item)) return null;
    if (!codes.includes(item)) codes.push(item);
  }
  return codes;
}

export type ModelViewCheck =
  | { state: "missing" }
  | { state: "invalid" }
  | { state: "valid"; view: ModelView };

export interface ProposalTopLevel {
  proposal_id: string;
  needs_approval: boolean;
  risk: string;
  proposal_summary_sha256: string | undefined;
  dataset_id: string | undefined;
  base_version: string | undefined;
}

export function modelViewMatchesProposal(view: ModelView, top: ProposalTopLevel): boolean {
  return view.proposal_id === top.proposal_id
    && view.needs_approval === top.needs_approval
    && view.risk.level === top.risk
    && view.card_sha12 === (top.proposal_summary_sha256 ?? "").slice(0, 12)
    && view.target.dataset_id === top.dataset_id
    && view.target.base_version === top.base_version;
}

export function checkModelView(raw: unknown): ModelViewCheck {
  if (raw === undefined) return { state: "missing" };
  const view = parseModelView(raw);
  return view ? { state: "valid", view } : { state: "invalid" };
}

export function parseModelView(raw: unknown): ModelView | null {
  const body = record(raw);
  if (!body || body.schema_version !== 1) return null;

  const proposalId = boundedText(body.proposal_id, 120);
  if (!proposalId || !PROPOSAL_ID.test(proposalId) || typeof body.needs_approval !== "boolean") return null;

  const risk = record(body.risk);
  if (!risk) return null;
  const level = boundedText(risk.level, 16);
  if (!level || !RISK_LEVELS.has(level)) return null;
  const reasonCodes = codeList(risk.reason_codes);
  const reasonsOmitted = requiredCount(risk.reasons_omitted);
  if (!reasonCodes || !reasonsOmitted.ok) return null;

  const summary = boundedText(body.summary, MAX_SUMMARY);
  const cardSha12 = boundedText(body.card_sha12, 12);
  if (!summary || !cardSha12 || !SHA12.test(cardSha12)) return null;

  const target = record(body.target);
  if (!target) return null;
  const datasetId = boundedText(target.dataset_id, 120);
  const baseVersion = boundedText(target.base_version, 120);
  if (!datasetId || !baseVersion) return null;

  const impact = record(body.impact);
  if (!impact) return null;
  const impactFields = [
    "rows_before", "rows_after", "columns_before", "columns_after", "cells_before",
    "changed_cells", "removed_rows", "added_rows", "removed_column_count", "added_column_count",
  ] as const;
  const impactValues: Record<string, number | null> = {};
  for (const field of impactFields) {
    const parsed = optionalCount(impact[field]);
    if (!parsed.ok) return null;
    impactValues[field] = parsed.value;
  }

  const flagCodes = codeList(body.flag_codes);
  const flagCount = optionalCount(body.flag_count);
  const flagsOmitted = requiredCount(body.flags_omitted);
  const stepsTotal = optionalCount(body.steps_total);
  if (!flagCodes || !flagCount.ok || !flagsOmitted.ok || !stepsTotal.ok) return null;

  return {
    schema_version: 1,
    proposal_id: proposalId,
    needs_approval: body.needs_approval,
    risk: { level, reason_codes: reasonCodes, reasons_omitted: reasonsOmitted.value },
    summary,
    card_sha12: cardSha12,
    target: { dataset_id: datasetId, base_version: baseVersion },
    impact: {
      rows_before: impactValues.rows_before,
      rows_after: impactValues.rows_after,
      columns_before: impactValues.columns_before,
      columns_after: impactValues.columns_after,
      cells_before: impactValues.cells_before,
      changed_cells: impactValues.changed_cells,
      removed_rows: impactValues.removed_rows,
      added_rows: impactValues.added_rows,
      removed_column_count: impactValues.removed_column_count,
      added_column_count: impactValues.added_column_count,
    },
    flag_codes: flagCodes,
    flag_count: flagCount.value,
    flags_omitted: flagsOmitted.value,
    steps_total: stepsTotal.value,
  };
}
