import assert from "node:assert/strict";
import test from "node:test";
import {
  displayWidth,
  nextApprovalAction,
  parseApprovalView,
  renderApprovalCard,
  renderHelp,
  sanitize,
  type ApprovalState,
  type ApprovalView,
} from "../src/approval-render.ts";

const HASH = "ad007104410af30a9fa0c5930123456789abcdef0123456789abcdef01234567";

function fixture(): ApprovalView {
  return {
    schema_version: 1,
    proposal_id: "prop_ad007104410af30a9fa0c593",
    preview_hash: HASH,
    proposal_summary_sha256: "1".repeat(64),
    target: {
      kind: "workspace_dataset",
      dataset_id: "ds_customers 中文",
      base_version: "v_017f1d0df9e742651ac64fd1",
      writes_to: "workspace_head",
    },
    risk: {
      level: "R3",
      reasons: [{
        code: "text_normalization_merges_values",
        message: "status 的 Active / ACTIVE / active 会合并；合并后无法还原原写法。",
        step_id: "normalize_status",
      }],
      reasons_omitted: 0,
    },
    impact: {
      rows_before: 5,
      rows_after: 5,
      columns_before: 6,
      columns_after: 6,
      cells_before: 30,
      changed_cells: 7,
      removed_rows: 0,
      added_rows: 0,
      removed_columns: [],
      removed_columns_omitted: 0,
      added_columns: [],
      added_columns_omitted: 0,
      changed_cells_by_column: [{ column: "status", count: 3 }],
      changed_cells_by_column_omitted: 0,
    },
    steps: [
      {
        step_id: "normalize_customer_name",
        column: "customer_name",
        op: "normalize_text",
        summary: "去首尾空格",
        changed_cells: 2,
        evidence_ids: [],
      },
      {
        step_id: "normalize_status",
        column: "status",
        op: "normalize_text",
        summary: "去首尾空格 + 转小写",
        changed_cells: 3,
        evidence_ids: [],
      },
    ],
    steps_omitted: 0,
    changes: {
      shown: [
        {
          step_id: "normalize_customer_name",
          row_id: 1,
          column: "customer_name",
          before: { type: "string", text: "  Alice Chen  ", trunc: false },
          after: { type: "string", text: "Alice Chen", trunc: false },
        },
        {
          step_id: "normalize_status",
          row_id: 2,
          column: "status",
          before: { type: "string", text: " Active ", trunc: false },
          after: { type: "string", text: "active", trunc: false },
        },
      ],
      omitted: 5,
    },
    warnings: [{
      code: "text_normalization_merges_values",
      message: "status 的多种写法会合并。",
      step_id: "normalize_status",
    }],
    warnings_omitted: 0,
    diff_ref: { kind: "run_preview", run_id: "run_20261102084551_1039348c" },
  };
}

test("approval view parser accepts v1 and rejects unknown schemas", () => {
  assert.deepEqual(parseApprovalView(fixture()), fixture());
  assert.equal(parseApprovalView({ ...fixture(), schema_version: 2 }), null);
  assert.equal(parseApprovalView({ ...fixture(), changes: null }), null);
  assert.equal(parseApprovalView({ ...fixture(), preview_hash: 7 }), null);
});

test("sanitize covers ANSI, OSC, C1, newlines, bidi and zero-width marks", () => {
  const hostile = "\u001b[31mred\u001b]8;;https://evil\u0007\r\b\n\u009b\u202e\u2066\u200b\ufeff中文";
  const output = sanitize(hostile);
  for (const character of ["\u001b", "\u0007", "\r", "\b", "\n", "\u009b", "\u202e", "\u2066", "\u200b", "\ufeff"]) {
    assert.equal(output.includes(character), false, JSON.stringify(output));
  }
  assert.match(output, /\\u001b/);
  assert.match(output, /\\u000a/);
  assert.match(output, /中文/);
});

test("80 and 120 column cards stay within their width and quote data values", () => {
  const view = fixture();
  view.target.dataset_id = "ds_\u001b[31m\n\u202e";
  view.steps[0].column = "col\nname";
  view.changes.shown[0].before = {
    type: "string",
    text: "  Alice\n\u001b[2J\u202eChen  ",
    trunc: false,
  };
  for (const width of [80, 120]) {
    const card = renderApprovalCard(view, width);
    const lines = card.split("\n").filter((line) => line.length > 0);
    for (const line of lines) {
      assert.ok(displayWidth(line) <= width, `${displayWidth(line)} > ${width}: ${JSON.stringify(line)}`);
      assert.equal(line.includes("\u001b"), false);
      assert.equal(line.includes("\u202e"), false);
    }
    assert.match(card, /变换清单 2\/7/);
    assert.match(card, /"  Alice\\u000a\\u001b\[2J\\u202eChen  "/);
    assert.match(card, /preview_hash ad0071/);
    assert.match(card, /卡片摘要 111111111111/);
    assert.match(card, /批准：输入上面 preview_hash 的前 6 位（本次 ad0071）/);
    assert.match(card, /查看：s 1 看第 1 步/);
    assert.match(card, /d 导出 diff/);
    assert.match(card, /帮助：输入 \?/);
    assert.doesNotMatch(card, /s <n>/);
  }
});

test("the state machine retries, never treats y as approval, and rejects after three mismatches", () => {
  let state: ApprovalState = { attempts: 0 };
  let transition = nextApprovalAction("y", state, HASH, 2);
  assert.equal(transition.action.kind, "invalid");
  assert.equal(transition.state.attempts, 0);

  transition = nextApprovalAction("000000", state, HASH, 2);
  assert.equal(transition.action.kind, "invalid");
  assert.equal(transition.state.attempts, 1);

  state = transition.state;
  transition = nextApprovalAction("000001", state, HASH, 2);
  assert.equal(transition.state.attempts, 2);

  state = transition.state;
  transition = nextApprovalAction("AD0071", state, HASH, 2);
  assert.deepEqual(transition.action, { kind: "approve" });

  state = { attempts: 2 };
  transition = nextApprovalAction("000002", state, HASH, 2);
  assert.deepEqual(transition.action, { kind: "reject", reason: "max_attempts" });
});

test("commands do not consume attempts and help explains non-approval inputs", () => {
  let state: ApprovalState = { attempts: 0 };
  for (const command of ["", "?", "r", "h", "s 1", "s 99", "d", "approve", "好"]) {
    const transition = nextApprovalAction(command, state, HASH, 2);
    assert.equal(transition.state.attempts, 0, command);
    state = transition.state;
  }
  assert.match(renderHelp(), /空行或未知命令不会批准/);
});