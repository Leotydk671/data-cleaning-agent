/**
 * Human-facing wording for the evidence column and the step details.
 *
 * These strings are presentation only. They never change a proposal, an
 * evidence check or an approval decision. The defaults aim to avoid the
 * misleading reading "this step is backed by proof" when all that is known is
 * "the plan cited an evidence id that passed the kernel's integrity checks".
 *
 * A local override can be supplied as JSON. Unknown status keys are rejected
 * so a typo cannot silently fall back to the default text.
 */
import { readFileSync } from "node:fs";

export type EvidenceStatus =
  | "required_present"
  | "required_missing"
  | "not_required"
  | "no_independent_evidence"
  | "unknown";

export const EVIDENCE_STATUSES: EvidenceStatus[] = [
  "required_present",
  "required_missing",
  "not_required",
  "no_independent_evidence",
  "unknown",
];

export interface EvidenceLabel {
  /** Short marker used in the one-line table; clipped to 8 terminal cells. */
  marker: string;
  /** Longer explanation shown by `s <n>`. Supports {kinds} and {ids}. */
  description: string;
}

export type EvidenceLabels = Record<EvidenceStatus, EvidenceLabel>;

export const DEFAULT_EVIDENCE_LABELS: EvidenceLabels = {
  required_present: {
    marker: "已附",
    description: "已附证据（未核实真伪）；要求 {kinds}；引用 {ids}",
  },
  required_missing: {
    marker: "缺失!",
    description: "要求证据但缺失（{kinds}）；正常流程应拒绝提交",
  },
  not_required: {
    marker: "无需",
    description: "确定性变换，不要求外部证据",
  },
  no_independent_evidence: {
    marker: "人工",
    description: "人工指定值，无独立证据；必须由人判断",
  },
  unknown: {
    marker: "?",
    description: "未标注（旧版卡片）；原始 evidence_ids：{ids}",
  },
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function mergeEvidenceLabels(value: unknown, source = "配置"): EvidenceLabels {
  if (!isRecord(value)) {
    throw new Error(`审批标签配置（${source}）必须是 JSON 对象`);
  }
  const merged: EvidenceLabels = {
    required_present: { ...DEFAULT_EVIDENCE_LABELS.required_present },
    required_missing: { ...DEFAULT_EVIDENCE_LABELS.required_missing },
    not_required: { ...DEFAULT_EVIDENCE_LABELS.not_required },
    no_independent_evidence: { ...DEFAULT_EVIDENCE_LABELS.no_independent_evidence },
    unknown: { ...DEFAULT_EVIDENCE_LABELS.unknown },
  };
  for (const [key, entry] of Object.entries(value)) {
    if (!EVIDENCE_STATUSES.includes(key as EvidenceStatus)) {
      throw new Error(
        `审批标签配置（${source}）含未知状态 "${key}"；只允许 ${EVIDENCE_STATUSES.join(", ")}`,
      );
    }
    if (!isRecord(entry)) {
      throw new Error(`审批标签配置（${source}）的 "${key}" 必须是 { marker, description } 对象`);
    }
    const marker = entry.marker;
    const description = entry.description;
    if (typeof marker !== "string" || !marker.trim()) {
      throw new Error(`审批标签配置（${source}）的 "${key}.marker" 必须是非空字符串`);
    }
    if (typeof description !== "string" || !description.trim()) {
      throw new Error(`审批标签配置（${source}）的 "${key}.description" 必须是非空字符串`);
    }
    merged[key as EvidenceStatus] = { marker, description };
  }
  return merged;
}

export function loadEvidenceLabels(path: string): EvidenceLabels {
  let raw: string;
  try {
    raw = readFileSync(path, "utf8");
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    throw new Error(`无法读取审批标签配置 ${path}：${message}`);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw.replace(/^\uFEFF/, ""));
  } catch {
    throw new Error(`审批标签配置不是合法 JSON：${path}`);
  }
  return mergeEvidenceLabels(parsed, path);
}

/** Fill {kinds} and {ids}; empty lists get an explicit placeholder. */
export function describeEvidence(label: EvidenceLabel, kinds: string[], ids: string[]): string {
  return label.description
    .replaceAll("{kinds}", kinds.length ? kinds.join(", ") : "未知类型")
    .replaceAll("{ids}", ids.length ? ids.join(", ") : "<none>");
}
