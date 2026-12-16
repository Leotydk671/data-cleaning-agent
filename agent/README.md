# Agent 侧（TypeScript / Pi）

> 状态：2026-11-02。Pi 宿主骨架、PythonBridge（A-lite）、**5 个领域工具 + `ask_user`** 的真实接线、假模型端到端、最薄 CLI 和审批卡片已打通；**42 条 Node 测试全绿**，Python 侧 **106 条**。`88API/claude-opus-5-5` 已在 `a2-run-04` 完成一次方案 A 真人审批；`xteristic` 当前因上游 502 不可用。
> 这里是 Pi 宿主、dq 扩展、CLI、协议与回放夹具的唯一权威位置。不要另建顶层 `host-ts/` 或 `worker-py/`。

## 目录

| 路径 | 放什么 | 状态 |
| :--- | :--- | :--- |
| `src/manifest.ts` | 工具清单唯一来源 + 启动断言 | 已完成 |
| `src/system-prompt.md` | dq 领域系统提示词（含不可信数据与错误处理规则） | 已完成 |
| `src/host.ts` | 会话装配：资源加载、可选模型、工具注入、启动断言 | 已完成 |
| `src/tools.ts` | 6 个模型可见工具（5 个领域工具 + `ask_user`）的 schema 与转发；`ask_user` 留在宿主 | 已完成 |
| `src/python-bridge.ts` | 与 `dq_core` 的唯一通道：起进程、传 JSON、校验回包、宿主审批/导出 diff/状态/回滚 | 已完成 |
| `src/approval-render.ts` | `approval_view` 解析、终端转义、卡片渲染和审批命令状态机 | B+C 已完成 |
| `src/model-view.ts` | 模型侧 `model_view` 白名单解析与校验；非法或与 proposal 不一致时失败关闭 | 已完成 |
| `src/cli.ts` | 最薄人类 CLI：对话、短卡片审批、`/status`、`/revert`、`/quit`、事件日志 | B+C 已完成 |
| `src/terminal-render.ts` | 富终端文档模型：配色主题、卡片/工具/回答块、安全清洗与宽度约束 | 已完成 |
| `src/terminal-ui.ts` | 真实 TTY 适配：alt-screen、输入栏、`Ctrl+O` 折叠、滚动/搜索/中断接线 | 已完成 |
| `src/cli-errors.ts` | CLI 与终端层共享的 EOF/用法错误类 | 已完成 |
| `test/inventory.test.ts` | 工具集与提示词的 4 条测试 | 已完成 |
| `test/python-bridge.test.ts` | 桥接层 11 条测试（含宿主回滚） | 已完成 |
| `test/tools.test.ts` | 工具层 7 条测试（含与 Python 的算子表一致性校验） | 已完成 |
| `test/e2e.test.ts` | 假模型端到端 1 条测试 | 已完成 |
| `test/approval-render.test.ts` | 审批 view 解析、转义、80/120 列和重试状态机 5 条测试 | B+C 已完成 |
| `test/model-view.test.ts` | model view 白名单、恶意形状、缺失/非法区分、非法代码/计数、顶层对账、非 ASCII ID 7 条测试 | 已完成 |
| `test/cli.test.ts` | CLI 假模型端到端 7 条测试：拒绝、3 次错哈希、批准提交、回滚、diff 导出、非 TTY | B+C 已完成 |
| `test/terminal-render.test.ts` | 终端主题、安全清洗、工具摘要、折叠/展开、卡片语义、摘要层级和宽度约束 17 条测试 | 已完成 |
| `test/terminal-ui.test.ts` | 输出分类、提示符映射、假终端输入/`Ctrl+O`/`Ctrl+C`/退出恢复 4 条测试 | 已完成 |
| `protocol/dq-bridge-v0.md` | `dq.bridge.v0` 字段、错误分层、版本规则 | 已完成 |
| `protocol/approval-view-v1.md` | 审批卡片的数据契约、摘要含义、采样口径、状态机和导出规则 | v1 已完成 |
| `probe/` | 能力探针、假模型、录制输出 | 已通过，见 `probe/README.md` |
| `fixtures/` | 裁剪后的回放夹具 | 未开始 |

## 不可动摇的约束

- 模型可见工具必须**恰好**是 5 个领域工具（`inspect`、`profile`、`detect`、`propose_plan`、`verify`）+ `ask_user`；Pi 内置工具不得注册。
- **模型没有 `commit_plan`**：宿主在预览获批后直接调用 `approveAndCommit`。Python worker 的 `kind=tool` 也不接受提交动词。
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

### 依赖补丁（必看）

仓库里有 `patches/@earendil-works+pi-ai+1.4.0.patch`，只做一件事：把 HTTP `529` 加进 Pi 的可重试状态码。`package.json` 的 `postinstall` 会在 `npm install` / `npm ci` 后自动应用；不要手工改 `node_modules`。

- 全新环境：先 `npm ci`，确认 `patch-package` 输出 `@earendil-works/pi-ai@1.4.0 OK`；
- 升级 Pi：重新生成补丁并复核；补丁打不上时 `postinstall` 会失败，这是有意的；
- 验证：`test/cli.test.ts` 的“529 重试”用例会用一个只返回 529 的假模型确认补丁生效。

35 条测试分六组：

- **装配 4 条**：工具集恰好 6 个、系统提示词已替换、多注册 `bash` 被拒、少注册工具被拒。
- **桥接 11 条**：冷启动调用、中文往返、领域错误透传、未知工具被拒、提案跨进程存活并审批提交、guarded 自动提交、宿主状态、宿主回滚、Agent 身份回滚被拒、超时杀进程、缺解释器/配置校验。
- **工具 7 条**：`inspect` 真实返回、错误码透传、`ask_user` 留在宿主、无用户通道时显式失败、`propose_plan` 全链路、schema 拒绝多余字段、TS 算子表与 Python 完全一致。
- **端到端 1 条**：本地假模型驱动一轮，模型上下文里拿到的是 `dq_core` 的真实行。
- **审批渲染 5 条**：view 解析与未知 schema 回退、ANSI/OSC/双向控制符/零宽字符、80/120 列宽、`y` 不批准、错误重试与 3 次拒绝。
- **CLI 7 条**：非 TTY fail-closed；拒绝提案不改 HEAD；3 次错误哈希后拒绝；批准后提交、再通过人类 `/revert` 回到提交前 HEAD；批准后的新版本通过 `verify` 断言；`d` 只导出并打印路径；`--once` 遇到模型失败返回非零。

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
2. CLI 把内核生成的 `approval_view` 排版成短卡片（风险、影响、变更样本、哈希前缀）；模型只收到精简的 `model_view`；
3. 人输入 `preview_hash` 前 6 位才记录“批准”；`n` / `reject` 明确拒绝；空行、`y`、错误前缀都不会批准，错误前缀最多 3 次；
4. 批准后由**宿主直接调用 `approveAndCommit`** 提交；模型没有提交工具，也拿不到 token；
5. 人类可以输入 `/status` 查看状态，或 `/revert <version>` 并再次输入目标版本确认回滚。

事件日志写在 `<workspace>/.state/agent-cli/<run_id>.jsonl`，退出时 CLI 会打印路径。

### 富终端界面（真实 TTY）

在真实交互式终端（stdin/stdout 均为 TTY）中，CLI 自动进入 alt-screen 富终端模式，并把默认画面收敛为“对话 + 单行工具记录 + 决策摘要卡”：

- **默认信息层级**：工具块折叠为一行（参数摘要 → 结果摘要 · 耗时）；审批卡默认展示风险等级、数据集/行列、影响范围、`preview_hash` 前缀、写入目标、步骤摘要、风险说明、变更样本和单行批准指引，隐藏完整 proposal ID、`base_version`、证据图例和卡片摘要哈希。
- **Ctrl+O 详情**：全局展开/折叠所有工具块的参数和结果详情，以及审批卡的完整技术字段（工具详情单次最多 28 行，其余见事件日志）。
- **动态提示栏**：底部提示随上下文切换（主提示符、审批、回答、确认、运行中）；`propose_plan` 等待人工审批时工具行显示“等待审批…”，审批等待时间不计入工具耗时。
- **低饱和语义色**：卡片外框统一为中性色；风险等级、成功/失败、错误、旧值/新值才使用强调色。
- **滚动与搜索**：`Ctrl+End` 回到底部并跟随最新输出，`Ctrl+Home` 到顶部，`PageUp`/`PageDown` 翻页，鼠标滚轮滚动；`Ctrl+Shift+F` 搜索会话记录；`Ctrl+Up`/`Ctrl+Down` 在用户提问间跳转。
- **输入与中断**：`Ctrl+C` 清空主提示符草稿或按既有 EOF 语义取消当前审批/回答/确认；运行中 `Ctrl+C` 等同于 SIGINT。

管道、重定向或测试注入 IO 时保持纯文本输出，不输出 ANSI；审批仍要求输入 `preview_hash` 前 6 位，颜色和折叠不会改变校验、审计或决策记录。

## 已知小瑕疵

- `src/tools.ts` 从 `typebox` 导入，但 `package.json` 没有直接声明它——目前靠 Pi 的传递依赖被提升到 `node_modules/typebox`，`package-lock.json` 能确定性复现。要彻底干净，需要联网跑一次 `npm install typebox@1.3.27` 更新 lock。
- 方案 A 已在 `a2-run-04` 完成一次真人审批：6 次工具调用无 `commit_plan`，用户输入哈希前缀后宿主提交 `v_d829...`。
- 一次成功只覆盖 5 行合成数据，不等于稳定可用，也不等于清洗质量合格。

## 下一步

1. **A2**：用真实 Claude 跑方案 A 的 `review` 流程，审批哈希必须由用户本人输入；先验收一次，再用带噪小数据集跑 3 次。
2. 用同一脚本让 Claude 与 Gemini 各跑 10 次，再决定首轮默认模型；当前倾向 Claude 只是待验证选择。
3. 用 `probe/fixtures/events.jsonl` 裁剪出 `fixtures/`，供回归测试复用。
