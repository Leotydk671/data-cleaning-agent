# 结构化澄清请求：主动提问、选项与决策记录

> 状态：**核心机制已实现**（2026-11-03），当前入口是 CLI。未实现：replay 覆盖、桌面端、软信号统计、行级相关性、阻塞问题总量上限、`kind` 贴切性校验、自由输入的语义复述；完整清单见 7.3。不改变 Python 内核与审批链路。  
> 代码：`agent/src/question.ts`、`agent/src/cli.ts`、`agent/src/tools.ts`、`agent/src/system-prompt.md`。  
> 测试：Node 59 项、Python 106 项通过。关键硬规则有对应测试；校验由 `validateRequest` 与 `cli.ts` 状态机共同强制。  
> 范围：只覆盖“模型向人提问”。审批、回滚、发布仍由原有链路负责，本文不重新定义。

## 0. 一句话结论

把“智能体主动向人提问”做成一种**有结构、有记录、没有授权力**的交互：模型只能声明问题类型和选项；宿主固定写入来源、校验它引用的证据、记录人的选择。回答不产生审批凭据；真正的写入许可仍只来自原有审批链路。

---

## 1. 为什么需要单独设计

在原来的实现里，人机交互只有两种：

1. **审批**：模型提出计划，宿主展示预览，人输入预览哈希前缀，宿主提交。
2. **自由文本提问**：模型调用 `ask_user`，终端打印一段文字，人随便回一句。

第二种看起来够用，实际有三个问题：

- **无法区分“信息”和“授权”**。用户回答“就按你说的删掉吧”，模型可能把它当成批准，但它并没有经过预览和审批。
- **无法判断模型是否先查过数据**。模型可以不去查数据，直接把“这一列该怎么处理”交给人。
- **无法事后审计**。日志里只有一行“问了什么、答了什么”，没有“为什么问、看过哪些证据、选项各自有什么后果、人选了哪个、是不是默认值”。

所以需要把“澄清”提升为一等对象，和审批并列，但**权限严格低于审批**。

### 1.1 四种人类输入

| 标签 | 谁发起 | 回答意味着什么 | 有强制力吗 | 记录位置 |
| :--- | :--- | :--- | :--- | :--- |
| `[主动澄清]` | 模型 | 补充信息；输入 `skip` 或空行走保守回退；EOF/Ctrl+C 则未决 | 没有 | `question.*` 事件 |
| `[阻塞澄清]` | 模型 | 不答就无法安全继续 | 没有 | `question.*` 事件 |
| `[审批]` | 宿主（预览之后） | 授权这次写入，绑定预览哈希 | **有** | `approval.*` 事件 |
| `[确认]` | 宿主（自由输入之后） | 对原文回显做二次确认；输入 `confirm` 才记录 | 没有 | `question.free_text` |

这四类输入解决的是“用户看到这一段时，自己承担什么责任”。前两个和第四个都只是信息；只有审批能放行写入。

`[确认]` 不是问题卡上的第五种徽标；它是自由输入之后的二次确认步骤，终端提示为 `确认 >`。

名词说明：

- **澄清请求（clarification request）**：模型发现自己缺一个无法从数据中得到的决定，向人发起的结构化提问。本文简称“问题”。
- **阻塞（blocking）**：不回答就无法安全继续，宿主会停在这里等待。
- **保守回退（conservative default）**：非阻塞问题选择 `skip` 或直接回车时，宿主记录并回传给模型的一个**不写入**动作；EOF 和 Ctrl+C 不算回退。
- **工具调用 id（tool call id）**：宿主给每次工具调用分配的标识，用来证明“这次调用真实发生过”，不证明它与问题相关。

---

## 2. 来源与问题类型

这是整套机制的关键，也是容易被做错的地方。

**模型不能自己声明来源。** 它完全可能把“我没想清楚”包装成“我在主动澄清”。因此：

- **模型声明**的是问题类型（`kind`）和是否阻塞（`blocking`）；这是行为声明，不是动机声明。
- **宿主固定写入**来源（`origin`）、序号、时间，并校验它引用了哪些真实调用。

当前实现里，`origin` 固定为 `agent_initiated`，对阻塞和非阻塞问题都一样。理由不是偷懒，而是结构性的：

> `ask_user` 是一个工具调用，而工具调用只可能由模型发起。用户不会“调用工具”，用户只会说话。

因此在本架构中，不存在“用户请求的 `ask_user`”。`[主动澄清]` / `[阻塞澄清]` 只是文档标签，分别对应 `blocking: false` / `blocking: true`；它们不是模型自报的“主动性”。真正需要区分的是**问题类型**和**是否阻塞**，而不是“谁先开口”。

将来如果增加“用户主动点开一个澄清面板”的入口，再扩展 `origin` 枚举；扩展时必须由宿主填写，仍然不允许模型自报。

这条设计的可复核性在于：`question.asked` 事件同时记录 `tool_call_id`。事后可以回答“这个问题对应哪一次模型调用、在那之前模型查过什么”。

---

## 3. 数据结构

### 3.1 模型必须提供的字段

| 字段 | 类型 | 约束 | 为什么必须有 |
| :--- | :--- | :--- | :--- |
| `kind` | 枚举 | `scope` / `ambiguity` / `evidence_gap` / `preference` / `conflict` | 决定后续校验强度和展示文案 |
| `question` | 字符串 | 1–2000 字符 | 人看到的问题本身 |
| `reason` | 字符串 | 1–800 字符 | **为什么现在必须问**，而不是继续猜 |
| `checked` | 字符串数组 | 最多 20 个**原样**的工具调用 id | 证明引用的调用真实、只读、属于本次 run；不证明与问题相关。必须是宿主打印的 `tool_call_id` 本身，写成 `inspect v_...` 这类描述会被拒绝 |
| `options` | 对象数组 | 2–4 个；label 1–120；effect 1–240；label 唯一；`recommended`/`writes` 可选布尔 | 让人做选择，而不是写作文 |
| `default` | 枚举或 `null` | 见 3.2 | 选择 `skip` 或空行时的保守动作 |
| `blocking` | 布尔 | 真 / 假 | 是否必须回答 |

`recommended` 与 `writes` 都由模型声明，只用于展示。`writes` 标出“选它之后可能导向写入”，但它**不改变审批要求**：任何实际写入仍必须走 `propose_plan` 与审批。反过来，没标 `writes` 也不等于不会写入。

`kind` 的五种含义：

| 值 | 含义 | 例子 |
| :--- | :--- | :--- |
| `scope` | 范围不清：哪一列、哪些行、哪个版本 | “customer_name 和 full_name 都像姓名，改哪一个？” |
| `ambiguity` | 语义歧义：同一个值可以有两种合理解释 | “N/A 是缺失，还是合法类别？” |
| `evidence_gap` | 证据不足：数据里查不到，必须由人给规则 | “金额列的货币单位没有记录，按人民币还是美元处理？” |
| `preference` | 偏好：两种做法都正确，取哪种由人定 | “日期统一成 UTC 还是保留本地时区？” |
| `conflict` | 规则冲突：两条要求互相矛盾 | “要求保留原始值，同时要求把手机号中间四位打码。” |

### 3.2 保守回退只能是四个枚举

`default` 不是自由文本，只能取：

| 值 | 含义 | 是否写入 |
| :--- | :--- | :--- |
| `keep_as_is` | 保持原样 | 否 |
| `skip_column` | 跳过该列 | 否 |
| `defer_decision` | 暂缓决定，留到报告里 | 否 |
| `abort_run` | 中止本次运行 | 否 |

为什么必须是枚举：如果允许模型写“默认把空值填 0”，那用户选择 `skip` 或直接回车就变成了一次未经审批的写入。收窄成四个不写入动作，才能保证**沉默不等于同意**。

配套规则：

- `blocking = true` 时禁止提供 `default`；不回答就停。
- `blocking = false` 时必须提供 `default`。
- 采纳回退时，审计记为 `question.defaulted`（字段 `default`）；`decisions.md` 把来源标为 `default`，**不是** `user`。
- `decisions.md` 会明确写“这是默认值，不是用户确认”。
- 回退只在 `skip` 或空行时触发；EOF/Ctrl+C 记为 `question.cancelled`，是未决，不是回退。

### 3.3 宿主补充的字段

| 字段 | 例子 | 说明 |
| :--- | :--- | :--- |
| `question_id` | `q_001_e53611` | 三位序号 + 六位随机；序号用于人读，随机用于唯一 |
| `question_index` | `3` | 本次 run 的第几个问题 |
| `origin` | `agent_initiated` | 见第 2 节 |
| `tool_call_id` | `call_cli_ask` | 对应哪次模型工具调用 |
| `checked` 的解析结果 | `profile(call_12) → customer_name` | 卡片上显示的是宿主解析后的摘要，不是模型自述 |

---

## 4. 与审批的边界与保证层级

以下五条是边界约束。每条都标注由什么保证；不要把提示词约定当成代码强制。

| 约束 | 由什么保证 |
| :--- | :--- |
| 回答不产生审批令牌。`ask_user` 返回值固定包含 `approval: false`，没有任何代码路径用 `question_id` 生成审批凭据。 | **代码强制** |
| 回答本身不改变计划范围；范围由后续 `propose_plan` 决定。 | **代码结构**：回答只是工具结果，写入另有提案 |
| 用户说“删掉”也不能替代审批。模型没有提交工具；若要写入，只能走 `propose_plan` 预览，再由宿主在审批后提交。 | **代码强制**：工具清单与宿主提交路径 |
| 审批绑定 `preview_hash`；范围变化会产生新提案和新预览，旧审批不能复用。 | **原审批链路保证** |
| 自由输入是当前问题的信息，不是授权；它会作为工具结果回到模型上下文，模型可以据此写计划，但不能凭它绕过 `propose_plan` 与审批。 | **提示词约定 + 原审批链路** |

第 3 条容易被误解：用户确实说了“删掉”，为什么还要审批？因为**用户说的是意图，不是这次具体执行的 diff**。审批的对象是预览出来的实际改动，不是一句自然语言。提示词和卡片文案负责解释这一点，真正兜底的是“模型没有提交工具”。

---

## 5. CLI 交互

### 5.1 卡片

```text
[主动澄清] · 歧义  第 3 个问题
customer_name 里的 N/A 应该视为缺失，还是合法类别？
理由：N/A 占 12%，且分布与其他缺失标记不同，无法只从数据判定。
已核查：profile(call_12) → customer_name
不回答：保持原样（不会写入，不构成授权）

  1. 视为缺失（推荐） — 与其他 87 个缺失值一致处理  [写入需另行审批]
  2. 视为合法类别 — 保留原值，不参与缺失统计  [写入需另行审批]
  3. 先看 20 行样本 — 展示证据后再决定
  4. 其他（自行输入）

数字=选择  why=理由  why N=第 N 项后果  risk=影响  note=导出说明  skip=保守回退
```

要点：

- 第一行是**标签、类型、序号**；人一眼能看出这是澄清还是审批。
- “已核查”是宿主根据真实工具调用生成的，不是模型写的；它只证明那些调用真实、只读、属于本次 run，**不证明它们覆盖了问题涉及的行范围**。
- 每个选项都写**后果**，不只写名字。
- 会导向写入的选项明确标注“写入需另行审批”。
- 最后一行总会追加“其他（自行输入）”。
- 卡片里的“不回答”指输入 `skip` 或空行；EOF/Ctrl+C 是取消，不是回退。

### 5.2 命令

| 输入 | 行为 | 记录事件 |
| :--- | :--- | :--- |
| `1` … `N` | 选择对应选项 | `question.answered` |
| `why` | 显示完整理由、已核查调用、默认后果 | `question.viewed_reason` |
| `why N` | 只显示第 N 个选项的后果 | `question.viewed_reason` |
| `risk` | 显示影响范围与“是否导向写入” | `question.viewed_risk` |
| `note` | 把问题卡导出为 Markdown | `question.note_exported` |
| `skip` | 采用保守回退（阻塞问题不允许） | `question.defaulted` |
| 空行 | 非阻塞：采用保守回退；阻塞：重新提示 | `question.defaulted`（仅非阻塞时） |
| 其它文本 | 进入自由输入确认流程 | `question.free_text` 或 `question.free_text_discarded` |
| EOF / Ctrl+D | 取消本次提问 | `question.cancelled` |

### 5.3 自由输入的确认

自由输入不是“按回车就生效”。宿主会显示：

```text
本回答只作为这个问题的信息，不构成任何写入授权。
你输入的是：
  把 N/A 当作缺失，并保留原始值到备注列

输入 confirm 记录；输入其他内容会丢弃，并重新选择。
```

只有输入 `confirm` 才记录（不区分大小写，会去掉首尾空白）。其它任何输入（包括 `y`、`yes`、`确认`）都会丢弃并重新进入选择。这是故意的：**避免把确认变成顺手动作**。

### 5.4 问题数量上限

- 参数：`--max-questions <n>`，默认 8，允许 1–50。
- 上限计数覆盖本次 run 的全部问题；**阻塞问题本身不受上限拦截**，但会占用计数。阻塞问题会让人停下来，滥用成本由交互本身承担。
- 超过上限时，`ask_user` 返回 `question_budget_exhausted`，并提示模型“合并剩余问题，或继续用只读工具”。
- 超限事件记为 `question.budget_exhausted`。

---

## 6. 记录与审计

### 6.1 文件位置

默认都在 `workspace/` 下；仓库的 `.gitignore` 已忽略 `workspace/`。若把 `--workspace` 指到仓库内其它路径，不进入 git 不再自动成立：

| 文件 | 内容 | 谁写 |
| :--- | :--- | :--- |
| `<workspace>/.state/agent-cli/<runId>.jsonl` | 追加式事件流，唯一真相源 | 宿主 |
| `<workspace>/.state/agent-cli/<runId>.decisions.md` | 人可读的决策摘要，由 JSONL 派生 | 宿主 |
| `<workspace>/.state/agent-cli/<runId>.<questionId>.explain.md` | 单个问题的完整说明（`note` 命令） | 宿主 |

`decisions.md` 不是独立数据源。删掉它可以随时从 JSONL 重建；反过来不成立。

### 6.2 事件

| 事件 | 关键字段 | 用途 |
| :--- | :--- | :--- |
| `tool.call` | `tool_call_id`、`tool`、`arg_keys`、`args_sha256`、`targets` | 证明调用发生过；支撑 `checked` 校验；不记录单元格值 |
| `tool.result` | `tool_call_id`、`ok`、`result_sha256`、`result_empty` | 证明调用有结果；区分“空结果”和“没有结果” |
| `question.asked` | `question_id`、`question_index`、`kind`、`blocking`、`reason`、`checked`、`options`、`origin`、`tool_call_id` | 问题的完整快照 |
| `question.viewed_reason` | `question_id`、`option_index` | 人是否看过理由 |
| `question.viewed_risk` | `question_id` | 人是否看过影响 |
| `question.note_exported` | `question_id`、`path` | 说明导出到了哪里 |
| `question.answered` | `choice_index`、`choice_label`、`source: "user"` | 人明确选择 |
| `question.defaulted` | `default` | 采纳保守回退 |
| `question.free_text` | `text`、`confirmed: true` | 自由输入通过确认 |
| `question.free_text_discarded` | `question_id` | 自由输入未通过确认 |
| `question.cancelled` | `reason`（`eof` / `sigint`） | 未决 |
| `question.budget_exhausted` | `question_index` | 超限被拒 |

`question.free_text` 和问题原文可能包含用户粘贴的单元格值；它们会写入 JSONL，这是审计需要，不受 `tool.call` 的“不记单元格值”约束。

### 6.3 `decisions.md` 的语义

每个问题一段，包含：类型、是否阻塞、问题原文、理由、已核查的调用、选项与后果、选择 `skip`/空行时的回退、最终决定、知情记录（是否看过理由/影响）。

“最终决定”只有四种写法：

- `决定：**2. 视为合法类别**（来源：user）` —— 人选的。
- `决定：**保守回退** → 保持原样（这是默认值，不是用户确认）` —— 用户选择 `skip` 或空行。
- `决定：**自由输入** → …` —— 人自己写的，并通过确认。
- `状态：**未决**` —— 进程中断或问题没有走到终点。

**“默认值”和“用户确认”在文本上必须能区分。** 这不是文案问题，是评测口径问题：统计“人类介入次数”时，默认值不能算作人类决策。

### 6.4 崩溃与截断

- 每次回答、回退、取消之后，`decisions.md` 立即重写，不等 session 结束。
- JSONL 按行解析；最后一行被截断时跳过该行，保留之前的事件。
- Ctrl+C 会写 `session.interrupted`；若当时有待决问题，再写 `question.cancelled`，然后以退出码 130 结束。
- SIGKILL 无法捕获，但 `decisions.md` 至少停在最后一次完整回答。

---

## 7. 防滥用

### 7.1 代码强制的硬规则

| 规则 | 失败时 | 防的是什么 |
| :--- | :--- | :--- |
| `kind` 必须在五个枚举内 | `invalid_question_kind` | 模型自造类型，绕过展示和校验 |
| `reason` 不能为空 | `invalid_question` | 不给理由就提问 |
| `options` 2–4 个，label 唯一 | `invalid_options` | 没有选项，或两个选项名字一样 |
| `scope` 必须恰好一个推荐项 | `invalid_options` | 把范围问题原样甩回给人 |
| 最多一个推荐项 | `invalid_options` | 用“都推荐”制造诱导 |
| `blocking` 与 `default` 不能矛盾 | `invalid_default` | 阻塞问题偷偷给默认值 |
| `checked` 的 id 必须真实存在 | `unknown_checked_call` | 编造“我查过了” |
| `checked` 只能引用只读工具 | `checked_not_read_only` | 用写操作冒充证据 |
| `ambiguity` / `evidence_gap` 必须有 `checked` | `evidence_required` | 把数据里能查到的事实甩给人 |
| 自由输入必须输入 `confirm` | 丢弃并重新选择 | 误触、顺手确认 |
| 非阻塞问题超过上限 | `question_budget_exhausted` | 连续提问逃避决策 |

只读工具指 `inspect`、`profile`、`detect`、`verify`。`propose_plan` 不在其中，因为它会生成计划并触发预览。

### 7.2 计划中的软信号（当前未实现）

以下信号**尚未实现**。设计意图是只写入审计、不阻断；当前版本不会统计它们，因此不能据此声称已经具备这些观测能力。

- 同一对象被重复提问；
- 连续两次提问之间没有任何工具调用；
- 两个选项的 `effect` 实质相同；
- 用户频繁选择 `skip` 或自由输入“你定”。

为什么只记录：真实任务里确实可能出现连续两个合理的阻塞问题。过早拦截会让 agent 卡死，比多问一次更糟。等真实运行数据出来，再决定阈值。

### 7.3 还没做到的

- **行级相关性**：`checked` 目前只校验“调用真实且只读”，不能证明这次调用覆盖了问题涉及的行范围。例如模型查了 A 列，却问 B 列的事。
- **阻塞问题总量上限**：模型可以全部标成阻塞来绕过 8 次限制。当前靠“每个阻塞问题都会让人停下来”这一成本约束。
- **kind 自报可绕过证据要求**：模型把 `evidence_gap` 标成 `preference`，就可以不引用任何调用。当前只校验“声明类型对应的规则”，不能判断类型是否贴切。
- **语义复述**：自由输入由宿主做文本回显，不做语义解释。模型如果要据此行动，仍需自己复述并走 `propose_plan`。

这四项都明确列为后续工作，不在当前实现里假装已经解决。

---

## 8. 与现有机制的关系

| 机制 | 关系 |
| :--- | :--- |
| 工具清单断言 | 不变。模型仍只看到 5 个领域工具 + `ask_user`，共 6 个 |
| 审批链路 | 不变。`propose_plan` → `preview` → `approval` → `commit` 仍走原链路，问题卡不参与 |
| `model_view` / `approval_view` | 不变。问题卡不进入审批视图，审批视图也不进入问题卡 |
| 事件日志 | 新增 `tool.call`、`tool.result` 和 `question.*`；原有 `approval.*` 不变 |
| 回放（replay） | **尚未覆盖**。回放时需要从 JSONL 读取 `ask_user` 的答案，而不是读 stdin；当前没有这条链路 |
| 桌面端 | 未实现。问题卡的数据结构可以直接映射到桌面选择框；`why/risk/note` 对应详情面板 |

---

## 9. 验收

### 9.1 测试命令

```powershell
# Node（在 agent 目录）
npm test

# Python（在项目根目录）
.\.conda\python.exe -m pytest -q
```

最近一次结果：Node **59 passed**，Python **106 passed**。

### 9.2 锁定这些行为的测试

| 测试 | 断言 |
| :--- | :--- |
| `question.test.ts` 校验组 | 缺理由、阻塞带默认、非阻塞缺默认、伪造 `checked`、引用写工具、缺证据、`scope` 无推荐，全部被拒 |
| `question.test.ts` 渲染组 | 卡片含标签、理由、已核查摘要、其他输入；阻塞卡片没有 `skip` |
| `question.test.ts` 决策记录组 | 用户选择与保守回退在文本上可区分 |
| `cli.test.ts` 提问流程 | `why/risk/note` 都写事件；选择后 `question.answered`；全程没有 `approval.commit` |
| `cli.test.ts` 默认值 | 空行采纳默认，写 `question.defaulted`，不写 `question.answered` |
| `cli.test.ts` 参数 | `--max-questions` 可配置且拒绝越界 |
| `tools.test.ts` | `ask_user` 返回值固定为 `approval: false` |

未单列测试的约束：字段长度、`label` 唯一、推荐项数量、`confirm` 的大小写与空白处理、阻塞问题占用计数、SIGINT 退出码。它们目前由代码强制，测试覆盖不完整。

---

## 10. 术语表

权威定义见 [`../concepts/02-canonical-terms.md`](../concepts/02-canonical-terms.md) 第 7 节；本表只列本文用法，不重新定义。

| 术语 | 含义 | 容易混淆的地方 |
| :--- | :--- | :--- |
| 澄清请求 | 模型发起的结构化提问 | 不是审批，不授权写入 |
| 主动澄清 | `blocking: false` 的澄清请求 | `[主动澄清]` 只是文档标签；`origin` 由宿主固定写为 `agent_initiated`，不是模型自称 |
| 阻塞澄清 | 必须回答才能继续的澄清请求 | 仍然不授权写入 |
| 保守回退 | 非阻塞问题选择 `skip` 或空行时记录的不写入动作 | 不等于“用户同意推荐项”；EOF/Ctrl+C 是未决 |
| 审批 | 对具体预览的写入授权 | 只有它能放行写入 |
| 确认 | 对自由输入的原文回显做二次确认 | 不是审批，也不产生授权；终端用 `确认 >` 提示 |
| 只读工具 | `inspect/profile/detect/verify` | `propose_plan` 不算 |
| 工具调用 id | 宿主分配的单次调用标识 | 不是模型自报的字符串 |
| fail-closed | 校验不通过就拒绝，而不是降级放行 | 本文的校验类规则（`kind`/`reason`/`options`/`default`/`checked`）是 fail-closed；预算规则只拒绝非阻塞问题，不属于这一类 |

---

## 11. 变更清单

| 文件 | 变更 |
| :--- | :--- |
| `agent/src/question.ts` | 新增：类型、校验、卡片渲染、输入解析、`decisions.md` 生成 |
| `agent/src/cli.ts` | 问题状态机、`--max-questions`、`tool.call`/`tool.result`、SIGINT、决策记录 |
| `agent/src/tools.ts` | `ask_user` 结构化 schema；透传 `toolCallId` |
| `agent/src/system-prompt.md` | 新增“什么时候该问人、什么时候不该问” |
| `agent/test/question.test.ts` | 新增 14 项 |
| `agent/test/cli.test.ts` | 新增 3 项（提问流程、默认值、参数） |
| `agent/test/tools.test.ts` | 调整 `ask_user` 用例 |
