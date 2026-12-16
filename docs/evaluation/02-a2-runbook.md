# A2 五次运行手册

> 状态：2026-11-03。目标是得到**可复现的原始记录**，不是刷一个分数。

## 1. 这一轮要回答什么

A2 不是“证明智能体能清洗所有数据”，而是回答四个可观察的问题：

1. 在 review 档、真实模型、同一任务下，工具调用是否稳定？
2. 每次运行需要多少次审批、多少次主动提问？
3. 计划里的证据覆盖情况如何？哪些步骤没有独立证据？
4. 逐列改动了什么？延迟和等待时间大概是多少？

**不设质量分数门槛。** 报告只记录事实；语义正确性仍由人和后续 oracle 评测负责。

## 2. 准备

- 数据：先用 `tests/fixtures/a2-small.csv` 或数据组提供的小样本；不要用 test oracle。
- 模型：`agent/.pi-agent/models.json` 里已配置的真实模型引用，例如 `xteristic/claude-opus-5-5`。
- 终端：必须在真实 TTY 中运行；CLI 会拒绝非 TTY，避免绕过审批。
- 工作区：每次用全新目录；脚本拒绝覆盖已存在的工作区。
- 默认任务文本：`scripts/a2-task-default.txt`（UTF-8）。`scripts/run-a2.ps1` 本身保持纯 ASCII，避免 Windows PowerShell 5.1 把无 BOM 脚本里的中文按 ANSI 读成乱码。

## 3. 一键跑五次

在仓库根目录：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run-a2.ps1 `
  -Csv tests\fixtures\a2-small.csv `
  -Model xteristic/claude-opus-5-5 `
  -Runs 5 `
  -Root .tmp\a2-20261103
```

脚本会：

1. 为每次运行初始化独立工作区；
2. 启动 `agent/src/cli.ts --mode review`；
3. 等你在终端里完成任务并输入 `/quit`；
4. 调用 `scripts/a2_report.py` 生成 `report.json`。

默认任务文件是 `scripts/a2-task-default.txt`。需要换任务时：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run-a2.ps1 -TaskFile scripts\a2-task-default.txt
# 或直接传一段任务文本
powershell -ExecutionPolicy Bypass -File scripts\run-a2.ps1 -Task "只检查，不改数据"
```

**脚本不会代输审批哈希。** 审批必须由人完成；这是 A2 的前提，不是可以自动化的步骤。

## 4. 每次运行怎么做

五次运行必须使用同一个任务文本，并且使用**同一份追问脚本**，否则不能把差异归因于模型稳定性。建议的任务文本：

```text
检查并修复这个表里的明显数据质量问题：先报告证据，再提出最小计划；
不要删除或新增行，除非能说明理由并引用证据。
```

追问脚本固定在 `scripts/a2-followups.txt`，每次运行在初始任务之后按顺序原样输入这四段：

```text
如果还有空白或大小写问题，先报告证据再修；不要新增列。
确认结果，并说明哪些列没有验证。
只报告仍然存在的问题和证据，不要改数据。
如果没有新问题，直接结束；有的话先报告再问是否要改。
```

注意：

- **日期类型转换单独作为一组实验（arm）**，不要混进这五次。它改变列类型、风险和审批负担，和“清洗空白/大小写”不是同一个问题；混在一起会让“哪次更好”无法解释。
- 五次运行之间不要临时改任务、追加要求或替模型做决定；这些都会污染可比性。
- 新日志的 `session.start` 会写 `prompt_sha256` 和 `tool_contract_sha256`；报表头部会显示这两个哈希。五次运行的哈希必须一致，不一致就说明中途改过提示词或工具契约，这组数据作废。
- 采样参数（`temperature` / `top_p`）目前**没有**写入日志；当前 `models.json` 未显式设置，使用 provider 默认值。要做严格复现，得先把它们固定下来并记录，这是已知缺口。
- 遇到 provider 529/502：终端会显示 `模型本轮失败` 或自动重试。报表的 `model_stability` 会记录重试次数和失败回合；`protocol_clean=false` 的槽位**不算**五次里的干净一次，必须换一个新 Root 重跑该槽位。原工作区保留，不要删。
- 模型在正文里口头提问不算 `ask_user`；跑完用 `--prose-questions N` 人工补记。

操作边界：

- 模型问澄清问题时，按第 4.1 节的口径回答；口径就是事先写下的真实判断，中途不要改；
- 审批卡片出现时，先看证据标记，再决定是否输入哈希前缀；
- 拒绝也是有效数据；拒绝后可以继续对话，让模型改计划；
- 不要手工改工作区里的数据或提案文件。

### 4.1 人类决策口径（开跑前固定）

五次运行必须施加同一套人类判断，否则差异无法归因。当前口径：

- `country`：统一为 `US`（ISO 3166-1 alpha-2）。
- `email`：**接受 casefold 为小写**（2026-11-03 起）。
- `status`：统一为 `active`。
- `customer_name`：去首尾空白，合并连续空白。
- `order_date`：不动。日期类型转换是独立 arm。
- 行与列：不增不删。
- 未列出的情况：选不写入、最保守的那个选项。

看到卡片“假设与限制（批准即确认）”里的语义承诺时，先确认它与本表一致，再输入哈希。口径必须在开跑前确定；跑完再改会让这一组不可比，只能记为“口径变更”或整组重跑。

## 5. 报告怎么读

`scripts/a2_report.py` 输出：

- `tools`：工具调用次数、按工具分布、错误数、每次工具耗时；
- `usage`：模型响应报告的输入、输出、缓存读写、reasoning 和总 token；**只记 token，不折算金额**；
- `approvals`：审批决定数、提交数、每个提案的决定；
- `questions`：主动提问和回答数；
- `timing`：本轮墙钟时间和审批等待；
- `proposals`：每个提案的步数、改动单元格、风险、证据状态计数、逐列改动。

补充字段：

- `tools.verify_calls` / `tools.verify_without_assertions`：`verify` 调用总数，以及其中没有声明断言、实际没做内容校验的次数；后者必须按“未做内容验证”读，不能当成通过。
- `usage.status`：`available` 表示至少一条模型响应报告了 usage；`unavailable` 表示响应存在但没有报告；`not_recorded` 表示旧日志完全没有 usage 事件。`missing_responses` 是没报告 usage 的响应数；不要把缺失值估算成 0。
- `usage.reasoning_tokens` 已经包含在 `usage.output_tokens` 里，汇总时不能重复相加。
- `prompt_sha256` / `tool_contract_sha256`：本轮实际使用的提示词和模型可见工具契约的哈希；旧日志为 `<未记录>`。
- 每个提案的 `semantic_commitment_count`、`uncertain_count`、`assumptions_disclosed` 和 `cannot_express`：前者是宿主从算子参数生成的语义承诺条数（确定性），中者是模型自述条数，后者是人在卡片上实际看到的总条数。三者一起看，才能判断“假设”是不是已经变成噪声，以及模型是否愿意主动披露。
- `questions.prose_questions`：模型在正文里口头提出的问题数。**这是人工计数**，不是自动识别；跑完报告后用 `--prose-questions N` 补记。未提供时报告写“未标注”，不会假装成 0。

审批卡片还会单列“假设与限制（批准即确认）”。这一节有两个来源：

1. **宿主生成的语义承诺**（在前）：由内核根据 `op` 与参数拼出，例如“email：casefold 把大小写不同的取值视为同一个值”。它不依赖模型是否记得写 `uncertain`，因此只要计划里有语义操作，这一行一定出现。
2. **模型自述**（在后）：`plan.uncertain` 里写下的假设，以及 `cannot_express` 说明它做不到什么。

这些只是展示，不改变审批哈希；批准即表示你接受这些假设。看到这一节时，先读它，再输入哈希前缀。设计理由见 `docs/architecture/10-semantic-commitments.md`。

证据状态的定义见 `docs/architecture/09-replay-and-evidence.md`。卡片默认标记：

- `已附`（`required_present`）：要求证据且已引用；只说明引用通过了内核校验，不说明证据内容支持结论；
- `缺失!`（`required_missing`）：要求但缺失（正常应在提交前被拒绝）；
- `无需`（`not_required`）：确定性变换，算子不要求外部证据；
- `人工`（`no_independent_evidence`）：直接写入指定值，必须由人判断。

文案可以在 `agent/.pi-agent/approval-labels.json` 或 `--labels <path>` 覆盖，但不改变状态码和审批流程。

## 6. 和回放的关系

每次运行后，可以再用回放器检查工具轨迹：

```powershell
npm --prefix agent run replay -- --workspace <该次工作区的副本> --audit <该次 audit.jsonl>
```

回放成功说明工具轨迹可复现；它不替代 A2 报告，也不替代人工审批记录。含提交的运行只会回放到第一个提交之前。新日志应带 `session.start.head`、结构化 `question.*`、`approval_view_shown.previewHash` 和失败时的 `error_code`；旧式 `ask_user` 会被标成未验证，需要 `--allow-unverified` 才返回 0。

## 7. 不要做的事

- 不要用 `guarded` 档替代 `review` 档来“省审批”；
- 不要让脚本或另一个模型代输批准哈希；
- 不要把五次运行的成功率写成清洗准确率；
- 不要在 test oracle 可见的环境里跑 A2；
- 不要覆盖原始工作区或原始审计日志。
