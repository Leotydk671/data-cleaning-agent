# CLI：怎么跑、怎么审批、边界是什么

状态：2026-11-02。现在有**两条入口**：

- Python 管理 CLI `dq`：不需要模型，用于初始化、脚本化提案、查看 diff、审批、提交和验证；
- Node/Pi 智能体 CLI `agent/src/cli.ts`：真正和模型对话，模型只能调用 6 个工具（5 个领域工具 + `ask_user`），宿主负责审批、提交、状态和回滚。

本地假模型已通过审批、拒绝、提交、diff 导出和回滚的自动验收。方案 A（宿主审批后直接提交）已在 `a2-run-04` 用 `88API/claude-opus-5-5` 完成一次真人验收；新版短卡片本身还没有用真实模型重跑，`xteristic` 当前因上游 502 不可用。模型配置步骤见 [`model-config.md`](model-config.md)；配置解析成功不等于真实调用成功，一次成功也不等于稳定性已经验收。

## 1. 两条入口的区别

| 入口 | 是否有模型 | 做什么 | 适合谁 |
| :--- | :--- | :--- | :--- |
| `python -m dq_core.cli` / `dq` | 没有 | 初始化工作区、跑固定脚本、审阅和提交提案、校验版本 | 开发者、测试、评测脚本 |
| `node agent/src/cli.ts` | 有 | 自然语言对话 → 模型调用领域工具 → 提案 → 人工审批 → 提交/回滚 | 最终使用者和 Agent 实验 |

Python CLI 是安全内核的管理面；Node CLI 是智能体的交互面。二者都通过同一套 `dq_core` 校验，不各自实现一套数据规则。

## 2. Python 管理 CLI

开发期直接运行模块：

```powershell
python -m dq_core.cli --workspace .dq status
```

安装项目后会得到 `dq` 命令：

```powershell
pip install -e .
dq --workspace .dq status
```

默认工作区是 `.dq`。命令同时支持人类可读输出和 `--json`。

| 命令 | 作用 | 是否改 HEAD |
| :--- | :--- | :--- |
| `init --csv <path>` | 从 CSV 建立工作区、base 版本和 `INIT` 事件 | 否 |
| `status` | 显示 HEAD、版本、事件数、提案和缺少证据生成器的算子 | 否 |
| `propose --script <file> --mode guarded` | 按脚本执行只读工具和 `propose_plan`，生成预览 | 否 |
| `diff <proposal_id>` | 展示经过宿主重新校验的预览、风险、影响和变更清单 | 否 |
| `approve <proposal_id>` | 人类确认预览哈希前缀后，审批并提交 | 是 |
| `commit <proposal_id>` | 提交不需要审批的提案 | 是 |
| `verify [--version v_...] [--assertions file]` | 读断言并校验事件链；不带 `--assertions` 时只校验事件链，输出 `content_verified: false` | 否 |

> `--mode` 的两个值字面直觉与行为相反：`review` 是最严的逐提案审批档，`guarded` 是较松的风险分级档。权威定义见 [`concepts/02-canonical-terms.md`](../concepts/02-canonical-terms.md) 第 1 节；不要按字面猜。

`verify` 的空断言不再算“通过”。模型侧 `verify` 工具和 Python `AgentSession.verify()` 都要求至少一条断言；只有管理 CLI 在不带 `--assertions` 时保留“仅校验事件链”的模式，并明确标成 `content_verified: false`。两者不能混读：事件链完整只说明日志没断，不说明数据内容正确。

Python 管理 CLI 没有回滚命令；回滚是宿主/人类动作，在智能体 CLI 的 `/revert` 中使用，或由宿主代码调用 `HostControl.revert()`。

## 3. 智能体 CLI（Pi + 模型）

必须运行在交互式终端。没有 TTY 时直接报 `tty_required`，不会跳过审批继续执行。

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP

node "$root\agent\src\cli.ts" `
  --workspace "$root\workspace\my-run" `
  --model "provider/model-id" `
  --mode review `
  --task "检查并修复这个表里的明显数据质量问题"
```

参数：

| 参数 | 作用 |
| :--- | :--- |
| `--workspace <path>` | 已初始化的 dq 工作区；默认 `.dq` |
| `--mode review|guarded` | 逐提案审批档（默认）或风险分级档 |
| `--model <provider/model>` | 模型引用；provider 和凭据配置放在 `--agent-dir` |
| `--agent-dir <path>` | 模型/凭据配置目录；默认 `agent/.pi-agent/` |
| `--labels <path>` | 审批卡证据文案配置；默认读 `<agent-dir>/approval-labels.json`，文件不存在时用内置文案 |
| `--python <path>` | dq_core 使用的 Python；默认项目内 `.conda` |
| `--task <text>` | 首个任务；也可以直接写位置参数 |
| `--once` | 只跑首个任务后退出 |
| `--max-questions <n>` | 每次 run 最多问几个非阻塞问题；默认 8，允许 1–50 |
| `--help` | 显示用法 |

会话内的人类命令：

| 命令 | 作用 |
| :--- | :--- |
| `/status` | 显示 HEAD、数据集、版本和事件数；不发给模型 |
| `/revert <version>` | 回滚 HEAD；需要再次输入目标版本确认；不发给模型 |
| `/quit` | 退出 |
| `/help` | 显示帮助 |

出现 `[主动澄清]` 或 `[阻塞澄清]` 时，终端会显示问题、理由、已核查的调用和 2–4 个选项。以下输入只作用于当前问题，不发给模型：

| 输入 | 作用 |
| :--- | :--- |
| `1` … `N` | 选择对应选项 |
| `why` | 查看完整理由、已核查调用和不回答时的后果 |
| `why N` | 只查看第 N 个选项的后果 |
| `risk` | 查看影响范围，以及哪些选项会导向写入 |
| `note` | 把这道题的说明导出为 `<run_id>.<question_id>.explain.md` |
| `skip` | 采用保守回退；阻塞问题不允许 |
| 空行 | 非阻塞：采用保守回退；阻塞：重新提示 |
| 其它文本 | 自由输入；还要再输入 `confirm` 才会记录 |

回答不是审批。即使你选择“删除这一列”，模型仍要调用 `propose_plan`，由你审批具体预览。四类标签、字段和记录格式见 [`../architecture/08-clarification-requests.md`](../architecture/08-clarification-requests.md)。

事件日志写在 `<workspace>/.state/agent-cli/<run_id>.jsonl`，退出时打印路径；同目录的 `<run_id>.decisions.md` 是每个问题的决策摘要。日志记录用户消息、工具调用、澄清问答、审批决定、提交/回滚和退出状态；不记录审批 token，也不记录单元格值。

退出码：

| 码 | 含义 |
| :--- | :--- |
| `0` | 正常退出；`--once` 表示本轮模型任务正常结束 |
| `1` | 运行时失败；`--once` 下模型本轮失败（鉴权、网络、上下文超限等）也返回 1 |
| `2` | 用法或环境错误，例如没有 TTY、缺少 `--model`、参数不合法 |

`--once` 不会把模型失败吞成 0：批次实验和脚本可以直接用退出码判断这一轮是否成功。

### 3.1 跨平台说明（Windows / Linux / macOS）

- **Python 解释器**：`--python` 优先；未指定时 `DQ_PYTHON` 优先，其次项目内 `.conda`（Windows 是 `python.exe`，其他平台是 `bin/python3`），最后才用 PATH 上的 `python`（Windows）或 `python3`（macOS/Linux）。Node 测试更严格：只认 `DQ_PYTHON` 或项目内 `.conda`，都没有就直接报错，避免用错解释器后只看到难懂的 `ModuleNotFoundError`。
- **Node 版本**：需要 22.18 以上（直接运行 TypeScript 依赖类型剥离）。macOS/Linux 建议用 nvm 安装 Node 22；`npm ci` 不要加 `sudo`。
- **macOS 跑测试**：如果 Python 不在项目 `.conda`，先 `export DQ_PYTHON="$(which python3)"`，再在 `agent/` 目录执行 `npm ci && npm test`。
- **diff 查看提示**：Windows 提示 `notepad`，macOS 提示 `open -t`，Linux 提示 `xdg-open`；只打印命令，不自动打开。
- **CI 覆盖**：目前是 Windows + Ubuntu 两个系统；macOS 尚未纳入 CI，Mac 开发者按上面的 `DQ_PYTHON` 方式指定解释器即可。

## 4. 智能体 CLI 的审批流程

方案 A 的核心是：**模型只能提议，不能提交。** 模型没有 `commit_plan` 工具；审批和提交都在宿主侧完成。

风险分级档（`guarded`）只有低风险提案由宿主直接提交；逐提案审批档（`review`）所有提案都停。真正需要审批时：

1. 模型调用 `propose_plan`；内核在影子目录执行，生成真实候选表、diff、影响和 `preview_hash`，正式 HEAD 不变；
2. `propose_plan` 同时返回两份视图：宿主的 `approval_view`（UI 无关的短卡片数据契约）和模型的 `model_view`（白名单精简观察）。CLI 只把前者排版成短卡片，不重新计算风险；模型只收到后者，看不到完整审批摘要、逐步 diff 或卡片细节；
3. 卡片默认显示：数据集、行/列变化、改动单元格比例、步骤、风险原因、少量逐步变更样本、写入目标和 `preview_hash` 前 6 位；
4. 人输入卡片上显示的 `preview_hash` 前 6 位才记录“批准”。`n` / `reject` / `q` 明确拒绝；空行、`y`、`yes`、`ok`、`好`、`approve` 等都不算批准；6 位十六进制前缀输错可重试，最多 3 次，随后自动拒绝；
5. `d` 会让 Python 重新校验完整哈希并导出 UTF-8 diff 文件，CLI 只打印路径和 `notepad` 提示，不自动打开；`s 1` 看第 1 步（换编号看其他步骤），`r` 看风险，`h` 看完整哈希，`?` 看帮助；
6. 批准后，宿主调用 `PythonBridge.approveAndCommit(proposal_id, { expectedPreviewHash, expectedProposalSummarySha256 })`。前一个是完整 64 位 `preview_hash`，后一个绑定用户看到的 view；两者都由 Python 再校验；
7. 如果预览或摘要与批准时不一致，内核分别报 `preview_changed` / `approval_view_stale`，不会提交；
8. 模型只收到 `host_action` 事实记录（`decision`、`committed`、`commit`）；`committed: false` 表示人类拒绝。模型拿不到审批 token，也不能直接调用 `revert` 或修改审批记录。

没有 `--yes`、环境变量开关或管道输入绕过。`review` 下即使只改一个单元格也要走这条流程；`guarded` 下写 `set_cell`、`fill_constant` 这类字面值仍然要审批。

审批界面契约、字段和采样口径见 [`../../agent/protocol/approval-view-v1.md`](../../agent/protocol/approval-view-v1.md)。简单说：**Python 给事实，Node 做终端表现；6 位前缀只证明人看过，完整哈希才是后端校验对象。**

## 5. 脚本格式（Python 管理 CLI）

脚本是给测试和 mock 模型用的固定工具调用序列。它必须走 worker 的 JSON 路径，不能直接调用 Python 函数。

```json
{
  "format": 1,
  "base": "v_0123456789ab",
  "requests": [
    {"tool": "inspect", "args": {"columns": null, "limit": 5}},
    {"tool": "propose_plan", "args": {"plan": {"plan_version": 1, "base_version": "v_0123456789ab", "steps": [], "cannot_express": null, "uncertain": null}}}
  ]
}
```

规则：

- `format` 必须是 `1`；
- `base` 必须等于当前 HEAD，否则报 `stale_script`；
- 只允许 `inspect`、`profile`、`detect`、`propose_plan`、`verify`；
- `commit_plan`、`ask_user`、`bash`、`read`、`write` 和审批字段全部拒绝；
- 未知顶层字段和未知请求字段全部拒绝。

## 6. 威胁模型

审批能保证：

- 人看到的是内核生成并重新校验过的预览摘要，不是模型自述；
- 人确认的是 `preview_hash`；预览被换掉会被拒绝；
- 批准绑定提案、基础版本、输入哈希、策略和预览；
- 模型脚本不能夹带宿主工具或审批 token；
- `ask_user` 的回答不会变成审批；
- 回滚只移动 HEAD，不重写不可变版本，且只能回到祖先版本。

审批不能保证：

- 防同用户恶意进程：对方可以同时改预览、提案和哈希；
- 防读取 `oracle/`：没有 OS 级隔离；
- 防模型社会工程：模型仍可能用 `ask_user` 诱导用户回答“同意”，但这个回答不产生审批；真正批准必须输入预览哈希前缀；
- 防 `ask_user` 的文本诱导用户把哈希前缀粘贴回来；这是当前交互设计仍需在真实模型中观察的风险。

因此不要使用“防篡改”“Agent 无法自批”“CLI 已经安全隔离”这类表述。

## 7. 常见错误

| 错误码 | 含义 | 处理 |
| :--- | :--- | :--- |
| `stale_script` | 脚本 base 与当前 HEAD 不一致 | 重新生成脚本 |
| `host_tool_not_allowed` | 脚本里出现 `ask_user` | 宿主处理，不写进模型脚本 |
| `script_tool_not_allowed` | 脚本里出现 `commit_plan` | 用 `approve` 或 `commit` |
| `tty_required` | 审批/CLI 不在终端里运行 | 在交互式终端重跑 |
| `confirmation_mismatch` | Python 管理 CLI 的哈希前缀确认失败 | 重新查看 diff 后再批准 |
| `approval_required` | 对需要审批的提案直接 `commit` | 走宿主审批流程 |
| `preview_changed` | 批准后预览被替换 | 拒绝本次提交，重新生成提案 |
| `approval_view_stale` | 用户看到的是旧审批摘要 | 重新生成提案，重新阅读卡片 |
| `host_action.committed=false` | 人拒绝了提案（不是错误码，而是工具结果字段） | 不要重试提案；先问用户要改什么 |
| `host_required` | 试图用 Agent 身份回滚 | 回滚只能由宿主/人类命令执行 |
| `invalid_revert` | 回滚字段缺失或格式错误 | 检查 `target_version`、`reason`、`actor` |
| `preview_incomplete` | 预览缺文件、哈希不符或内容被换 | 重新生成提案 |
| `evidence_generator_missing` | 算子缺证据生成器，例如 `convert_unit` | 当前不可用，不要重试 |
