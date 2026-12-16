import assert from "node:assert/strict";
import test from "node:test";
import type { Terminal } from "@earendil-works/pi-tui";
import { CliEofError } from "../src/cli-errors.ts";
import { createTerminalTheme, stripAnsi } from "../src/terminal-render.ts";
import {
  classifyTerminalOutput,
  createRichTerminalIO,
  describeTerminalPrompt,
} from "../src/terminal-ui.ts";

class FakeTerminal implements Terminal {
  columns = 80;
  rows = 24;
  kittyProtocolActive = false;
  modifyOtherKeysActive = false;
  writes: string[] = [];
  started = false;
  stopped = false;
  #onInput: ((data: string) => void) | null = null;

  start(onInput: (data: string) => void, _onResize: () => void): void {
    this.started = true;
    this.stopped = false;
    this.#onInput = onInput;
  }

  stop(): void {
    this.stopped = true;
    this.#onInput = null;
  }

  send(data: string): void {
    if (!this.#onInput) throw new Error("terminal not started");
    this.#onInput(data);
  }

  write(data: string): void {
    this.writes.push(data);
  }

  restoreOnExit(): void {}
  async drainInput(): Promise<void> {}
  moveBy(): void {}
  hideCursor(): void {}
  showCursor(): void {}
  clearLine(): void {}
  clearFromCursor(): void {}
  clearScreen(): void {}
  setTitle(): void {}
  setProgress(): void {}
}

test("terminal output classifies cards, notices and multi-line blocks", () => {
  assert.deepEqual(
    classifyTerminalOutput("\n== 数据质量变更审批\n风险等级: R3"),
    { kind: "card", cardKind: "approval" },
  );
  assert.deepEqual(
    classifyTerminalOutput("\n== 审批视图回退\n摘要"),
    { kind: "card", cardKind: "fallback" },
  );
  assert.deepEqual(
    classifyTerminalOutput("\n[主动澄清] · 歧义  第 1 个问题"),
    { kind: "card", cardKind: "question" },
  );
  assert.deepEqual(
    classifyTerminalOutput("dq 数据质量智能体（最薄 CLI）\n用法："),
    { kind: "card", cardKind: "help" },
  );
  assert.deepEqual(
    classifyTerminalOutput("工作区: D:/ws\n数据集: ds_demo\nHEAD: v_abc\n版本: 2  事件: 8"),
    { kind: "card", cardKind: "status" },
  );
  assert.deepEqual(
    classifyTerminalOutput("approve：输入 preview_hash 的前 6 位\nn：拒绝"),
    { kind: "card", cardKind: "help" },
  );
  assert.deepEqual(
    classifyTerminalOutput("已提交变更 v_abc。"),
    { kind: "notice", level: "success" },
  );
  assert.deepEqual(
    classifyTerminalOutput("哈希前缀不匹配；还可尝试 2 次。"),
    { kind: "notice", level: "warning" },
  );
  assert.deepEqual(
    classifyTerminalOutput("ERROR cli_usage: 缺少 --model"),
    { kind: "notice", level: "error" },
  );
  assert.deepEqual(
    classifyTerminalOutput("line one\nline two\nline three"),
    { kind: "card", cardKind: "info" },
  );
  assert.deepEqual(
    classifyTerminalOutput("普通提示"),
    { kind: "notice", level: "info" },
  );
});

test("prompt mapping keeps approval semantics and labels", () => {
  const theme = createTerminalTheme(false);
  const main = describeTerminalPrompt("\ndq> ", theme);
  assert.equal(main.prompt, "dq> ");
  assert.equal(main.label, null);
  assert.equal(main.main, true);
  assert.ok(main.hints.some((hint) => hint.keys === "Ctrl+O"));

  const approval = describeTerminalPrompt("审批 > ", theme);
  assert.equal(approval.prompt, "审批 > ");
  assert.equal(approval.label, "审批");
  assert.equal(approval.main, false);
  assert.ok(approval.hints.some((hint) => hint.keys === "s 1"));
  assert.ok(approval.hints.some((hint) => hint.label === "完整卡片"));

  const fallback = describeTerminalPrompt(
    "\n审批（回退视图）：输入 preview_hash 前 6 位 abcdef 表示批准，输入 n 表示拒绝: ",
    theme,
  );
  assert.equal(fallback.label, "回退审批");
  assert.equal(fallback.main, false);

  const answer = describeTerminalPrompt("回答 > ", theme);
  assert.equal(answer.label, "回答");
  assert.ok(answer.hints.some((hint) => hint.keys === "why"));

  const revert = describeTerminalPrompt("回滚会把 HEAD 从 v_a 移到 v_b。再次输入目标版本确认: ", theme);
  assert.equal(revert.label, "回滚确认");
  assert.equal(revert.prompt, "回滚确认 > ");

  const confirm = describeTerminalPrompt("确认 > ", theme);
  assert.equal(confirm.label, "确认");
});

test("rich terminal IO submits input, toggles tool details and restores on close", async () => {
  const terminal = new FakeTerminal();
  const io = createRichTerminalIO(terminal);
  try {
    assert.equal(terminal.started, true);
    assert.ok(terminal.writes.join("").includes("\x1b[?1049h"));
    io.presenter.startBanner({
      workspace: "D:/ws",
      mode: "review",
      model: "deepseek-chat",
      head: "v_abc",
    });
    const answer = io.readLine("\ndq> ");
    terminal.send("hello");
    terminal.send("\r");
    assert.equal(await answer, "hello");
    assert.ok(stripAnsi(io.document.render(80).join("\n")).includes("❯ hello"));

    io.presenter.toolStart({ id: "t1", name: "inspect", args: { columns: ["a", "b"] } });
    io.presenter.toolEnd({
      id: "t1",
      name: "inspect",
      result: { sample: [1, 2], view: { columns: ["a", "b"] } },
      isError: false,
    });
    terminal.send("\x0f");
    assert.equal(io.document.toolDetailsExpanded, true);
    assert.ok(io.document.render(80).join("\n").includes("参数"));
    terminal.send("\x0f");
    assert.equal(io.document.toolDetailsExpanded, false);

    io.stdout.write("\n== 数据质量变更审批\n风险等级: R3\npreview_hash ad007104\n");
    assert.ok(stripAnsi(io.document.render(80).join("\n")).includes("数据质量变更审批"));
  } finally {
    io.close();
  }
  assert.equal(terminal.stopped, true);
  assert.ok(terminal.writes.join("").includes("\x1b[?25h"));
});

test("ctrl+c clears a main prompt draft and cancels approval prompts conservatively", async () => {
  const terminal = new FakeTerminal();
  const io = createRichTerminalIO(terminal);
  try {
    const main = io.readLine("\ndq> ");
    terminal.send("draft");
    terminal.send("\x03");
    terminal.send("\r");
    assert.equal(await main, "");

    const emptyMain = io.readLine("\ndq> ");
    terminal.send("\x03");
    await assert.rejects(emptyMain, (error: unknown) => error instanceof CliEofError);

    const approval = io.readLine("审批 > ");
    terminal.send("ad00");
    terminal.send("\x03");
    await assert.rejects(approval, (error: unknown) => error instanceof CliEofError);
  } finally {
    io.close();
  }
});
