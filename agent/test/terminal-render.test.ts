import assert from "node:assert/strict";
import test from "node:test";
import { visibleWidth } from "@earendil-works/pi-tui";
import {
  TranscriptDocument,
  createTerminalTheme,
  sanitizeDisplay,
  stripAnsi,
  summarizeArgs,
  summarizeToolResult,
  unwrapToolResult,
} from "../src/terminal-render.ts";

test("theme colours can be enabled or disabled globally", () => {
  const enabled = createTerminalTheme(true);
  const disabled = createTerminalTheme(false);
  assert.match(enabled.accent("dq"), /\x1b\[/);
  assert.equal(stripAnsi(enabled.accent("dq")), "dq");
  assert.equal(disabled.accent("dq"), "dq");
  assert.equal(disabled.risk("R3", "R3"), "R3");
});

test("sanitizeDisplay escapes terminal controls, bidi and zero-width marks", () => {
  const raw = "A\x1b[31m红\x1b[0m\u202Eevil\u200B\u0007\u009b";
  const clean = sanitizeDisplay(raw);
  assert.equal(clean.includes("\x1b"), false);
  assert.equal(clean.includes("\u202e"), false);
  assert.equal(clean.includes("\u200b"), false);
  assert.equal(clean.includes("\u0007"), false);
  assert.match(clean, /\\u001b\[31m/);
  assert.match(clean, /\\u202e/);
  assert.match(clean, /\\u200b/);
  assert.equal(sanitizeDisplay("a\tb\r\nc"), "a  b\nc");
});

test("tool argument summaries stay compact for each dq tool", () => {
  assert.equal(
    summarizeArgs("inspect", { columns: ["a", "b", "c", "d"], limit: 20 }),
    "列 a, b, c +1",
  );
  assert.equal(
    summarizeArgs("profile", { column: "amount", keys: ["id", "date"], sentinels: [0, null] }),
    "列 amount · 键 id, date · 哨兵 2 个",
  );
  assert.equal(summarizeArgs("detect", { k: 5 }), "全表扫描 · k=5");
  assert.equal(
    summarizeArgs("propose_plan", {
      plan: {
        steps: [
          { op: "drop_duplicates", column: "id" },
          { op: "normalize_text", column: "status" },
        ],
      },
    }),
    "2 步 · drop_duplicates / normalize_text · 列 id, status",
  );
  assert.equal(
    summarizeArgs("verify", { assertions: [{ kind: "no_nulls" }, { kind: "unique" }, { kind: "range" }] }),
    "3 条断言 · no_nulls / unique / range",
  );
  assert.equal(
    summarizeArgs("ask_user", { kind: "ambiguity", question: "N/A 算缺失吗？" }),
    "歧义 · N/A 算缺失吗？",
  );
  assert.equal(summarizeArgs("unknown", { alpha: 1 }), '{"alpha":1}');
});

test("tool results unwrap Pi envelopes and produce one-line summaries", () => {
  const inspect = {
    content: [{ type: "text", text: JSON.stringify({
      sample: [{ id: 1 }, { id: 2 }],
      view: { columns: ["id", "email", "amount"] },
    }) }],
  };
  assert.deepEqual(unwrapToolResult({ content: [{ type: "text", text: "{\"ok\":true}" }] }), { ok: true });
  assert.equal(summarizeToolResult("inspect", inspect), "2 行样本 · 3 列");
  assert.equal(
    summarizeToolResult("profile", { details: { result: { columns: { a: {}, b: {} }, evidence_ids: ["e1", "e2"] } } }),
    "2 列统计 · 2 项证据",
  );
  assert.equal(
    summarizeToolResult("detect", { detection_scope: { finding_count: 4, unresolved_finding_count: 1 } }),
    "4 项发现 · 1 项待处理",
  );
  assert.equal(
    summarizeToolResult("verify", { results: [{ ok: true }, { ok: false }, { passed: false }] }),
    "1/3 通过 · 2 项失败",
  );
  assert.equal(
    summarizeToolResult("ask_user", { answer: "1. 视为缺失", source: "user" }),
    "已记录：1. 视为缺失",
  );
});

test("propose_plan summaries distinguish commit, rejection and pending proposals", () => {
  const committed = summarizeToolResult("propose_plan", {
    risk: "R2",
    host_action: {
      decision: "approved",
      committed: true,
      commit: { version: "v_1234567890abcdef" },
    },
  });
  assert.equal(committed, "已提交");
  assert.equal(
    summarizeToolResult("propose_plan", { risk: "R1", host_action: { decision: "rejected" } }),
    "已拒绝 · 风险 R1",
  );
  assert.equal(
    summarizeToolResult("propose_plan", { risk: "R0", host_action: { decision: "approved" } }),
    "已批准 · 风险 R0",
  );
  assert.equal(
    summarizeToolResult("propose_plan", { host_action: {} }),
    "提案已返回",
  );
});

test("tool errors prefer structured codes and keep long output bounded", () => {
  assert.equal(
    summarizeToolResult("inspect", { code: "boom", message: "炸了" }, true),
    "boom: 炸了",
  );
  assert.equal(
    summarizeToolResult("inspect", {
      content: [{ type: "text", text: "ERROR bad thing\nmore detail" }],
    }, true),
    "bad thing",
  );
  assert.equal(summarizeToolResult("inspect", {}, true), "工具执行失败");
});

test("tool blocks collapse to one line and expand with Ctrl+O state", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.addBanner({ workspace: "D:/ws", mode: "guarded", model: "deepseek-chat", head: "abcdef123456" });
  doc.addUser("检查 orders");
  doc.toolStart({ id: "call_1", name: "profile", args: { column: "amount", keys: ["id", "date"] } });

  let lines = doc.render(80);
  assert.ok(lines.some((line) => line.includes("▸") && line.includes("profile") && line.includes("运行中")));
  const countWhileRunning = doc.blockCount;
  doc.toolEnd({
    id: "call_1",
    name: "profile",
    result: { columns: { amount: {}, id: {}, date: {} }, evidence_ids: ["e1"] },
    isError: false,
  });
  assert.equal(doc.blockCount, countWhileRunning);
  assert.equal(doc.toolDetailsExpanded, false);
  lines = doc.render(80);
  assert.ok(lines.some((line) => line.includes("✓") && line.includes("profile") && line.includes("3 列统计")));
  assert.equal(lines.some((line) => line.includes("参数")), false);
  assert.equal(doc.toggleToolDetails(), true);
  lines = doc.render(80);
  assert.ok(lines.some((line) => line.includes("▾") && line.includes("profile")));
  assert.ok(lines.some((line) => line.includes("参数")));
  assert.ok(lines.some((line) => line.includes("结果")));
  assert.ok(lines.some((line) => line.includes("amount")));
  assert.equal(doc.toggleToolDetails(), false);
  lines = doc.render(80);
  assert.equal(lines.some((line) => line.includes("参数")), false);
});

test("expanded tool details are bounded and point to the event log", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false), showToolDetails: true });
  const huge: Record<string, string> = {};
  for (let index = 0; index < 60; index += 1) huge["key_" + index] = "value_" + index;
  doc.toolStart({ id: "call_big", name: "profile", args: huge });
  doc.toolEnd({ id: "call_big", name: "profile", result: huge, isError: false });
  const text = doc.render(100).join("\n");
  assert.match(text, /其余见事件日志/);
  const detailRows = doc.render(100).filter((line) => line.includes("│") || line.includes("└"));
  assert.ok(detailRows.length <= 29, "detail rows should be capped near 28");
});

test("approval and question cards keep their original semantic wording", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(true) });
  doc.addCard(
    "approval",
    "\n== 数据质量变更审批\n风险等级: R3\npreview_hash ad007104410af30a\n批准：输入 preview_hash 前 6 位。\n",
  );
  doc.addCard(
    "question",
    "\n[主动澄清] · 歧义  第 1 个问题\n\n问题：N/A 算缺失吗？\n  1. 视为缺失（推荐）\n  2. 视为合法类别\n",
  );
  doc.addCard("status", "工作区: D:/ws\n数据集: ds_demo\nHEAD: v_abc\n版本: 2  事件: 8");
  doc.addCard("help", "dq 数据质量智能体（最薄 CLI）\n用法：\n  /status 显示 HEAD");
  const plain = stripAnsi(doc.render(90).join("\n"));
  for (const expected of [
    "数据质量变更审批",
    "风险等级: R3",
    "preview_hash ad007104410af30a",
    "[主动澄清]",
    "视为缺失（推荐）",
    "工作区: D:/ws",
    "HEAD: v_abc",
    "dq 数据质量智能体（最薄 CLI）",
  ]) {
    assert.ok(plain.includes(expected), "missing: " + expected);
  }
});

test("approval cards default to decision summary and expand technical details", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(true) });
  doc.addCard(
    "approval",
    [
      "== 数据质量变更审批  prop_bc10f9cb42fadbc5050643b9 ==================== 风险 R3 ==",
      "数据集 ds_demo   行 2→2   列 2→2",
      "影响 1/4 单元格 (25%)   preview_hash bc10f9…（h 查看完整）",
      "写入 workspace_head   base_version v_9065393c10648f471db483e0",
      "-".repeat(100),
      "步骤  列                    操作                                       证据    改动",
      '1     "note"                写入指定值                                 人工    1',
      "      证据标记：已附=已附证据未核实真伪；缺失!=要求但缺失；人工=人工指定值；无需=确定性变换",
      "-".repeat(100),
      "风险  literal_write_requires_approval",
      "      直接写入常量没有独立证据支撑，必须人工确认。",
      "-".repeat(100),
      "变换清单 1/1",
      '  r1  "note"  "x"  →  "changed"',
      "-".repeat(100),
      "卡片摘要 546da96c91ba（仅供核对，不是批准凭证）",
      "批准：输入上面 preview_hash 的前 6 位（本次 bc10f9）",
      "拒绝：输入 n 或 reject；帮助：输入 ?",
      "查看：s 1 看第 1 步；r 看风险；h 看完整哈希；d 导出 diff",
    ].join("\n"),
  );
  const rendered = doc.render(116);
  const plain = stripAnsi(rendered.join("\n"));
  assert.ok(plain.includes("◆ 数据质量变更审批"));
  assert.ok(plain.includes("风险 R3"));
  assert.ok(plain.includes("数据集 ds_demo"));
  assert.ok(plain.includes("影响 1/4 单元格 (25%)"));
  assert.ok(plain.includes("preview_hash bc10f9…"));
  assert.ok(plain.includes("写入 workspace_head"));
  assert.ok(plain.includes('"note"  写入指定值  证据 人工  1 格'));
  assert.ok(plain.includes("literal_write_requires_approval"));
  assert.ok(plain.includes("直接写入常量没有独立证据支撑"));
  assert.ok(plain.includes('"x"  →  "changed"'));
  assert.ok(plain.includes("批准：输入 preview_hash 前 6 位（本次 bc10f9）"));
  assert.ok(plain.includes("─".repeat(20)));
  assert.equal(plain.includes("-".repeat(100)), false);
  for (const hidden of ["prop_bc10f9cb42fadbc5050643b9", "base_version", "卡片摘要", "证据标记：", "查看：s 1"]) {
    assert.equal(plain.includes(hidden), false, "default card should hide: " + hidden);
  }
  assert.ok(rendered.some((line) => line.includes('\x1b[38;5;167m"x"\x1b[39m')));
  assert.ok(rendered.some((line) => line.includes('\x1b[38;5;108m"changed"\x1b[39m')));
  for (const line of rendered) {
    assert.ok(visibleWidth(line) <= 116);
  }

  assert.equal(doc.toggleToolDetails(), true);
  const expandedRendered = doc.render(116);
  const expanded = stripAnsi(expandedRendered.join("\n"));
  for (const expected of ["prop_bc10f9cb42fadbc5050643b9", "base_version", "卡片摘要", "证据标记："]) {
    assert.ok(expanded.includes(expected), "expanded card should include: " + expected);
  }
  for (const line of expandedRendered) {
    assert.ok(visibleWidth(line) <= 116);
  }
});

test("approval summary compacts unchanged dimensions and hides wrapped evidence legend lines", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.addCard(
    "approval",
    [
      "== 数据质量变更审批  prop_bc10f9cb42fadbc5050643b9 ==================== 风险 R3 ==",
      "数据集 ds_demo   行 2→3   列 2→2",
      "影响 2/6 单元格 (33%)   preview_hash bc10f9…（h 查看完整）",
      "写入 workspace_head   base_version v_9065393c10648f471db483e0",
      "-".repeat(100),
      "步骤  列                    操作                                       证据    改动",
      '1     "note"                写入指定值                                 人工    2',
      "      证据标记：已附=已附证据未核实真伪；缺失!=要求但缺失；人工=人工指定值；",
      "      无需=确定性变换",
      "-".repeat(100),
      "风险  literal_write_requires_approval",
      "      直接写入常量没有独立证据支撑，必须人工确认。",
      "-".repeat(100),
      "变换清单 1/1",
      '  r1  "note"  "x"  →  "changed"',
      "-".repeat(100),
      "批准：输入上面 preview_hash 的前 6 位（本次 bc10f9）",
    ].join("\n"),
  );
  const plain = stripAnsi(doc.render(100).join("\n"));
  assert.ok(plain.includes("数据集 ds_demo   行 2→3   列 2"));
  assert.ok(plain.includes("风险  literal_write_requires_approval"));
  assert.equal(plain.includes("无需=确定性变换"), false);
  assert.equal(plain.includes("证据标记："), false);
  assert.equal(plain.includes("base_version"), false);
  assert.equal(doc.toggleToolDetails(), true);
  assert.ok(stripAnsi(doc.render(100).join("\n")).includes("无需=确定性变换"));
});

test("pending approvals pause the tool line and suppress provisional approval chatter", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.toolStart({ id: "p1", name: "propose_plan", args: { plan: { steps: [{ op: "set_cell" }] } } });
  doc.addCard("approval", "\n== 数据质量变更审批\n风险等级: R3\npreview_hash ad007104410af30a\n批准：输入前 6 位。\n");
  let text = stripAnsi(doc.render(100).join("\n"));
  assert.ok(text.includes("propose_plan"));
  assert.ok(text.includes("等待审批…"));

  doc.addInput("审批", "ad0071");
  assert.equal(stripAnsi(doc.render(100).join("\n")).includes("等待审批…"), false);
  doc.addNotice("已批准；宿主将用完整 preview_hash 提交。", "success");
  assert.equal(stripAnsi(doc.render(100).join("\n")).includes("宿主将用完整"), false);
  doc.addNotice("已提交：v_abc（风险 R3）", "success");
  assert.ok(stripAnsi(doc.render(100).join("\n")).includes("✓ 已提交：v_abc"));
});

test("question cards hide routine command cheat-sheet from the main card", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.addCard(
    "question",
    "\n[主动澄清] · 歧义 第 1 个问题\n问题：采用哪种口径？\n  1. 视为缺失（推荐）\n数字=选择  why=理由  risk=影响  skip=保守回退\n",
  );
  const text = stripAnsi(doc.render(90).join("\n"));
  assert.ok(text.includes("采用哪种口径？"));
  assert.ok(text.includes("视为缺失（推荐）"));
  assert.equal(text.includes("数字=选择"), false);
});

test("assistant text streams inside one block and ends with a cursor-free frame", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.addUser("看看数据");
  doc.assistantDelta("先检查 ");
  doc.assistantDelta("`orders` 表。");
  let lines = doc.render(80);
  assert.equal(doc.blockCount, 2);
  assert.ok(lines.some((line) => line.includes("◆ dq")));
  assert.ok(lines.some((line) => line.includes("先检查 orders 表。▌")));
  doc.assistantEnd();
  lines = doc.render(80);
  assert.equal(lines.some((line) => line.includes("▌")), false);
  assert.ok(lines.some((line) => line.includes("先检查 orders 表。")));
});

test("input receipts, notices and aborted turns render with distinct markers", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  doc.addInput("审批", "ad0071");
  doc.addInput("回答", "");
  doc.addNotice("已提交变更。", "success");
  doc.addNotice("本轮已中止", "warning");
  const text = doc.render(80).join("\n");
  assert.ok(text.includes("↳ 审批  ad0071"));
  assert.ok(text.includes("↳ 回答  （空）"));
  assert.ok(text.includes("✓ 已提交变更。"));
  assert.ok(text.includes("! 本轮已中止"));
});

test("every rendered line fits the requested width with CJK and ANSI styling", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(true) });
  doc.addBanner({
    workspace: "C:/Users/测试/非常长的数据质量工作区/orders_2026",
    mode: "逐提案审批档（review）",
    model: "deepseek/deepseek-chat-with-a-long-name",
    head: "0123456789abcdef0123456789abcdef",
  });
  doc.addUser("请检查订单表里的客户姓名、邮箱、金额以及状态字段是否存在缺失、重复或格式不一致。\n第二行包含 `code` 与中文。");
  doc.toolStart({
    id: "t1",
    name: "inspect",
    args: { columns: ["customer_name", "email", "amount", "status"], limit: 20 },
  });
  doc.toolEnd({ id: "t1", name: "inspect", result: { sample: new Array(5).fill({ id: 1 }), view: { columns: ["a", "b"] } }, isError: false });
  doc.assistantDelta("**结论**：字段 `email` 有 3 行格式异常。\n\n- 建议先 profile\n- 再 propose_plan");
  doc.assistantEnd();
  doc.addCard("question", "\n[阻塞澄清] · 冲突  第 1 个问题\n问题：" + "很长的中文问题".repeat(12) + "\n  1. 选项一（推荐）\n  2. 选项二\n");
  doc.addNotice("这是一条很长的提示：".repeat(10), "warning");
  for (const width of [40, 80, 120]) {
    for (const line of doc.render(width)) {
      assert.ok(visibleWidth(line) <= width, `line exceeds ${width}: ${visibleWidth(line)} ${JSON.stringify(stripAnsi(line))}`);
    }
  }
});

test("render output is invalidated when the document changes", () => {
  const doc = new TranscriptDocument({ theme: createTerminalTheme(false) });
  const first = doc.render(60);
  assert.deepEqual(first.map(stripAnsi), []);
  doc.addNotice("one", "info");
  const second = doc.render(60);
  assert.equal(second.length, 1);
  doc.addNotice("two", "success");
  const third = doc.render(60);
  assert.equal(doc.blockCount, 2);
  assert.equal(third.length, 3);
});
