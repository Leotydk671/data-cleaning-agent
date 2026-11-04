import test from "node:test";
import assert from "node:assert/strict";
import {
  parseInput,
  renderCard,
  renderDecisionsMarkdown,
  renderNote,
  renderWhy,
  validateRequest,
  type ToolCallFact,
} from "../src/question.ts";

const calls = new Map<string, ToolCallFact>([
  ["call_1", { toolCallId: "call_1", tool: "profile", sequence: 1, targets: ["customer_name"] }],
  ["call_2", { toolCallId: "call_2", tool: "set_cell", sequence: 2, targets: ["email"] }],
]);

const base = {
  kind: "ambiguity",
  question: "N/A 算缺失吗？",
  reason: "N/A 占比 12%，与其他缺失标记分布不同",
  checked: ["call_1"],
  options: [
    { label: "视为缺失", effect: "与其它缺失值一致处理", recommended: true },
    { label: "视为合法类别", effect: "保留原值" },
  ],
  default: "keep_as_is",
  blocking: false,
};

function ctx() {
  return { toolCalls: calls, questionIndex: 1 };
}

test("validateRequest accepts a well-formed question", () => {
  const request = validateRequest(base, ctx());
  assert.equal(request.kind, "ambiguity");
  assert.equal(request.options.length, 2);
  assert.equal(request.default, "keep_as_is");
});

test("validateRequest rejects a missing reason", () => {
  assert.throws(() => validateRequest({ ...base, reason: "" }, ctx()), /reason must be/);
});

test("validateRequest rejects a default on a blocking question", () => {
  assert.throws(() => validateRequest({ ...base, blocking: true }, ctx()), /must not declare a default/);
});

test("validateRequest requires a default on a non-blocking question", () => {
  assert.throws(() => validateRequest({ ...base, default: null }, ctx()), /must declare a default/);
});

test("validateRequest rejects a fabricated checked call", () => {
  assert.throws(() => validateRequest({ ...base, checked: ["call_9"] }, ctx()), /did not happen in this run/);
});

test("validateRequest tells the model to cite the exact tool_call_id, not a description", () => {
  assert.throws(
    () => validateRequest({ ...base, checked: ["profile customer_name ev_34f8030eb100"] }, ctx()),
    (error: unknown) => {
      const bridge = error as { message: string; details: { valid_examples?: string[] } };
      assert.match(bridge.message, /exact tool_call_id/);
      assert.deepEqual(bridge.details.valid_examples, ["call_1"]);
      return true;
    },
  );
});

test("validateRequest rejects checked citing a writing tool", () => {
  assert.throws(() => validateRequest({ ...base, checked: ["call_2"] }, ctx()), /read-only tools/);
});

test("validateRequest requires evidence for ambiguity questions", () => {
  assert.throws(() => validateRequest({ ...base, checked: [] }, ctx()), /must cite at least one read-only call/);
});

test("validateRequest requires exactly one recommendation for scope questions", () => {
  assert.throws(
    () => validateRequest({ ...base, kind: "scope", options: [
      { label: "A", effect: "a" },
      { label: "B", effect: "b" },
    ] }, ctx()),
    /exactly one option as recommended/,
  );
});

test("parseInput understands the card commands", () => {
  assert.deepEqual(parseInput("2", 3), { kind: "choose", index: 2 });
  assert.deepEqual(parseInput("why", 3), { kind: "why", index: null });
  assert.deepEqual(parseInput("why 2", 3), { kind: "why", index: 2 });
  assert.deepEqual(parseInput("risk", 3), { kind: "risk" });
  assert.deepEqual(parseInput("note", 3), { kind: "note" });
  assert.deepEqual(parseInput("skip", 3), { kind: "skip" });
  assert.deepEqual(parseInput("", 3), { kind: "empty" });
  assert.deepEqual(parseInput("随便", 3), { kind: "free", text: "随便" });
});

test("renderCard shows the badge, the reason and the other-input row", () => {
  const request = validateRequest(base, ctx());
  const card = renderCard(request, { questionId: "q_001_abcdef", index: 1, toolCalls: calls });
  assert.match(card, /\[主动澄清\]/);
  assert.match(card, /已核查：profile\(call_1\) → customer_name/);
  assert.match(card, /其他（自行输入）/);
  assert.match(card, /不构成授权/);
});

test("a blocking question is badged differently and has no skip", () => {
  const request = validateRequest({ ...base, blocking: true, default: null }, ctx());
  const card = renderCard(request, { questionId: "q_001_abcdef", index: 1, toolCalls: calls });
  assert.match(card, /\[阻塞澄清\]/);
  assert.doesNotMatch(card, /skip=保守回退/);
});

test("renderWhy explains that an answer is not an approval", () => {
  const request = validateRequest(base, ctx());
  const text = renderWhy(request, { questionId: "q_001_abcdef", index: 1, toolCalls: calls }, null);
  assert.match(text, /不是审批/);
  assert.match(text, /保持原样/);
});

test("renderNote records the boundary", () => {
  const request = validateRequest(base, ctx());
  const note = renderNote(request, { questionId: "q_001_abcdef", index: 1, toolCalls: calls }, "q_001_abcdef");
  assert.match(note, /不构成审批/);
  assert.match(note, /N\/A 占比/);
});

test("decisions.md distinguishes a user choice from a conservative fallback", () => {
  const asked = {
    type: "question.asked",
    question_id: "q_001_abcdef",
    kind: "ambiguity",
    blocking: false,
    question: "N/A 算缺失吗？",
    reason: "分布不同",
    checked: ["call_1"],
    options: base.options,
    default: "keep_as_is",
  };
  const answered = renderDecisionsMarkdown([
    asked,
    { type: "question.viewed_reason", question_id: "q_001_abcdef" },
    { type: "question.answered", question_id: "q_001_abcdef", choice_index: 1, choice_label: "视为缺失", source: "user" },
  ], "run_x");
  assert.match(answered, /决定：\*\*1\. 视为缺失\*\*（来源：user）/);
  assert.match(answered, /知情记录：看过理由/);

  const defaulted = renderDecisionsMarkdown([
    asked,
    { type: "question.defaulted", question_id: "q_001_abcdef", default: "keep_as_is" },
  ], "run_x");
  assert.match(defaulted, /这是默认值，不是用户确认/);
});

test("validateRequest accepts a structured domain-bound decision and shows it on the card", () => {
  const request = validateRequest({
    ...base,
    options: [
      { label: "按 0 到 120 处理", effect: "把越界值改为确认过的边界", decision: { column: "age", kind: "domain_bound", lower: 0, upper: 120 } },
      { label: "不改", effect: "保留原值" },
    ],
  }, ctx());
  assert.deepEqual(request.options[0].decision, { column: "age", kind: "domain_bound", lower: 0, upper: 120 });
  const card = renderCard(request, { questionId: "q_001_abcdef", index: 1, toolCalls: calls });
  assert.match(card, /将记录的用户决定/);
  assert.match(card, /列 age/);
  assert.match(card, /下界 0/);
  assert.match(card, /上界 120/);
});

test("validateRequest rejects a malformed decision payload", () => {
  const withOption = (decision: unknown) => validateRequest({
    ...base,
    options: [
      { label: "A", effect: "a", decision },
      { label: "B", effect: "b" },
    ],
  }, ctx());
  assert.throws(() => withOption({ column: "age", kind: "approve_modify" }), /needs a replacement/);
  assert.throws(() => withOption({ column: "age", kind: "domain_bound", lower: 10, upper: 0 }), /must not exceed/);
  assert.throws(() => withOption({ column: "age", kind: "domain_bound", replacement: 1 }), /does not take replacement/);
  assert.throws(() => withOption({ column: "age", kind: "domain_bound", lower: 0, extra: 1 }), /unknown fields/);
});
