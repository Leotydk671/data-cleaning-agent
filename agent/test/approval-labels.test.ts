import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  DEFAULT_EVIDENCE_LABELS,
  describeEvidence,
  loadEvidenceLabels,
  mergeEvidenceLabels,
} from "../src/approval-labels.ts";

test("default labels cover every evidence status", () => {
  for (const status of Object.keys(DEFAULT_EVIDENCE_LABELS)) {
    assert.ok(DEFAULT_EVIDENCE_LABELS[status as keyof typeof DEFAULT_EVIDENCE_LABELS].marker);
  }
});

test("a partial override keeps the other defaults", () => {
  const labels = mergeEvidenceLabels({ required_present: { marker: "X", description: "D {ids}" } });
  assert.equal(labels.required_present.marker, "X");
  assert.equal(labels.not_required.marker, DEFAULT_EVIDENCE_LABELS.not_required.marker);
});

test("unknown status keys and bad shapes are rejected", () => {
  assert.throws(() => mergeEvidenceLabels({ required_present: { marker: "X", description: "D" }, typo: { marker: "Y", description: "D" } }), /未知状态/);
  assert.throws(() => mergeEvidenceLabels({ required_present: { marker: "", description: "D" } }), /marker/);
  assert.throws(() => mergeEvidenceLabels({ required_present: { marker: "X" } }), /description/);
  assert.throws(() => mergeEvidenceLabels([]), /JSON 对象/);
});

test("loading reads UTF-8 JSON and reports invalid JSON with the path", () => {
  const directory = mkdtempSync(join(tmpdir(), "dq-labels-"));
  try {
    const valid = join(directory, "valid.json");
    writeFileSync(valid, JSON.stringify({ not_required: { marker: "不要求", description: "无外部证据" } }), "utf8");
    assert.equal(loadEvidenceLabels(valid).not_required.marker, "不要求");

    const bom = join(directory, "bom.json");
    writeFileSync(bom, "\uFEFF" + JSON.stringify({ unknown: { marker: "?", description: "旧卡片" } }), "utf8");
    assert.equal(loadEvidenceLabels(bom).unknown.marker, "?");

    const invalid = join(directory, "invalid.json");
    writeFileSync(invalid, "{ not json", "utf8");
    assert.throws(() => loadEvidenceLabels(invalid), /不是合法 JSON/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("description placeholders explain empty evidence instead of printing blanks", () => {
  const text = describeEvidence(DEFAULT_EVIDENCE_LABELS.required_present, [], []);
  assert.match(text, /未知类型/);
  assert.match(text, /<none>/);
});
