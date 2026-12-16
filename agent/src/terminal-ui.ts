/**
 * Rich terminal adapter for the dq agent CLI.
 *
 * This is the only module in the presentation layer that knows about the real
 * terminal and process stdin/stdout. It keeps the shell's CliIO contract (writes
 * and readLine) so approval, question and audit semantics stay unchanged while
 * the human sees structured, colourised, scrollable output.
 */
import {
  Input,
  ProcessTerminal,
  ScrollView,
  TuiAltScreen,
  VStack,
  matchesKey,
  truncateToWidth,
  type Component,
  type Focusable,
  type Terminal,
} from "@earendil-works/pi-tui";
import { CliEofError } from "./cli-errors.ts";
import type { CliIO } from "./cli.ts";
import {
  TranscriptDocument,
  createTerminalTheme,
  sanitizeDisplay,
  type BannerInfo,
  type CardKind,
  type CliPresenter,
  type NoticeLevel,
  type TerminalTheme,
  type ToolEndInfo,
  type ToolStartInfo,
} from "./terminal-render.ts";

export interface RichTerminalIO extends CliIO {
  readonly document: TranscriptDocument;
  onInterrupt?: () => void;
}

export interface HintItem {
  keys: string;
  label: string;
}

interface PendingInput {
  resolve: (value: string) => void;
  reject: (error: Error) => void;
  main: boolean;
  input: Input;
}

export interface PromptInfo {
  prompt: string;
  label: string | null;
  placeholder: string;
  main: boolean;
  hints: HintItem[];
}

const MAIN_HINTS: HintItem[] = [
  { keys: "Ctrl+O", label: "详情" },
  { keys: "Ctrl+End", label: "最新" },
  { keys: "Ctrl+Shift+F", label: "搜索" },
  { keys: "/help", label: "命令" },
];

const APPROVAL_HINTS: HintItem[] = [
  { keys: "s 1", label: "步骤" },
  { keys: "r", label: "风险" },
  { keys: "h", label: "完整哈希" },
  { keys: "d", label: "diff" },
  { keys: "Ctrl+O", label: "完整卡片" },
];

const QUESTION_HINTS: HintItem[] = [
  { keys: "?", label: "说明" },
  { keys: "why", label: "理由" },
  { keys: "risk", label: "影响" },
  { keys: "skip", label: "保守回退" },
];

const BUSY_HINTS: HintItem[] = [
  { keys: "Ctrl+C", label: "中止" },
];

const CONFIRM_HINTS: HintItem[] = [
  { keys: "confirm", label: "确认" },
  { keys: "Ctrl+C", label: "取消" },
];

const CANCEL_HINTS: HintItem[] = [
  { keys: "Ctrl+C", label: "取消" },
];

const DEFAULT_HINTS: HintItem[] = [
  { keys: "Ctrl+O", label: "详情" },
];

export type PlainClassification =
  | { kind: "card"; cardKind: CardKind }
  | { kind: "notice"; level: NoticeLevel };

function terminalColumns(): number {
  const columns = process.stdout.columns;
  return typeof columns === "number" && columns > 0 ? columns : 100;
}

function chunkToText(chunk: unknown): string {
  if (typeof chunk === "string") return chunk;
  if (chunk instanceof Uint8Array) return Buffer.from(chunk).toString("utf8");
  return String(chunk);
}

function cardKindForText(text: string): CardKind | null {
  const head = text.replace(/^[\r\n\t ]+/, "");
  if (head.startsWith("== 数据质量变更审批")) return "approval";
  if (head.startsWith("== 审批视图回退")) return "fallback";
  if (/^\[(主动|阻塞)澄清\]/.test(head)) return "question";
  if (head.startsWith("dq 数据质量智能体（最薄 CLI）")) return "help";
  return null;
}

export function classifyTerminalOutput(text: string): PlainClassification {
  const cardKind = cardKindForText(text);
  if (cardKind) return { kind: "card", cardKind };
  if (text.startsWith("工作区:") && text.includes("数据集:") && text.includes("HEAD:")) {
    return { kind: "card", cardKind: "status" };
  }
  if (text.startsWith("approve：") || text.startsWith("数字=选择；")) {
    return { kind: "card", cardKind: "help" };
  }
  if (text.startsWith("[host] 声明核验")) {
    return { kind: "notice", level: "warning" };
  }
  if (/^(ERROR\b|导出失败[:：]?|模型本轮失败[:：]?)/.test(text)) {
    return { kind: "notice", level: "error" };
  }
  if (/^(已拒绝|回滚取消|确认不一致|未批准|哈希前缀不匹配|阻塞问题不能|这是阻塞问题|未记录|这里没有待确认)/.test(text)) {
    return { kind: "notice", level: "warning" };
  }
  if (/^(已提交|已批准|已回滚|已导出|已记录)/.test(text)) {
    return { kind: "notice", level: "success" };
  }
  const lines = text.split("\n");
  if (
    lines.length >= 2 &&
    (/^(风险等级：|步骤|影响范围|本回答只作为|问题说明|preview_hash)/.test(text) || lines.length >= 3)
  ) {
    return { kind: "card", cardKind: "info" };
  }
  return { kind: "notice", level: "info" };
}

export function describeTerminalPrompt(raw: string, theme: TerminalTheme): PromptInfo {
  const clean = raw.replace(/^\r?\n+/, "");
  if (clean.startsWith("dq>")) {
    return {
      prompt: theme.accentBold("dq> "),
      label: null,
      placeholder: "输入任务或 /help…",
      main: true,
      hints: MAIN_HINTS,
    };
  }
  if (clean.startsWith("审批（回退视图）")) {
    return {
      prompt: theme.fallback("回退审批 > "),
      label: "回退审批",
      placeholder: "输入 6 位哈希前缀，或 n 拒绝",
      main: false,
      hints: APPROVAL_HINTS,
    };
  }
  if (clean.startsWith("审批")) {
    return {
      prompt: theme.approval("审批 > "),
      label: "审批",
      placeholder: "输入 6 位哈希前缀，或 n 拒绝",
      main: false,
      hints: APPROVAL_HINTS,
    };
  }
  if (clean.startsWith("回答")) {
    return {
      prompt: theme.questionBold("回答 > "),
      label: "回答",
      placeholder: "编号选择，或 why / risk / skip",
      main: false,
      hints: QUESTION_HINTS,
    };
  }
  if (clean.startsWith("回滚会把 HEAD")) {
    return {
      prompt: theme.warning("回滚确认 > "),
      label: "回滚确认",
      placeholder: "再次输入目标版本",
      main: false,
      hints: CANCEL_HINTS,
    };
  }
  if (clean.startsWith("确认")) {
    return {
      prompt: theme.info("确认 > "),
      label: "确认",
      placeholder: "输入 confirm 以记录",
      main: false,
      hints: CONFIRM_HINTS,
    };
  }
  return {
    prompt: theme.accentBold(sanitizeDisplay(clean.trimEnd()) + " "),
    label: "输入",
    placeholder: "",
    main: false,
    hints: DEFAULT_HINTS,
  };
}

class PromptHost implements Component, Focusable {
  #focused = false;
  #input: Input | null = null;
  #busyLine: string;
  #theme: TerminalTheme;

  constructor(theme: TerminalTheme) {
    this.#theme = theme;
    this.#busyLine = theme.dim("… 初始化中");
  }

  get focused(): boolean {
    return this.#focused;
  }

  set focused(value: boolean) {
    this.#focused = value;
    if (this.#input) this.#input.focused = value;
  }

  setInput(input: Input | null): void {
    this.#input = input;
    if (input) input.focused = this.#focused;
  }

  setBusy(text: string): void {
    this.#input = null;
    this.#busyLine = this.#theme.dim(text);
  }

  invalidate(): void {
    this.#input?.invalidate();
  }

  render(width: number): string[] {
    if (this.#input) return this.#input.render(width);
    return [truncateToWidth(this.#busyLine, Math.max(1, width), "")];
  }

  handleInput(data: string): void {
    if (!this.#input) return;
    this.#input.focused = this.#focused;
    this.#input.handleInput(data);
  }
}

class HintBar implements Component {
  #theme: TerminalTheme;
  #hints: HintItem[] = MAIN_HINTS;

  constructor(theme: TerminalTheme) {
    this.#theme = theme;
  }

  setHints(hints: HintItem[]): void {
    this.#hints = hints;
  }

  invalidate(): void {
    // Hints are rendered on demand from the current prompt context.
  }

  render(width: number): string[] {
    const t = this.#theme;
    const line = this.#hints
      .map((hint) => t.toolDetail(hint.keys) + t.dim(" " + hint.label))
      .join(t.dim("  ·  "));
    return [truncateToWidth(line, Math.max(1, width), "")];
  }
}

export function createRichTerminalIO(terminalOverride?: Terminal): RichTerminalIO {
  const theme = createTerminalTheme(true);
  const document = new TranscriptDocument({ theme });
  const terminal = terminalOverride ?? new ProcessTerminal();
  const tui = new TuiAltScreen(terminal, false, undefined, {
    wheelScrollLines: "auto",
    mouse: true,
    scrollToEndIndicator: () => theme.accentBold(" ↓ 回到最新 · Ctrl+End "),
  });
  const promptHost = new PromptHost(theme);
  const hintBar = new HintBar(theme);
  const dock = new VStack([
    { component: hintBar, basis: "auto", grow: 0, shrink: 1, minSize: 1 },
    { component: promptHost, basis: "auto", grow: 0, shrink: 1, minSize: 1 },
  ]);
  const transcript = new ScrollView(document, {
    follow: "end",
    primary: true,
    overscroll: "chain",
    scrollbar: "auto",
    scrollbarTrackStyle: (text: string) => theme.dim(text),
    scrollbarThumbStyle: (text: string) => theme.accent(text),
  });
  const root = new VStack([
    { component: transcript, basis: 0, grow: 1, shrink: 1, minSize: 1 },
    { component: dock, basis: "auto", grow: 0, shrink: 1, minSize: 1 },
  ]);
  tui.setLayoutRoot(root);
  tui.setFocus(promptHost);

  let closed = false;
  let started = false;
  let pending: PendingInput | null = null;
  let pendingPlain = "";
  let flushScheduled = false;

  const refresh = (force = false): void => {
    if (!closed) tui.requestRender(force);
  };

  const flushPlain = (): void => {
    if (!pendingPlain) return;
    const raw = pendingPlain;
    pendingPlain = "";
    const text = raw.trim();
    if (!text) return;
    const decision = classifyTerminalOutput(text);
    if (decision.kind === "card") document.addCard(decision.cardKind, text);
    else document.addNotice(text, decision.level);
    refresh();
  };

  const scheduleFlush = (): void => {
    if (flushScheduled || closed) return;
    flushScheduled = true;
    queueMicrotask(() => {
      flushScheduled = false;
      if (!closed) flushPlain();
    });
  };

  const writeStdoutChunk = (chunk: unknown): void => {
    if (closed) return;
    const text = chunkToText(chunk);
    if (!text) return;
    const cardKind = cardKindForText(text);
    if (cardKind) {
      flushPlain();
      document.addCard(cardKind, text);
      refresh();
      return;
    }
    pendingPlain += text;
    scheduleFlush();
  };

  const stdout = {
    write(chunk: unknown): boolean {
      writeStdoutChunk(chunk);
      return true;
    },
    get columns(): number {
      return terminalColumns();
    },
    get rows(): number {
      return process.stdout.rows ?? 30;
    },
    get isTTY(): boolean {
      return true;
    },
  } as unknown as NodeJS.WritableStream;

  const stderr = {
    write(chunk: unknown): boolean {
      if (!closed) {
        const text = chunkToText(chunk).trim();
        if (text) {
          flushPlain();
          document.addNotice(text, "error");
          refresh();
        }
      }
      return true;
    },
    get columns(): number {
      return terminalColumns();
    },
    get isTTY(): boolean {
      return true;
    },
  } as unknown as NodeJS.WritableStream;

  const readLine = (rawPrompt: string): Promise<string> => {
    flushPlain();
    if (closed) return Promise.reject(new CliEofError());
    if (pending) return Promise.reject(new CliEofError());
    const info = describeTerminalPrompt(rawPrompt, theme);
    hintBar.setHints(info.hints);
    const input = new Input({
      prompt: info.prompt,
      placeholder: info.placeholder,
      placeholderStyle: (text: string) => theme.dim(text),
    });
    return new Promise<string>((resolve, reject) => {
      const entry: PendingInput = { resolve, reject, main: info.main, input };
      pending = entry;
      input.onSubmit = (value: string): void => {
        if (pending !== entry) return;
        pending = null;
        if (info.main) {
          if (value.trim()) document.addUser(value);
        } else {
          document.addInput(info.label ?? "输入", value);
        }
        hintBar.setHints(BUSY_HINTS);
        promptHost.setBusy("… 运行中");
        refresh(true);
        resolve(value);
      };
      input.onEscape = (): void => {
        if (pending !== entry) return;
        input.setValue("");
        refresh(true);
      };
      promptHost.setInput(input);
      tui.setFocus(promptHost);
      tui.requestRender(true);
    });
  };

  const close = (): void => {
    if (closed) return;
    flushPlain();
    closed = true;
    pending = null;
    promptHost.setInput(null);
    if (started) {
      started = false;
      try {
        tui.stop();
      } catch {
        // Terminal cleanup must never hide the shell's own exit reason.
      }
    }
  };

  const handleSigint = (): void => {
    if (closed) return;
    flushPlain();
    closed = true;
    pending = null;
    if (started) {
      started = false;
      try {
        tui.stop();
      } catch {
        // Process is exiting; the TuiBase exit handler remains the last resort.
      }
    }
  };

  const presenter: CliPresenter = {
    startBanner(info: BannerInfo): void {
      flushPlain();
      document.addBanner(info);
      refresh();
    },
    userMessage(text: string): void {
      flushPlain();
      document.addUser(text);
      refresh();
    },
    assistantDelta(delta: string): void {
      flushPlain();
      document.assistantDelta(delta);
      refresh();
    },
    assistantEnd(): void {
      document.assistantEnd();
      refresh();
    },
    toolStart(info: ToolStartInfo): void {
      flushPlain();
      document.toolStart(info);
      refresh();
    },
    toolEnd(info: ToolEndInfo): void {
      flushPlain();
      document.toolEnd(info);
      refresh();
    },
    notice(text: string, level?: NoticeLevel): void {
      flushPlain();
      document.addNotice(text, level ?? "info");
      refresh();
    },
    turnSettled(aborted: boolean): void {
      flushPlain();
      document.turnSettled(aborted);
      refresh();
    },
  };

  const rich: RichTerminalIO = {
    stdout,
    stderr,
    isTTY: true,
    readLine,
    close,
    handleSigint,
    presenter,
    document,
  };

  tui.addInputListener((data: string) => {
    if (closed) return { consume: true };
    if (matchesKey(data, "ctrl+o")) {
      const expanded = document.toggleToolDetails();
      refresh(true);
      tui.flash(expanded ? "详情：展开（Ctrl+O 折叠）" : "详情：折叠（Ctrl+O 展开）");
      return { consume: true };
    }
    if (matchesKey(data, "ctrl+c")) {
      if (pending) {
        const current = pending;
        if (current.main && current.input.getValue().length > 0) {
          current.input.setValue("");
          refresh(true);
          tui.flash("已清空输入");
          return { consume: true };
        }
        pending = null;
        hintBar.setHints(BUSY_HINTS);
        promptHost.setBusy("… 正在处理");
        refresh(true);
        current.reject(new CliEofError());
        return { consume: true };
      }
      if (typeof rich.onInterrupt === "function") rich.onInterrupt();
      return { consume: true };
    }
    if (matchesKey(data, "ctrl+d")) {
      if (pending && pending.input.getValue().length === 0) {
        const current = pending;
        pending = null;
        hintBar.setHints(BUSY_HINTS);
        promptHost.setBusy("… 正在处理");
        refresh(true);
        current.reject(new CliEofError());
        return { consume: true };
      }
      return undefined;
    }
    return undefined;
  });

  started = true;
  try {
    tui.start();
  } catch (error) {
    started = false;
    try {
      tui.stop();
    } catch {
      // Keep the original start failure.
    }
    throw error;
  }
  return rich;
}
