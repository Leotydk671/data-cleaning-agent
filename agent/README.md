# Agent 侧（TypeScript / Pi）

> 状态：2026-11-01。Pi 宿主骨架、PythonBridge（A-lite）、7 个工具的真实接线、假模型端到端和最薄 CLI 已打通；**29 条 Node 测试全绿**，Python 侧 **95 条**。尚未验证真实 LLM 的工具调用兼容性和效果；下一步才是 A2。
> 这里是 Pi 宿主、dq 扩展、CLI、协议与回放夹具的唯一权威位置。不要另建顶层 `host-ts/` 或 `worker-py/`。

## 目录

| 路径 | 放什么 | 状态 |
| :--- | :--- | :--- |
| `src/manifest.ts` | 工具清单唯一来源 + 启动断言 | 已完成 |
| `src/system-prompt.md` | dq 领域系统提示词（含不可信数据与错误处理规则） | 已完成 |
| `src/host.ts` | 会话装配：资源加载、可选模型、工具注入、启动断言 | 已完成 |
| `src/tools.ts` | 7 个工具的 schema 与转发；`ask_user` 留在宿主 | 已完成 |
| `src/python-bridge.ts` | 与 `dq_core` 的唯一通道：起进程、传 JSON、校验回包、宿主审批/状态/回滚 | 已完成 |
| `src/cli.ts` | 最薄人类 CLI：对话、提案审批、`/status`、`/revert`、`/quit`、事件日志 | A1 已完成 |
| `test/inventory.test.ts` | 工具集与提示词的 4 条测试 | 已完成 |
| `test/python-bridge.test.ts` | 桥接层 11 条测试（含宿主回滚） | 已完成 |
| `test/tools.test.ts` | 工具层 7 条测试（含与 Python 的算子表一致性校验） | 已完成 |
| `test/e2e.test.ts` | 假模型端到端 1 条测试 | 已完成 |
| `test/cli.test.ts` | CLI 假模型端到端 4 条测试：拒绝、错哈希、批准后提交/回滚、非 TTY | A1 已完成 |
| `protocol/dq-bridge-v0.md` | `dq.bridge.v0` 字段、错误分层、版本规则 | 已完成 |
| `probe/` | 能力探针、假模型、录制输出 | 已通过，见 `probe/README.md` |
| `fixtures/` | 裁剪后的回放夹具 | 未开始 |

## 不可动摇的约束

- 模型可见工具必须**恰好**是 6 个领域工具 + `ask_user`；Pi 内置工具不得注册。
- 断言必须是“集合相等”，不是“包含”。已实测：Pi 不会拒绝与内置工具同名的自定义工具。
- 约束在宿主层强制，启动时断言失败即拒绝启动；不能只靠系统提示词。
- Agent 的文件根是 `workspace/`，不是仓库根。
- 审批、`revert`、`status`、`publish` 属于宿主语义，不暴露为模型工具。
- **审批 token 永远不跨进程**：只在 Python 进程内部生成并当场消费。
- **`run_id` 与 `--mode` 整场对话不变**：提案按 run 目录存放，策略变更会被 `policy_changed` 拒绝。
- 工具 schema 必须 `additionalProperties: false`：模型多传字段要报错，不能静默忽略。
- 模式名 `review`/`guarded` 与字面直觉相反；对外一律写“逐提案审批档（`review`）”“风险分级档（`guarded`）”，定义见 `../docs/concepts/02-canonical-terms.md`。
- Node 与 npm 依赖只允许写在项目内 `.tools/` 与 `agent/node_modules/`，并全部被 `.gitignore` 排除。

## 运行测试

```powershell
$root = (Get-Location).Path   # 在 data-quality-agent 根目录执行
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
Set-Location "$root\agent"
npm test
```

29 条测试分五组：

- **装配 4 条**：工具集恰好 7 个、系统提示词已替换、多注册 `bash` 被拒、少注册工具被拒。
- **桥接 11 条**：冷启动调用、中文往返、领域错误透传、未知工具被拒、提案跨进程存活并审批提交、guarded 自动提交、宿主状态、宿主回滚、Agent 身份回滚被拒、超时杀进程、缺解释器/配置校验。
- **工具 7 条**：`inspect` 真实返回、错误码透传、`ask_user` 留在宿主、无用户通道时显式失败、`propose_plan` 全链路、schema 拒绝多余字段、TS 算子表与 Python 完全一致。
- **端到端 1 条**：本地假模型驱动一轮，模型上下文里拿到的是 `dq_core` 的真实行。
- **CLI 6 条**：非 TTY fail-closed；拒绝提案不改 HEAD；错误哈希前缀也拒绝；批准后提交、再通过人类 `/revert` 回到提交前 HEAD；批准后的新版本通过 `verify` 断言；`--once` 遇到模型失败返回非零。

Python 侧对应测试：`tests/test_bridge.py`（24 条），其余见 `tests/`。

## 运行最薄 CLI

当前自动验收使用本地假模型，不需要真实 API。CLI 必须运行在交互式终端中；没有 TTY 会以 `tty_required` 退出，不会静默跳过审批。

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
node "$root\agent\src\cli.ts" --help
```

接入真实模型时，需要把模型 provider 和凭据配置放在 `--agent-dir` 指向的目录（默认 `agent/.pi-agent/`），再运行：

```powershell
node "$root\agent\src\cli.ts" `
  --workspace "$root\workspace\my-run" `
  --model "provider/model-id" `
  --mode review `
  --task "检查并修复这个表里的明显数据质量问题"
```

CLI 的审批流程：

1. 模型调用 `propose_plan`，内核在影子目录生成真实预览；
2. CLI 显示内核生成的摘要、风险和 `preview_hash`；
3. 人输入哈希前 6 位才记录“批准”；输入 `n`、空行、错误前缀或 EOF 都拒绝；
4. 模型随后调用 `commit_plan`，宿主用已记录的批准执行提交；模型拿不到 token；
5. 人类可以输入 `/status` 查看状态，或 `/revert <version>` 并再次输入目标版本确认回滚。

事件日志写在 `<workspace>/.state/agent-cli/<run_id>.jsonl`，退出时 CLI 会打印路径。

## 已知小瑕疵

- `src/tools.ts` 从 `typebox` 导入，但 `package.json` 没有直接声明它——目前靠 Pi 的传递依赖被提升到 `node_modules/typebox`，`package-lock.json` 能确定性复现。要彻底干净，需要联网跑一次 `npm install typebox@1.3.27` 更新 lock。
- 真实 LLM 的工具调用兼容性尚未验证；A1 只证明假模型、桥、内核和人工命令的链路。

## 下一步

1. **A2**：把 CLI 的 `mock/mock-1` 换成真实 Claude，用带噪小数据集固定 `review` 跑 3 次；记录提案质量、工具调用失败和人工审批负担。
2. 用同一脚本让 Claude 与 Gemini 各跑 10 次，再决定首轮默认模型；当前倾向 Claude 只是待验证选择。
3. 用 `probe/fixtures/events.jsonl` 裁剪出 `fixtures/`，供回归测试复用。