/**
 * Structured clarification requests ("questions"), separate from approvals.
 *
 * A question is information: answering it never authorizes a write, never
 * mints an approval token and never changes the plan scope. Approval remains
 * the only gate that can let a write through.
 *
 * The model declares *what kind* of question this is. The host decides the
 * rest: the badge, the question id, whether the referenced tool calls really
 * happened, and what a non-answer means.
 */
import { BridgeError } from "./python-bridge.ts";

export type QuestionKind = "scope" | "ambiguity" | "evidence_gap" | "preference" | "conflict";
export type QuestionDefault = "keep_as_is" | "skip_column" | "defer_decision" | "abort_run";

export const QUESTION_KINDS: QuestionKind[] = ["scope", "ambiguity", "evidence_gap", "preference", "conflict"];
export const QUESTION_DEFAULTS: QuestionDefault[] = ["keep_as_is", "skip_column", "defer_decision", "abort_run"];

/** Only these tools may be cited in checked: they cannot change data. */
export const READ_ONLY_TOOLS = new Set(["inspect", "profile", "detect", "verify"]);

const KIND_LABEL: Record<QuestionKind, string> = {
  scope: "范围",
  ambiguity: "歧义",
  evidence_gap: "证据不足",
  preference: "偏好",
  conflict: "冲突",
};

export const DEFAULT_LABEL: Record<QuestionDefault, string> = {
  keep_as_is: "保持原样",
  skip_column: "跳过该列",
  defer_decision: "暂缓决定",
  abort_run: "中止本次运行",
};

export type DecisionKind = "domain_bound" | "approve_modify";

/** Engine-computed arithmetic for an option; the model must not guess these numbers. */
export interface EffectEstimate {
  op: "drop_duplicates" | "rows_matching";
  keys?: string[];
  keep?: "first" | "last";
  scope?: unknown;
}

export interface DecisionPayload {
  column: string;
  kind: DecisionKind;
  lower?: number;
  upper?: number;
  replacement?: string | number | boolean | null;
}

export interface AskUserOption {
  label: string;
  effect: string;
  recommended?: boolean;
  writes?: boolean;
  decision?: DecisionPayload;
  estimate?: EffectEstimate;
}

export interface AskUserRequest {
  kind: QuestionKind;
  question: string;
  reason: string;
  checked: string[];
  options: AskUserOption[];
  default: QuestionDefault | null;
  blocking: boolean;
}

export interface AskUserChoice {
  index: number;
  label: string;
}

export interface AskUserResult {
  question_id: string;
  answer: string;
  choice: AskUserChoice | null;
  source: "user" | "default" | "free_text";
  approval: false;
  decision_id?: string | null;
}

export interface ToolCallFact {
  toolCallId: string;
  tool: string;
  sequence: number;
  targets: string[];
}

export interface ValidationContext {
  toolCalls: Map<string, ToolCallFact>;
  questionIndex: number;
}

function invalid(code: string, message: string, details: Record<string, unknown> = {}): never {
  throw new BridgeError(code, message, details);
}

function asString(value: unknown, field: string, min: number, max: number): string {
  if (typeof value !== "string") invalid("invalid_question", field + " must be a string", { field });
  const text = (value as string).trim();
  if (text.length < min || text.length > max) {
    invalid("invalid_question", field + " must be " + min + ".." + max + " characters", { field });
  }
  return text;
}

/** Validate and normalize a raw ask_user request. Throws BridgeError on any violation. */
export function validateRequest(raw: unknown, ctx: ValidationContext): AskUserRequest {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    invalid("invalid_question", "ask_user request must be an object");
  }
  const body = raw as Record<string, unknown>;
  const kind = body.kind;
  if (typeof kind !== "string" || !QUESTION_KINDS.includes(kind as QuestionKind)) {
    invalid("invalid_question_kind", "kind must be one of " + QUESTION_KINDS.join(", "), { kind });
  }
  const question = asString(body.question, "question", 1, 2000);
  const reason = asString(body.reason, "reason", 1, 800);
  const blocking = body.blocking;
  if (typeof blocking !== "boolean") invalid("invalid_question", "blocking must be a boolean");

  const rawChecked = body.checked ?? [];
  if (!Array.isArray(rawChecked) || rawChecked.length > 20) {
    invalid("invalid_checked", "checked must be an array of at most 20 tool call ids");
  }
  const checked: string[] = [];
  const readOnlyExamples = [...ctx.toolCalls.values()]
    .filter((fact) => READ_ONLY_TOOLS.has(fact.tool))
    .slice(-3)
    .map((fact) => fact.toolCallId);
  for (const item of rawChecked) {
    if (typeof item !== "string" || !/^[A-Za-z0-9_.:-]{1,120}$/.test(item)) {
      invalid(
        "invalid_checked",
        'checked entries must be exact tool_call_id strings from this run, not descriptions' +
          ' such as "inspect v_..."; copy the id the host printed with that call',
        { checked: String(item).slice(0, 120), valid_examples: readOnlyExamples },
      );
    }
    if (!checked.includes(item)) checked.push(item);
  }

  const rawOptions = body.options;
  if (!Array.isArray(rawOptions) || rawOptions.length < 2 || rawOptions.length > 4) {
    invalid("invalid_options", "options must contain 2..4 items");
  }
  const options: AskUserOption[] = [];
  for (const item of rawOptions) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      invalid("invalid_options", "each option must be an object with label and effect");
    }
    const option = item as Record<string, unknown>;
    const label = asString(option.label, "option.label", 1, 120);
    const effect = asString(option.effect, "option.effect", 1, 240);
    if (option.recommended !== undefined && typeof option.recommended !== "boolean") {
      invalid("invalid_options", "option.recommended must be a boolean");
    }
    if (option.writes !== undefined && typeof option.writes !== "boolean") {
      invalid("invalid_options", "option.writes must be a boolean");
    }
    if (options.some((existing) => existing.label === label)) {
      invalid("invalid_options", "option labels must be unique", { label });
    }
    let estimate: EffectEstimate | undefined;
    if (option.estimate !== undefined) {
      const raw = option.estimate;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        invalid("invalid_estimate", "option.estimate must be an object");
      }
      const body = raw as Record<string, unknown>;
      const op = body.op;
      if (op === "drop_duplicates") {
        const allowed = new Set(["op", "keys", "keep"]);
        const unknown = Object.keys(body).filter((key) => !allowed.has(key));
        if (unknown.length) invalid("invalid_estimate", "drop_duplicates estimate has unknown fields", { fields: unknown });
        const keys = body.keys;
        if (!Array.isArray(keys) || !keys.length || keys.some((item) => typeof item !== "string")) {
          invalid("invalid_estimate", "estimate.keys must be a non-empty string list");
        }
        const keep = body.keep ?? "first";
        if (keep !== "first" && keep !== "last") {
          invalid("invalid_estimate", "estimate.keep must be first or last");
        }
        estimate = { op, keys: keys as string[], keep };
      } else if (op === "rows_matching") {
        const allowed = new Set(["op", "scope"]);
        const unknown = Object.keys(body).filter((key) => !allowed.has(key));
        if (unknown.length) invalid("invalid_estimate", "rows_matching estimate has unknown fields", { fields: unknown });
        if (!body.scope || typeof body.scope !== "object") {
          invalid("invalid_estimate", "estimate.scope must be an object");
        }
        estimate = { op, scope: body.scope };
      } else {
        invalid("invalid_estimate", "estimate.op must be drop_duplicates or rows_matching");
      }
    }
    if (!estimate && /\d[\d,]{2,}/.test(effect)) {
      invalid(
        "unverified_effect",
        "option.effect contains a computed count. The model must not do this arithmetic; " +
          "add option.estimate and the host will fill the numbers from the current version.",
        { effect: effect.slice(0, 120) },
      );
    }
    let decision: DecisionPayload | undefined;
    if (option.decision !== undefined) {
      const raw = option.decision;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        invalid("invalid_decision", "option.decision must be an object");
      }
      const body = raw as Record<string, unknown>;
      const allowed = new Set(["column", "kind", "lower", "upper", "replacement"]);
      const unknown = Object.keys(body).filter((key) => !allowed.has(key));
      if (unknown.length) invalid("invalid_decision", "option.decision has unknown fields", { fields: unknown });
      const column = asString(body.column, "option.decision.column", 1, 128);
      const kind = body.kind;
      if (kind !== "domain_bound" && kind !== "approve_modify") {
        invalid("invalid_decision", "option.decision.kind must be domain_bound or approve_modify");
      }
      const numeric = (value: unknown, field: string): number => {
        if (typeof value !== "number" || !Number.isFinite(value)) {
          invalid("invalid_decision", "option.decision." + field + " must be a finite number");
        }
        return value as number;
      };
      if (kind === "domain_bound") {
        if ("replacement" in body) invalid("invalid_decision", "domain_bound does not take replacement");
        if (!("lower" in body) && !("upper" in body)) {
          invalid("invalid_decision", "domain_bound needs a lower or upper value");
        }
        const lower = "lower" in body ? numeric(body.lower, "lower") : undefined;
        const upper = "upper" in body ? numeric(body.upper, "upper") : undefined;
        if (lower !== undefined && upper !== undefined && lower > upper) {
          invalid("invalid_decision", "domain_bound lower must not exceed upper");
        }
        decision = { column, kind, ...(lower !== undefined ? { lower } : {}), ...(upper !== undefined ? { upper } : {}) };
      } else {
        if ("lower" in body || "upper" in body) invalid("invalid_decision", "approve_modify does not take lower or upper");
        if (!("replacement" in body)) invalid("invalid_decision", "approve_modify needs a replacement value");
        const replacement = body.replacement;
        if (replacement !== null && !["string", "number", "boolean"].includes(typeof replacement)) {
          invalid("invalid_decision", "approve_modify replacement must be a scalar or null");
        }
        if (typeof replacement === "number" && !Number.isFinite(replacement)) {
          invalid("invalid_decision", "approve_modify replacement must be finite");
        }
        decision = { column, kind, replacement: replacement as string | number | boolean | null };
      }
    }
    options.push({
      label,
      effect,
      recommended: option.recommended === true,
      writes: option.writes === true,
      ...(decision ? { decision } : {}),
      ...(estimate ? { estimate } : {}),
    });
  }

  const recommendedCount = options.filter((option) => option.recommended).length;
  if (kind === "scope" && recommendedCount !== 1) {
    invalid("invalid_options", "scope questions must mark exactly one option as recommended");
  }
  if (recommendedCount > 1) {
    invalid("invalid_options", "at most one option may be recommended");
  }

  const fallback = body.default ?? null;
  if (blocking) {
    if (fallback !== null) {
      invalid("invalid_default", "blocking questions must not declare a default");
    }
  } else {
    if (typeof fallback !== "string" || !QUESTION_DEFAULTS.includes(fallback as QuestionDefault)) {
      invalid("invalid_default", "non-blocking questions must declare a default: " + QUESTION_DEFAULTS.join(", "), {
        default: fallback,
      });
    }
  }

  for (const id of checked) {
    const fact = ctx.toolCalls.get(id);
    if (!fact) {
      invalid("unknown_checked_call", "checked references a tool call that did not happen in this run", {
        id,
        valid_examples: readOnlyExamples,
      });
    }
    if (!READ_ONLY_TOOLS.has(fact.tool)) {
      invalid("checked_not_read_only", "checked may only cite read-only tools", { id, tool: fact.tool });
    }
  }
  if ((kind === "evidence_gap" || kind === "ambiguity") && checked.length === 0) {
    invalid("evidence_required", "evidence_gap and ambiguity questions must cite at least one read-only call");
  }

  return {
    kind: kind as QuestionKind,
    question,
    reason,
    checked,
    options,
    default: blocking ? null : (fallback as QuestionDefault),
    blocking,
  };
}

export interface CardContext {
  questionId: string;
  index: number;
  toolCalls: Map<string, ToolCallFact>;
}

export function badge(request: AskUserRequest): string {
  return request.blocking ? "[阻塞澄清]" : "[主动澄清]";
}

function checkedSummary(request: AskUserRequest, ctx: CardContext): string {
  if (!request.checked.length) return "已核查：无（这是偏好或范围问题）";
  const parts = request.checked.map((id) => {
    const fact = ctx.toolCalls.get(id);
    if (!fact) return id;
    const targets = fact.targets.length ? " → " + fact.targets.join(", ") : "";
    return fact.tool + "(" + id + ")" + targets;
  });
  return "已核查：" + parts.join("；");
}

export function renderCard(request: AskUserRequest, ctx: CardContext): string {
  const lines: string[] = [];
  lines.push("");
  lines.push(badge(request) + " · " + KIND_LABEL[request.kind] + "  第 " + ctx.index + " 个问题");
  lines.push(request.question);
  lines.push("理由：" + request.reason);
  lines.push(checkedSummary(request, ctx));
  lines.push(request.blocking
    ? "不回答：必须先回答，本次运行会停在这里（不会改动数据）"
    : "不回答：" + DEFAULT_LABEL[request.default as QuestionDefault] + "（不会写入，不构成授权）");
  lines.push("");
  request.options.forEach((option, position) => {
    const marker = option.recommended ? "（推荐）" : "";
    const writes = option.writes ? "  [写入需另行审批]" : "";
    lines.push("  " + (position + 1) + ". " + option.label + marker + " — " + option.effect + writes);
    if (option.decision) {
      const parts = ["列 " + option.decision.column, option.decision.kind === "domain_bound" ? "领域边界" : "确认修改"];
      if (option.decision.kind === "domain_bound") {
        if (option.decision.lower !== undefined) parts.push("下界 " + String(option.decision.lower));
        if (option.decision.upper !== undefined) parts.push("上界 " + String(option.decision.upper));
      } else {
        parts.push("替换值 " + String(option.decision.replacement));
      }
      lines.push("      ↳ 将记录的用户决定：" + parts.join("，"));
    }
  });
  lines.push("  " + (request.options.length + 1) + ". 其他（自行输入）");
  lines.push("");
  const commands = ["数字=选择", "why=理由", "why N=第 N 项后果", "risk=影响", "note=导出说明"];
  if (!request.blocking) commands.push("skip=保守回退");
  lines.push(commands.join("  "));
  return lines.join("\n") + "\n";
}

export type QuestionInput =
  | { kind: "choose"; index: number }
  | { kind: "why"; index: number | null }
  | { kind: "risk" }
  | { kind: "note" }
  | { kind: "skip" }
  | { kind: "help" }
  | { kind: "empty" }
  | { kind: "free"; text: string };

export function parseInput(line: string, optionCount: number): QuestionInput {
  const text = line.trim();
  if (!text) return { kind: "empty" };
  if (/^\d+$/.test(text)) {
    const index = Number(text);
    if (index >= 1 && index <= optionCount) return { kind: "choose", index };
    return { kind: "free", text };
  }
  const lowered = text.toLowerCase();
  if (lowered === "why") return { kind: "why", index: null };
  const whyMatch = /^why\s+(\d+)$/.exec(lowered);
  if (whyMatch) return { kind: "why", index: Number(whyMatch[1]) };
  if (lowered === "risk") return { kind: "risk" };
  if (lowered === "note") return { kind: "note" };
  if (lowered === "skip") return { kind: "skip" };
  if (lowered === "?" || lowered === "h" || lowered === "help") return { kind: "help" };
  return { kind: "free", text };
}

export function renderWhy(request: AskUserRequest, ctx: CardContext, index: number | null): string {
  if (index === null) {
    const lines = [
      "",
      "为什么问这个：",
      "  " + request.reason,
      "",
      checkedSummary(request, ctx),
      "  这是信息，不是审批。回答不会授权任何写入；真正的写入仍然要 propose_plan 和审批。",
    ];
    if (!request.blocking) {
      lines.push("  不回答时会执行：" + DEFAULT_LABEL[request.default as QuestionDefault] + "（只读、可逆、不写入）");
    }
    return lines.join("\n") + "\n";
  }
  const option = request.options[index - 1];
  if (!option) return "没有第 " + index + " 个选项。\n";
  return [
    "",
    "选项 " + index + "：" + option.label,
    "  后果：" + option.effect,
    option.recommended ? "  模型推荐它。" : "  模型没有推荐它。",
    option.writes ? "  选它之后仍需 propose_plan 和审批，这一步不写入。" : "  选它不涉及写入。",
  ].join("\n") + "\n";
}

export function renderRisk(request: AskUserRequest): string {
  const lines = ["", "影响范围（由宿主展示，不由模型填写）："];
  lines.push("  这个问题本身不修改数据；它只改变后续计划的前提。");
  const writes = request.options.filter((option) => option.writes);
  lines.push(writes.length
    ? "  有 " + writes.length + " 个选项会导向写入，但每一个都必须再走 propose_plan 和审批。"
    : "  所有选项都不会导向写入。");
  lines.push("  问题类型：" + KIND_LABEL[request.kind] + "；阻塞：" + (request.blocking ? "是" : "否"));
  return lines.join("\n") + "\n";
}

export function renderFreeTextConfirmation(text: string): string {
  return [
    "",
    "本回答只作为这个问题的信息，不构成任何写入授权。",
    "你输入的是：",
    "  " + text,
    "",
    "输入 confirm 记录；输入其他内容会丢弃，并重新选择。",
  ].join("\n") + "\n";
}

export function renderNote(request: AskUserRequest, ctx: CardContext, questionId: string): string {
  const lines = [
    "# 问题说明：" + questionId,
    "",
    "- 类型：" + KIND_LABEL[request.kind],
    "- 阻塞：" + (request.blocking ? "是" : "否"),
    "- 问题：" + request.question,
    "",
    "## 为什么问",
    "",
    request.reason,
    "",
    "## 已核查",
    "",
    checkedSummary(request, ctx),
    "",
    "## 选项与后果",
    "",
  ];
  request.options.forEach((option, position) => {
    lines.push((position + 1) + ". **" + option.label + "**" + (option.recommended ? "（推荐）" : ""));
    lines.push("   - 后果：" + option.effect);
    if (option.writes) lines.push("   - 会导向写入：是（仍需 propose_plan 与审批）");
    lines.push("");
  });
  if (!request.blocking) {
    lines.push("## 不回答时");
    lines.push("");
    lines.push(DEFAULT_LABEL[request.default as QuestionDefault] + "（只读、可逆、不写入）");
    lines.push("");
  }
  lines.push("## 边界");
  lines.push("");
  lines.push("回答这个问题不构成审批；任何数据写入都必须经过 propose_plan 和审批卡片。");
  return lines.join("\n") + "\n";
}

export interface AuditRecord {
  timestamp?: string;
  sequence?: number;
  type: string;
  [key: string]: unknown;
}

/** Render a human-readable decision log from the run's append-only JSONL. */
export function renderDecisionsMarkdown(records: AuditRecord[], runId: string): string {
  const asked = records.filter((record) => record.type === "question.asked");
  const answered = new Map<string, AuditRecord>();
  const defaulted = new Map<string, AuditRecord>();
  const freeText = new Map<string, AuditRecord>();
  const cancelled = new Map<string, AuditRecord>();
  const viewedReason = new Set<string>();
  const viewedRisk = new Set<string>();
  for (const record of records) {
    const id = typeof record.question_id === "string" ? record.question_id : "";
    if (!id) continue;
    if (record.type === "question.answered") answered.set(id, record);
    if (record.type === "question.defaulted") defaulted.set(id, record);
    if (record.type === "question.free_text") freeText.set(id, record);
    if (record.type === "question.cancelled") cancelled.set(id, record);
    if (record.type === "question.viewed_reason") viewedReason.add(id);
    if (record.type === "question.viewed_risk") viewedRisk.add(id);
  }
  const userChoices = asked.filter((record) => answered.has(String(record.question_id))).length;
  const fallbacks = asked.filter((record) => defaulted.has(String(record.question_id))).length;
  const freeInputs = asked.filter((record) => freeText.has(String(record.question_id))).length;
  const blocking = asked.filter((record) => record.blocking === true).length;

  const lines = [
    "# 运行决策记录",
    "",
    "- run: " + runId,
    "- 生成时间: " + new Date().toISOString(),
    "- 问题: " + asked.length + " 个（阻塞 " + blocking + " / 非阻塞 " + (asked.length - blocking) + "）",
    "- 用户选择: " + userChoices + "；保守回退: " + fallbacks + "；自由输入: " + freeInputs,
    "",
  ];
  if (!asked.length) {
    lines.push("本次运行没有向用户提问。", "");
    return lines.join("\n");
  }
  asked.forEach((record, position) => {
    const id = String(record.question_id);
    const kind = String(record.kind ?? "");
    lines.push("## Q" + (position + 1) + " · " + (KIND_LABEL[kind as QuestionKind] ?? kind) + " · " + (record.blocking ? "阻塞" : "非阻塞"));
    lines.push("");
    lines.push("**" + String(record.question ?? "") + "**");
    lines.push("");
    lines.push("- 理由：" + String(record.reason ?? ""));
    const checked = Array.isArray(record.checked) && record.checked.length
      ? record.checked.map(String).join(", ")
      : "无";
    lines.push("- 已核查的调用：" + checked);
    lines.push("- 选项：");
    const options = Array.isArray(record.options) ? record.options as Array<Record<string, unknown>> : [];
    options.forEach((option, index) => {
      lines.push("  " + (index + 1) + ". " + String(option.label ?? "")
        + (option.recommended ? "（推荐）" : "")
        + " — " + String(option.effect ?? "")
        + (option.writes ? "（会导向写入）" : ""));
    });
    if (!record.blocking) {
      lines.push("- 不回答时：" + (DEFAULT_LABEL[record.default as QuestionDefault] ?? String(record.default ?? "")));
    }
    const answeredRecord = answered.get(id);
    const defaultRecord = defaulted.get(id);
    const freeRecord = freeText.get(id);
    const cancelledRecord = cancelled.get(id);
    if (answeredRecord) {
      lines.push("- 决定：**" + String(answeredRecord.choice_index ?? "") + ". " + String(answeredRecord.choice_label ?? "")
        + "**（来源：" + String(answeredRecord.source ?? "user") + "）");
    } else if (defaultRecord) {
      lines.push("- 决定：**保守回退** → " + (DEFAULT_LABEL[defaultRecord.default as QuestionDefault] ?? String(defaultRecord.default ?? ""))
        + "（这是默认值，不是用户确认）");
    } else if (freeRecord) {
      lines.push("- 决定：**自由输入** → " + String(freeRecord.text ?? ""));
    } else if (cancelledRecord) {
      lines.push("- 状态：**未决**（" + String(cancelledRecord.reason ?? "cancelled") + "）");
    } else {
      lines.push("- 状态：**未决**");
    }
    const views: string[] = [];
    if (viewedReason.has(id)) views.push("看过理由");
    if (viewedRisk.has(id)) views.push("看过影响");
    if (views.length) lines.push("- 知情记录：" + views.join("、"));
    lines.push("");
  });
  const unresolved = asked.filter((record) => {
    const id = String(record.question_id);
    return !answered.has(id) && !defaulted.has(id) && !freeText.has(id);
  });
  if (unresolved.length) {
    lines.push("## 未决问题");
    lines.push("");
    unresolved.forEach((record) => lines.push("- " + String(record.question_id) + ": " + String(record.question ?? "")));
    lines.push("");
  }
  return lines.join("\n");
}
