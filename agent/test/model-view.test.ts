import assert from "node:assert/strict";
import test from "node:test";

import { checkModelView, modelViewMatchesProposal, parseModelView, type ProposalTopLevel } from "../src/model-view.ts";

function validView(): Record<string, unknown> {
  return {
    schema_version: 1,
    proposal_id: "prop_" + "a".repeat(24),
    needs_approval: true,
    risk: {
      level: "R3",
      reason_codes: ["text_normalization_merges_values"],
      reasons_omitted: 0,
    },
    summary: "R3 · 3 步 · 修改 7/30 个单元格 · 1 个标记",
    card_sha12: "b".repeat(12),
    target: { dataset_id: "ds_adc18e3eb092", base_version: "v_" + "c".repeat(24) },
    impact: {
      rows_before: 5,
      rows_after: 5,
      columns_before: 6,
      columns_after: 6,
      cells_before: 30,
      changed_cells: 7,
      removed_rows: 0,
      added_rows: 0,
      removed_column_count: 0,
      added_column_count: 0,
    },
    flag_codes: ["text_normalization_merges_values"],
    flag_count: 1,
    flags_omitted: 0,
    steps_total: 3,
  };
}

test("parses and rebuilds only whitelisted fields", () => {
  const raw = validView();
  raw.extra = "drop me";
  raw.summary = "R3\nDROP TABLE";
  const parsed = parseModelView(raw);
  assert.ok(parsed);
  assert.equal(parsed.proposal_id, raw.proposal_id);
  assert.equal(parsed.risk.level, "R3");
  assert.equal(parsed.impact.changed_cells, 7);
  assert.equal(parsed.flag_count, 1);
  assert.equal((parsed as any).extra, undefined);
  assert.match(parsed.summary, /\\u000a/);
});

test("rejects unknown schema versions and types", () => {
  const schema = validView();
  schema.schema_version = 2;
  assert.equal(parseModelView(schema), null);

  const flag = validView();
  flag.needs_approval = "yes";
  assert.equal(parseModelView(flag), null);

  const proposal = validView();
  proposal.proposal_id = "prop_not-hex";
  assert.equal(parseModelView(proposal), null);
});

test("rejects unknown risk levels and bad counts", () => {
  const risk = validView();
  (risk.risk as any).level = "R9";
  assert.equal(parseModelView(risk), null);

  const negative = validView();
  (negative.impact as any).changed_cells = -1;
  assert.equal(parseModelView(negative), null);

  const fractional = validView();
  (fractional.impact as any).removed_rows = 1.5;
  assert.equal(parseModelView(fractional), null);

  const tooMany = validView();
  (tooMany.risk as any).reason_codes = Array.from({ length: 13 }, (_item, index) => `code_${index}`);
  assert.equal(parseModelView(tooMany), null);
});

test("rejects unsafe codes, ids and oversized summaries", () => {
  const code = validView();
  (code.risk as any).reason_codes = ["Bad-Code"];
  assert.equal(parseModelView(code), null);

  const summary = validView();
  summary.summary = "x".repeat(401);
  assert.equal(parseModelView(summary), null);

  const card = validView();
  card.card_sha12 = "not-a-hash";
  assert.equal(parseModelView(card), null);
});

test("distinguishes a missing model view from an invalid one", () => {
  assert.deepEqual(checkModelView(undefined), { state: "missing" });
  for (const raw of [null, [], {}, "x", 7]) {
    assert.deepEqual(checkModelView(raw), { state: "invalid" });
  }
});

test("accepts sanitized non-ASCII dataset ids", () => {
  const raw = validView();
  (raw.target as any).dataset_id = "数据集 A";
  const parsed = parseModelView(raw);
  assert.ok(parsed);
  assert.equal(parsed.target.dataset_id, "数据集 A");
});

test("matches model_view against the authoritative top-level result", () => {
  const parsed = parseModelView(validView());
  assert.ok(parsed);
  const top: ProposalTopLevel = {
    proposal_id: parsed.proposal_id,
    needs_approval: parsed.needs_approval,
    risk: parsed.risk.level,
    proposal_summary_sha256: parsed.card_sha12 + "0".repeat(52),
    dataset_id: parsed.target.dataset_id,
    base_version: parsed.target.base_version,
  };
  assert.equal(modelViewMatchesProposal(parsed, top), true);

  for (const key of ["proposal_id", "needs_approval", "risk", "proposal_summary_sha256", "dataset_id", "base_version"] as const) {
    const broken = { ...top, [key]: key === "needs_approval" ? !top.needs_approval : "mismatch" };
    assert.equal(modelViewMatchesProposal(parsed, broken), false, key);
  }
});
