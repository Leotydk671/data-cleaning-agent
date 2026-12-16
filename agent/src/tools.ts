/**
 * The six model-visible tools.
 *
 * Five of them are thin: validate shape, forward to dq_core through the bridge,
 * turn the answer into something a model can read. `ask_user` never leaves the
 * host, and its answer is information, never an approval. `commit_plan` is not
 * registered: the host applies an approved proposal itself.
 *
 * Schemas are deliberately strict (`additionalProperties: false`). A model that
 * invents a field gets a validation error instead of a silent no-op.
 */
import { Type } from "typebox";
import { sha256Json } from "./audit-format.ts";
import type { ToolName } from "./manifest.ts";
import { BridgeError } from "./python-bridge.ts";
import type { AskUserRequest, AskUserResult } from "./question.ts";

export interface ToolCallContext {
  signal?: AbortSignal;
  /** Pi's id for this tool call; the host records it so checked can be audited. */
  toolCallId?: string;
}

/** The host side of every domain tool. */
export interface DqToolBackend {
  callTool(tool: ToolName, args: Record<string, unknown>, options?: ToolCallContext): Promise<unknown>;
  askUser(request: AskUserRequest, options?: ToolCallContext): Promise<AskUserResult>;
}

export const PLAN_OPS = [
  "cast_type",
  "standardize_missing",
  "normalize_text",
  "parse_datetime",
  "map_categories",
  "canonicalize_categories",
  "convert_unit",
  "fill_constant",
  "set_cell",
  "handle_outliers",
  "drop_duplicates",
  "drop_near_duplicates",
  "drop_rows",
  "drop_column",
  "add_flag",
  "extract_number",
  "impute",
  "impute_knn",
] as const;

export const OP_PARAM_KEYS: Record<string, string[]> = {
  cast_type: ["column", "to", "scale"],
  standardize_missing: ["column", "sentinels", "replacement"],
  normalize_text: ["column", "operations"],
  parse_datetime: ["column", "format", "timezone"],
  map_categories: ["column", "mapping", "unmapped"],
  canonicalize_categories: ["column"],
  convert_unit: ["column", "factor", "offset", "output_scale"],
  handle_outliers: ["column", "method", "threshold", "action"],
  drop_duplicates: ["keys", "keep"],
  drop_near_duplicates: ["factor"],
  drop_rows: [],
  drop_column: ["column"],
  fill_constant: ["column", "value"],
  set_cell: ["column", "value"],
  add_flag: ["name", "conditions", "mode"],
  extract_number: ["columns", "pattern", "on_unparsed"],
  impute: ["columns", "method", "value", "fit_scope", "on_all_missing"],
  impute_knn: ["column", "feature_columns", "n_neighbors", "standardize", "min_overlap", "fit_scope", "on_unfilled"],
};

const OP_HELP = `Per-op params (unknown keys are rejected):
- cast_type {column, to: string|int64|decimal|boolean|datetime, scale?}
- standardize_missing {column, sentinels: [string], replacement?: null|"empty"|string}
- normalize_text {column, operations: [strip|nfkc|casefold|collapse_ws]}
- parse_datetime {column, format, timezone}
- map_categories {column, mapping: {from: to}, unmapped?: keep|null|error}
- canonicalize_categories {column}
    Use this for case/whitespace variants of the SAME category. It groups values by strip+casefold,
    rewrites only the minority spellings to the group's dominant spelling, and refuses (ambiguous_majority)
    when two spellings tie. Do NOT use normalize_text(casefold) to merge categories: it rewrites every cell
    and destroys the original spelling of the majority.
- convert_unit {column, factor, offset?, output_scale?}
- handle_outliers {column, method, threshold, action}
- fill_constant {column, value}
- set_cell {column, value}
- drop_duplicates {keys: [column], keep?: first|last}
- drop_near_duplicates {factor: "40"}  // delete rows whose numeric values are a consistent multiple of a surviving row
- drop_rows {}
- drop_column {column}
- add_flag {name, conditions, mode?}
- extract_number {columns: [column], pattern?, on_unparsed?: keep|null|error}
- impute {columns: [column], method: median|mode|constant, value?, fit_scope?: all, on_all_missing?: error|keep}
- impute_knn {column, feature_columns: [column], n_neighbors?: 1..50, standardize: none|zscore, min_overlap?: int, fit_scope?: all, on_unfilled?: skip|error}
    Fill one column's missing cells from other rows' similarity. feature_columns must NOT include the target column.
    standardize is required: use none to match a plain baseline, zscore when feature scales differ.`;

const ColumnName = Type.String({
  minLength: 1,
  maxLength: 128,
  description: "Exact column name as reported by inspect/profile. Never guess a column name.",
});

const OpName = Type.Union(PLAN_OPS.map((op) => Type.Literal(op)));

const AskUserEffectEstimate = Type.Object({
  op: Type.Union([Type.Literal("drop_duplicates"), Type.Literal("rows_matching")]),
  keys: Type.Optional(Type.Array(ColumnName, { minItems: 1, maxItems: 50 })),
  keep: Type.Optional(Type.Union([Type.Literal("first"), Type.Literal("last")])),
  scope: Type.Optional(Type.Any({ description: "Same shape as a plan scope; validated by dq_core." })),
}, { additionalProperties: false });

const UserDecision = Type.Object({
  column: ColumnName,
  kind: Type.Union([Type.Literal("domain_bound"), Type.Literal("approve_modify")]),
  lower: Type.Optional(Type.Number()),
  upper: Type.Optional(Type.Number()),
  replacement: Type.Optional(Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null()])),
}, { additionalProperties: false });

const Params = Type.Object(
  {
    column: Type.Optional(ColumnName),
    to: Type.Optional(Type.Union([Type.Literal("string"), Type.Literal("int64"), Type.Literal("decimal"), Type.Literal("boolean"), Type.Literal("datetime")])),
    scale: Type.Optional(Type.Integer({ minimum: 0, maximum: 12 })),
    sentinels: Type.Optional(Type.Array(Type.String({ maxLength: 200 }), { minItems: 1, maxItems: 100 })),
    replacement: Type.Optional(Type.Union([Type.Null(), Type.String()])),
    operations: Type.Optional(Type.Array(Type.Union([
      Type.Literal("strip"),
      Type.Literal("nfkc"),
      Type.Literal("casefold"),
      Type.Literal("collapse_ws"),
    ]), { minItems: 1 })),
    format: Type.Optional(Type.String({ minLength: 1 })),
    timezone: Type.Optional(Type.String({ minLength: 1 })),
    mapping: Type.Optional(Type.Record(Type.String(), Type.String())),
    unmapped: Type.Optional(Type.Union([Type.Literal("keep"), Type.Literal("null"), Type.Literal("error")])),
    factor: Type.Optional(Type.String({ description: "Decimal string, not a float." })),
    offset: Type.Optional(Type.String({ description: "Decimal string, not a float." })),
    output_scale: Type.Optional(Type.Integer({ minimum: 0, maximum: 12 })),
    method: Type.Optional(Type.String({ minLength: 1 })),
    threshold: Type.Optional(Type.Union([Type.Number(), Type.String()])),
    action: Type.Optional(Type.String({ minLength: 1 })),
    value: Type.Optional(Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null()])),
    keys: Type.Optional(Type.Array(ColumnName, { minItems: 1, maxItems: 20 })),
    columns: Type.Optional(Type.Array(ColumnName, { minItems: 1, maxItems: 50 })),
    pattern: Type.Optional(Type.String({ minLength: 1, maxLength: 200 })),
    on_unparsed: Type.Optional(Type.Union([Type.Literal("keep"), Type.Literal("null"), Type.Literal("error")])),
    fit_scope: Type.Optional(Type.Literal("all")),
    on_all_missing: Type.Optional(Type.Union([Type.Literal("error"), Type.Literal("keep")])),
    feature_columns: Type.Optional(Type.Array(ColumnName, { minItems: 1, maxItems: 50 })),
    n_neighbors: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
    standardize: Type.Optional(Type.Union([Type.Literal("none"), Type.Literal("zscore")])),
    min_overlap: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
    on_unfilled: Type.Optional(Type.Union([Type.Literal("skip"), Type.Literal("error")])),
    keep: Type.Optional(Type.Union([Type.Literal("first"), Type.Literal("last")])),
    name: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
    conditions: Type.Optional(Type.Array(Type.Object({
      column: ColumnName,
      op: Type.Union([Type.Literal("equals"), Type.Literal("not_equals"), Type.Literal("is_null"), Type.Literal("is_not_null"), Type.Literal("in")]),
      value: Type.Optional(Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null(), Type.Array(Type.String())])),
    }, { additionalProperties: false }), { minItems: 1, maxItems: 20 })),
    mode: Type.Optional(Type.Union([Type.Literal("all"), Type.Literal("any")])),
  },
  { additionalProperties: false, description: OP_HELP },
);

const Scope = Type.Union([
  Type.Object({ kind: Type.Literal("all") }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("rids"),
    rids: Type.Array(Type.Integer({ minimum: 1 }), { minItems: 1, maxItems: 200000 }),
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("predicate"),
    conditions: Type.Array(Type.Object({
      column: ColumnName,
      op: Type.Union([Type.Literal("equals"), Type.Literal("not_equals"), Type.Literal("is_null"), Type.Literal("is_not_null"), Type.Literal("in")]),
      value: Type.Optional(Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null(), Type.Array(Type.String())])),
    }, { additionalProperties: false }), { minItems: 1, maxItems: 20 }),
    mode: Type.Optional(Type.Union([Type.Literal("all"), Type.Literal("any")])),
  }, { additionalProperties: false }),
]);

const Precondition = Type.Union([
  Type.Object({ kind: Type.Literal("column_exists"), column: ColumnName }, { additionalProperties: false }),
  Type.Object({ kind: Type.Literal("row_count_leq"), value: Type.Integer({ minimum: 0 }) }, { additionalProperties: false }),
  Type.Object({ kind: Type.Literal("unique"), columns: Type.Array(ColumnName, { minItems: 1 }) }, { additionalProperties: false }),
]);

const VerifyColumns = Type.Array(ColumnName, { minItems: 1, maxItems: 100 });
const VerifyAssertion = Type.Union([
  Type.Object({
    kind: Type.Literal("row_count_leq"),
    value: Type.Integer({ minimum: 0 }),
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("unique"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("no_nulls"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("columns_exist"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("numeric_parse_rate"),
    columns: VerifyColumns,
    min_rate: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("dtype_is"),
    columns: VerifyColumns,
    dtype: Type.Union([
      Type.Literal("string"),
      Type.Literal("int64"),
      Type.Literal("decimal"),
      Type.Literal("boolean"),
      Type.Literal("datetime"),
    ]),
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("no_sentinels"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("no_case_variants"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("row_delta_eq"),
    value: Type.Integer(),
  }, { additionalProperties: false }),
  Type.Object({
    kind: Type.Literal("protected_unchanged"),
    columns: VerifyColumns,
  }, { additionalProperties: false }),
]);

const Step = Type.Object({
  step_id: Type.String({ minLength: 1, maxLength: 128 }),
  op: OpName,
  params: Params,
  scope: Scope,
  evidence_ids: Type.Optional(Type.Array(Type.String({ pattern: "^ev_[0-9a-f]{12,64}$" }))),
  preconditions: Type.Optional(Type.Array(Precondition, { maxItems: 20 })),
}, { additionalProperties: false });

export const PlanSchema = Type.Object({
  plan_version: Type.Literal(1),
  base_version: Type.String({
    pattern: "^v_[0-9a-f]{12,64}$",
    description: "The `version` returned by inspect/profile/detect. A stale value is rejected.",
  }),
  steps: Type.Array(Step, { minItems: 1, maxItems: 20 }),
  cannot_express: Type.Optional(Type.Union([
    Type.Null(),
    Type.Object({ reason: Type.String({ maxLength: 500 }), detail: Type.String({ maxLength: 4000 }) }, { additionalProperties: false }),
  ])),
  uncertain: Type.Optional(Type.Union([Type.Null(), Type.Array(Type.String({ maxLength: 1000 }), { maxItems: 50 })])),
}, { additionalProperties: false });

function ok(result: unknown) {
  return {
    content: [{ type: "text" as const, text: JSON.stringify(result, null, 2) }],
    details: { result },
    structuredContent: result as never,
  };
}

function failed(error: unknown) {
  const code = error instanceof BridgeError ? error.code : "internal_error";
  const message = error instanceof Error ? error.message : String(error);
  const details = error instanceof BridgeError ? error.details : {};
  return {
    content: [{
      type: "text" as const,
      text: `ERROR ${code}: ${message}` + (Object.keys(details).length ? `\n${JSON.stringify(details)}` : ""),
    }],
    details: { error: { code, message, details } },
    isError: true,
  };
}

function stripUndefined(value: Record<string, unknown>): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (item !== undefined) cleaned[key] = item;
  }
  return cleaned;
}

function forward(backend: DqToolBackend, tool: ToolName) {
  return async (toolCallId: string, params: Record<string, unknown>, signal?: AbortSignal) => {
    try {
      return ok(await backend.callTool(tool, stripUndefined(params ?? {}), { signal, toolCallId }));
    } catch (error) {
      return failed(error);
    }
  };
}

export function buildDqTools(backend: DqToolBackend) {
  return [
    {
      name: "inspect",
      label: "Inspect",
      description:
        "Show the shape of the current version: columns, types, row count and a few sample rows. " +
        "Use it before writing a plan so you never guess a column name. `columns: null` means every column.",
      promptSnippet: "inspect — view a small sample and column shapes.",
      parameters: Type.Object({
        columns: Type.Optional(Type.Union([Type.Null(), Type.Array(ColumnName)])),
        limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
      }, { additionalProperties: false }),
      execute: forward(backend, "inspect"),
    },
    {
      name: "profile",
      label: "Profile",
      description:
        "Compute statistics and register evidence ids that later plan steps must cite. Every analysis is optional; run only what the task needs.\n" +
        "- `keys`: duplicate-key analysis, evidence for `drop_duplicates`\n" +
        "- `date_column` (+ `date_format`, optional `alternative_format`): date format analysis, evidence for `parse_datetime`\n" +
        "- `category_column`: category distribution, evidence for `map_categories`\n" +
        "- `column` + `sentinels`: missing-sentinel analysis, evidence for `standardize_missing`\n" +
        "Returns per-column stats and the evidence ids it registered.",
      promptSnippet: "profile — compute missingness, duplicates, date formats, categories, sentinels; registers evidence.",
      executionMode: "sequential",
      parameters: Type.Object({
        column: Type.Optional(ColumnName),
        keys: Type.Optional(Type.Array(ColumnName, { minItems: 1, maxItems: 20 })),
        date_column: Type.Optional(ColumnName),
        date_format: Type.Optional(Type.String({ minLength: 1 })),
        alternative_format: Type.Optional(Type.String({ minLength: 1 })),
        category_column: Type.Optional(ColumnName),
        sentinels: Type.Optional(Type.Array(Type.String({ maxLength: 200 }), { minItems: 1, maxItems: 100 })),
      }, { additionalProperties: false }),
      execute: forward(backend, "profile"),
    },
    {
      name: "detect",
      label: "Detect",
      description:
        "Report problems that deterministic rules can prove on the current version: nulls, empty strings, exact duplicate rows, " +
        "rows that are a consistent multiple of another row (scaled copies), mixed types, out-of-range dates, and " +
        "MAD modified-z outlier candidates. These are facts and statistical flags, not recommendations or domain bounds. " +
        "`k` is optional and defaults to 3.5; only set it when the user explicitly asks for a different value. " +
        "This is a bounded detector pass, not a clean-data certificate: no issue means no covered rule matched, not that the table is clean.",
      promptSnippet: "detect — report deterministic problems and statistical outlier candidates.",
      parameters: Type.Object({
        k: Type.Optional(Type.Number({ minimum: 3, maximum: 10, description: "Only set when the user asked for a specific MAD threshold." })),
      }, { additionalProperties: false }),
      execute: forward(backend, "detect"),
    },
    {
      name: "propose_plan",
      label: "Propose and apply",
      description:
        "Validate a plan, render a preview in a shadow directory, and ask the host to apply it under the current policy.\n" +
        "In review mode the host asks the human to approve the preview before writing; in guarded mode a low-risk plan may be applied without a prompt. Nothing is written before the host allows it.\n" +
        "Returns proposal_id, risk (R0-R5), needs_approval, impact counts, flag codes, a one-line summary, and host_action (decision, committed, commit). The full approval card and diff stay host-side.\n" +
        "The model has no separate commit tool. If host_action.committed is false, the human rejected the preview; ask what to change.\n" +
        "Steps that write literal values (`set_cell`, `fill_constant`) always require human approval.\n" +
        "Steps that transform semantics must cite evidence ids returned by profile.",
      promptSnippet: "propose_plan — validate, preview, and apply a plan under host policy.",
      executionMode: "sequential",
      parameters: Type.Object({ plan: PlanSchema }, { additionalProperties: false }),
      execute: forward(backend, "propose_plan"),
    },
    {
      name: "verify",
      label: "Verify",
      description:
        "Assert facts about a version without changing anything. At least one assertion is required; " +
        "only these kinds are supported: `row_count_leq` ({kind,value}); `unique` / `no_nulls` / " +
        "`columns_exist` / `no_sentinels` / `no_case_variants` / `protected_unchanged` ({kind,columns}); " +
        "`numeric_parse_rate` ({kind,columns,min_rate?}); `dtype_is` ({kind,columns,dtype}); and " +
        "`row_delta_eq` ({kind,value}, against the imported source). Anything else is rejected. " +
        "Use it to confirm that a committed " +
        "change actually did what you claimed. `ok: true` means only that the listed assertions passed; " +
        "it does not establish data quality.",
      promptSnippet: "verify — assert facts about a version.",
      parameters: Type.Object({
        assertions: Type.Array(VerifyAssertion, { minItems: 1, maxItems: 100 }),
        version: Type.Optional(Type.String({ pattern: "^v_[0-9a-f]{12,64}$" })),
      }, { additionalProperties: false }),
      execute: forward(backend, "verify"),
    },
    {
      name: "ask_user",
      label: "Ask user",
      description:
        "Ask the human a structured clarification when a real decision cannot be resolved from data. " +
        "This is information only: it is never an approval and it never commits anything. " +
        "Do not ask for facts you can obtain with inspect/profile/detect; cite those calls in checked " +
        "as their exact tool_call_id strings (for example toolu_01ab...), never a description. " +
        "Options must describe consequences. A non-blocking question needs a conservative default. " +
        "Never write a row or cell count yourself: attach estimate {op,keys,keep} or {op,scope} and the host " +
        "computes it from the current version, then shows it on the question card.",
      promptSnippet: "ask_user — ask the human a structured clarification; never an approval.",
      parameters: Type.Object({
        kind: Type.Union([
          Type.Literal("scope"),
          Type.Literal("ambiguity"),
          Type.Literal("evidence_gap"),
          Type.Literal("preference"),
          Type.Literal("conflict"),
        ]),
        question: Type.String({ minLength: 1, maxLength: 2000 }),
        reason: Type.String({ minLength: 1, maxLength: 800 }),
        checked: Type.Array(
          Type.String({
            maxLength: 120,
            pattern: "^[A-Za-z0-9_.:-]{1,120}$",
            description: "Exact tool_call_id of a read-only call from this run, not a description.",
          }),
          {
            maxItems: 20,
            description: "Tool call ids as printed by the host; inspect/profile/detect/verify only.",
          },
        ),
        options: Type.Array(
          Type.Object({
            label: Type.String({ minLength: 1, maxLength: 120 }),
            effect: Type.String({
              minLength: 1,
              maxLength: 240,
              description:
                "What choosing this option does, in prose. Must not contain a computed count " +
                "(three or more digits); use estimate and the host fills the numbers from the current version.",
            }),
            recommended: Type.Optional(Type.Boolean()),
            writes: Type.Optional(Type.Boolean()),
            decision: Type.Optional(UserDecision),
            estimate: Type.Optional(AskUserEffectEstimate),
          }, { additionalProperties: false }),
          { minItems: 2, maxItems: 4 },
        ),
        default: Type.Optional(Type.Union([
          Type.Literal("keep_as_is"),
          Type.Literal("skip_column"),
          Type.Literal("defer_decision"),
          Type.Literal("abort_run"),
          Type.Null(),
        ])),
        blocking: Type.Boolean(),
      }, { additionalProperties: false }),
      async execute(toolCallId: string, params: AskUserRequest, signal?: AbortSignal) {
        try {
          const result = await backend.askUser(params, { signal, toolCallId });
          return ok(result);
        } catch (error) {
          return failed(error);
        }
      },
    },
  ];
}

/** Hash of what the model actually sees: tool names, descriptions and parameter schemas. */
export function toolContractSha256(): string {
  const stub = {
    callTool: async () => ({}),
    askUser: async () => ({}),
  } as unknown as DqToolBackend;
  return sha256Json(buildDqTools(stub).map((tool) => ({
    name: tool.name,
    description: tool.description,
    parameters: tool.parameters,
  })));
}

/** A backend wired to a real PythonBridge; the user channel is the host's job. */
export function bridgeBackend(
  bridge: { callTool: (tool: ToolName, args: Record<string, unknown>, options?: ToolCallContext) => Promise<unknown> },
  askUser?: (request: AskUserRequest, options?: ToolCallContext) => Promise<AskUserResult>,
): DqToolBackend {
  return {
    callTool: (tool, args, options) => bridge.callTool(tool, args, options),
    askUser: async (request, options) => {
      if (!askUser) {
        throw new BridgeError("ask_user_unavailable", "no user channel is attached to this host");
      }
      return await askUser(request, options);
    },
  };
}
