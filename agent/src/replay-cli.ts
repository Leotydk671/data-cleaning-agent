/**
 * Command-line wrapper for deterministic replay.
 *
 * Usage:
 *   node src/replay-cli.ts --workspace <dir> --audit <run.jsonl> [options]
 *
 * This command does not need a model, an API key, a TTY, or stdin. It never
 * approves or commits a proposal.
 */
import { existsSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { replayRun, ReplayError, type ReplayReport } from "./replay.ts";

const HELP = `dq replay：不调用模型，重放一份已记录的智能体工具轨迹。

用法：
  node src/replay-cli.ts --workspace <工作区> --audit <run.jsonl> [选项]

选项：
  --workspace <path>        已初始化的 dq 工作区（必须与记录起点一致）
  --audit <path>            CLI 写出的 JSONL 审计日志
  --python <path>           dq_core 使用的 Python（默认 .conda 或 DQ_PYTHON）
  --allow-truncated-args    允许尝试解析被 40k 截断的参数；解析不了仍失败
  --report <path>           把机器可读报告写到这个路径
  --json                    只向 stdout 输出报告 JSON
  --allow-unverified        有未验证步骤时仍返回 0；默认返回 3
  --help                    显示本帮助

边界：
  - 不调用模型，不读取 stdin；ask_user 的答案来自记录中的 question.* 事件。
  - propose_plan 只重放到预览；遇到 approval.commit 就停止，绝不审批或提交。
  - 重放结束会检查工作区 HEAD 未改变。
`;

function defaultPythonPath(env: NodeJS.ProcessEnv): string {
  const fromEnv = env.DQ_PYTHON?.trim();
  if (fromEnv) return fromEnv;
  const bundled = resolve(
    import.meta.dirname,
    "..",
    "..",
    ".conda",
    process.platform === "win32" ? "python.exe" : "bin/python3",
  );
  if (existsSync(bundled)) return bundled;
  return process.platform === "win32" ? "python" : "python3";
}

interface Options {
  workspace: string;
  audit: string;
  pythonPath: string;
  allowTruncatedArgs: boolean;
  report: string | null;
  json: boolean;
  allowUnverified: boolean;
  help: boolean;
}

function usageError(message: string): never {
  const error = new Error(message) as Error & { usage?: boolean };
  error.usage = true;
  throw error;
}

function parseArgs(argv: string[], env: NodeJS.ProcessEnv = process.env): Options {
  const options: Options = {
    workspace: "",
    audit: "",
    pythonPath: defaultPythonPath(env),
    allowTruncatedArgs: false,
    report: null,
    json: false,
    allowUnverified: false,
    help: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (argument === "--help" || argument === "-h") {
      options.help = true;
    } else if (argument === "--json") {
      options.json = true;
    } else if (argument === "--allow-truncated-args") {
      options.allowTruncatedArgs = true;
    } else if (argument === "--allow-unverified") {
      options.allowUnverified = true;
    } else if (argument === "--workspace" || argument === "--audit" || argument === "--python" || argument === "--report") {
      const value = argv[index + 1];
      if (!value || value.startsWith("--")) usageError(`${argument} 需要一个值`);
      index += 1;
      if (argument === "--workspace") options.workspace = value;
      else if (argument === "--audit") options.audit = value;
      else if (argument === "--python") options.pythonPath = value;
      else options.report = value;
    } else if (argument.startsWith("--workspace=")) {
      options.workspace = argument.slice("--workspace=".length);
    } else if (argument.startsWith("--audit=")) {
      options.audit = argument.slice("--audit=".length);
    } else if (argument.startsWith("--python=")) {
      options.pythonPath = argument.slice("--python=".length);
    } else if (argument.startsWith("--report=")) {
      options.report = argument.slice("--report=".length);
    } else {
      usageError(`未知参数：${argument}`);
    }
  }
  if (!options.help) {
    if (!options.workspace) usageError("缺少 --workspace");
    if (!options.audit) usageError("缺少 --audit");
  }
  return options;
}

function renderReport(report: ReplayReport): string {
  const lines: string[] = [];
  lines.push(report.ok ? "replay 成功" : "replay 完成，但有未验证步骤");
  lines.push(`审计日志: ${report.audit_path}`);
  lines.push(`工作区: ${report.workspace}`);
  lines.push(`HEAD: ${report.head_before}（重放后未改变）`);
  if (report.stop.reason === "approval_commit") {
    lines.push(`停止: 记录中的 approval.commit（序号 ${report.stop.sequence}）；未审批、未提交。`);
  } else if (report.stop.reason === "host_revert") {
    lines.push(`停止: 记录中的 host.revert（序号 ${report.stop.sequence}）；未执行回滚。`);
  } else {
    lines.push("停止: 轨迹结束；未审批、未提交。");
  }
  lines.push(`步骤: ${report.steps.length}`);
  if (report.unverified_steps) lines.push(`未验证步骤: ${report.unverified_steps}`);
  for (const step of report.steps) {
    const proposal = step.proposal_id ? ` proposal=${step.proposal_id}` : "";
    const question = step.question_id ? ` question=${step.question_id}` : "";
    const checks = step.comparisons.length ? ` 比较=${step.comparisons.join(",")}` : "";
    const unverified = step.verified ? "" : ` 未验证=${step.unverified_reasons.join(",")}`;
    lines.push(`  ${step.sequence}. ${step.tool} ${step.status}${proposal}${question}${checks}${unverified}`);
    for (const warning of step.warnings) lines.push(`     注意: ${warning}`);
  }
  for (const warning of report.warnings) lines.push(`注意: ${warning}`);
  return lines.join("\n") + "\n";
}

export async function runReplayCli(
  argv: string[] = process.argv.slice(2),
  env: NodeJS.ProcessEnv = process.env,
): Promise<number> {
  let options: Options;
  try {
    options = parseArgs(argv, env);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    process.stderr.write(`ERROR cli_usage: ${message}\n使用 --help 查看用法。\n`);
    return 2;
  }
  if (options.help) {
    process.stdout.write(HELP);
    return 0;
  }
  try {
    const report = await replayRun({
      workspace: options.workspace,
      auditPath: options.audit,
      pythonPath: options.pythonPath,
      allowTruncatedArgs: options.allowTruncatedArgs,
    });
    if (options.report) {
      writeFileSync(resolve(options.report), JSON.stringify(report, null, 2) + "\n", "utf8");
    }
    process.stdout.write(options.json ? JSON.stringify(report, null, 2) + "\n" : renderReport(report));
    if (!report.ok && !options.allowUnverified) {
      process.stderr.write(
        `有未验证步骤（${report.unverified_steps}）；使用 --allow-unverified 才把它们当作可接受结果。\n`,
      );
      return 3;
    }
    return 0;
  } catch (error) {
    if (error instanceof ReplayError) {
      process.stderr.write(`ERROR ${error.code}: ${error.message}\n`);
      if (Object.keys(error.details).length) {
        process.stderr.write(JSON.stringify(error.details, null, 2) + "\n");
      }
    } else {
      const message = error instanceof Error ? error.message : String(error);
      process.stderr.write(`ERROR ${message}\n`);
    }
    return 1;
  }
}

if (process.argv[1] && resolve(process.argv[1]) === resolve(import.meta.filename)) {
  runReplayCli().then((code) => {
    process.exitCode = code;
  }).catch((error) => {
    process.stderr.write(String(error) + "\n");
    process.exitCode = 1;
  });
}
