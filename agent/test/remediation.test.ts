import test from "node:test";
import assert from "node:assert/strict";
import { validateRequest, type ToolCallFact } from "../src/question.ts";

const calls = new Map<string, ToolCallFact>([
  ["call_1", { toolCallId: "call_1", tool: "detect", sequence: 1, targets: [] }],
]);

const base = {
  kind: "conflict",
  question: "重复行如何处理？",
  reason: "重复行数需要引擎计算",
  checked: ["call_1"],
  options: [
    { label: "删重复", effect: "按全部列判重并保留第一条", recommended: true },
    { label: "不删", effect: "保留全部行" },
  ],
  default: "keep_as_is",
  blocking: false,
  _dummy: undefined,
};

test("a hand-written count in effect is rejected", () => {
  const request = {
    ...base,
    options: [
      { label: "删重复", effect: "删除 1,060 行后剩 41,269 行", recommended: true },
      { label: "不删", effect: "保留全部行" },
    ],
  };
  assert.throws(() => validateRequest(request, { toolCalls: calls, questionIndex: 1 }), /computed count/);
});

test("an engine estimate is accepted and carried through", () => {
  const request = {
    ...base,
    options: [
      {
        label: "删重复",
        effect: "按全部列判重并保留第一条",
        recommended: true,
        estimate: { op: "drop_duplicates", keys: ["a", "b"], keep: "first" },
      },
      { label: "不删", effect: "保留全部行" },
    ],
  };
  const parsed = validateRequest(request, { toolCalls: calls, questionIndex: 1 });
  assert.deepEqual(parsed.options[0].estimate, { op: "drop_duplicates", keys: ["a", "b"], keep: "first" });
  assert.equal(parsed.options[0].effect, "按全部列判重并保留第一条");
});

test("an estimate with unknown fields is rejected", () => {
  const request = {
    ...base,
    options: [
      {
        label: "删重复",
        effect: "按列判重",
        recommended: true,
        estimate: { op: "drop_duplicates", keys: ["a"], keep: "first", rows: 12 },
      },
      { label: "不删", effect: "保留全部行" },
    ],
  };
  assert.throws(() => validateRequest(request, { toolCalls: calls, questionIndex: 1 }), /unknown fields/);
});
