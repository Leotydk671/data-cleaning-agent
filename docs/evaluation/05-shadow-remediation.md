# Shadow pilot 01 复盘与整改（2026-11-05）

> 结论先说：**pilot 01 按旧口径判定失败，不追认为通过。** 本文件记录失败证据、根因、已落地的整改、以及下一轮开跑前必须先登记的新口径。
>
> 术语约定：
> - **列合同（column contract）**：引擎自己从数据里推断出的"这一列是什么形状"，例如 `age` 是数值列、`workclass` 是类别列。它不是模型写的说明，也不判断值对不对。
> - **后置条件（postcondition）**：某个操作自己承诺的效果，例如 `extract_number` 承诺"不再有可提取但未提取的数字"。承诺没做到 = 硬失败。
> - **残差（residual）**：按列合同读不出来的单元格，例如数值列里的 `nan 单位`。残差可被人工豁免，但必须写理由。
> - **放大率（amplification）**：实际改写格数 ÷ 真正与组内多数写法不同的格数。用来发现"本来只想合并 1.5 万格，结果改了 31 万格"。

## 1. pilot 01 的失败证据

运行位置：`.tmp/shadow-adult-pilot-01/run-01/workspace`。

边界没有破：42,329 行、15 个业务列 + `_rid`、`income` 与输入逐行一致、源 CSV 哈希未变、4 次提案全部走 `preview_hash` 审批、没有删行/增删列。**这些不等于清洗正确。**

| 问题 | 证据 | 后果 |
| :--- | :--- | :--- |
| 数值列残留哨兵 | 609 个 `nan 单位`（age 114、fnlwgt 103、education-num 103、capital-gain 103、capital-loss 98、hours-per-week 88） | 这些列最终仍不可解析，模型却说"已移除" |
| 检测盲区 | 哨兵扫描只在 `numeric_share < 0.5` 时执行；`unparsable_numeric_text` 只报"含数字"的格 | `nan 单位` 对旧检测器完全不可见 |
| 审批数字靠心算 | 证据 `duplicate_rows=1060 / groups=530`，问句写"删 1,060 → 41,269" | 实际 keep-first 只删 530，剩 41,799 |
| casefold 过度改写 | 真正异体格 15,825，改写 311,548（19.7 倍）；完全重复 546 组 → 1,187 组 | 静默改变类别分布与重复结构 |
| verify 只验结构 | 两次各 3 条：行数、列存在、`income`/`_rid` 非空 | 没有内容/格式断言，却被当成"干净"的依据 |
| 措辞越界 | "基本清洁 12 列""数据现已适合""清洁工作完成" | 超出证据范围 |

墙钟 19:09，`turn_wall_ms=1,148,920`，审批等待 6:52，提问等待 3:05，active 12:16（再扣除提问等待的参考值 9:11）；`total_tokens=1,643,665`（non-cache 413,295）。

## 2. 已落地的整改

### 2.1 列合同与后置条件（P0）

新模块 `src/dq_core/column_contract.py`：

- `infer_contract()`：从数据推断 numeric / category / text，并记录数值列是否存在整数/小数混排。
- `audit_column()` / `audit_columns()`：按合同统计可解析率、残差格数与样例、域外取值。**残差只对数值合同有意义**；类别列里的文本不是残差。
- `evaluate_postcondition()`：逐操作检查它自己承诺的效果。产物写进 `step_stats[i].postcondition`，同时进入 `preview_hash`，所以预览与提交必须一致。
- `amplification()` / `duplicate_delta()`：放大率、去重前后组数与行数，都进卡片。

后置条件清单（当前实现）：

| 操作 | 硬性后置条件 |
| :--- | :--- |
| `extract_number` | 目标列不再存在 `extractable` 单元格 |
| `standardize_missing` | 声明的哨兵在目标列中计数为 0 |
| `normalize_text` | 对同一步骤的作用域幂等 |
| `cast_type` | 目标列类型匹配，且非空值数量不减少 |
| `drop_duplicates` | 实删行数 == 依据当前的应删行数；提交后按键无重复 |
| `drop_rows` / `drop_column` | 确实删除了行 / 列 |
| `impute` / `impute_knn` | 除非声明 `on_all_missing=leave` / `on_unfilled=keep`，否则不留空 |
| `parse_datetime` | 非空值全部是日期时间对象 |

失败码：`postcondition_failed`，附 `step_id`、`op`、逐条失败项。这是**硬失败**，模型必须改计划。

### 2.2 检测补齐（P0）

`detect()` 新增并修复：

- `missing_sentinel_candidate` 不再要求 `numeric_share < 0.5`，所有列都扫描；
- `sentinel_with_suffix`：识别 `nan 单位` 这类"哨兵词 + 短单位"（后缀不含 ASCII 字母，避免把 "none of these" 当哨兵）；
- `numeric_residual`：非空、非哨兵格中 ≥90% 可解析但未达 100% 时报告样例；**disposition=unresolved**，导出会被拦；
- `numeric_format_mixed`：同一列整数文本与小数文本混存（`"39.0"` 与 `"49"`）。

导出闸门会重跑 `detect()`，因此 `numeric_residual` 未处理时无法导出；豁免需 `--waive` + 理由。

### 2.3 审批数字由引擎回填（P0）

- Python：`AgentSession.estimate_effect({"op":"drop_duplicates","keys":[...],"keep":"first"})` 返回 `rows_before / duplicate_groups / duplicate_rows / rows_to_remove / rows_after`，标注 `computed_by: engine`。
- 桥：新 host 动作 `host_estimate_effect`。
- Node：`ask_user` 选项可带 `estimate`；CLI 渲染前调用引擎，把 `effect` 换成"预计删除 X 行，A → B 行（引擎按当前版本计算）"。
- 防呆：选项 `effect` 里出现 3 位以上数字且没有 `estimate` 时，直接拒绝（`unverified_effect`）。模型仍决定"删不删、按哪些键、保留首/尾"。

### 2.4 卡片与模型视图（P0）

- 审批卡新增 `残差 N 个单元格仍无法按列合同读出（导出前必须显式豁免）`，逐列显示类型、残差数、可解析率、样例。
- 每步新增 `postcondition_ok`、`amplification`、`duplicate_delta`。
- `model_view` 增加 `residuals {total, columns[]}` 摘要；模型看不到完整卡片，但看得到残差计数。

### 2.5 新操作 `canonicalize_categories`（P1）

语义：按 `strip + casefold` 分组，把少数派写法改成组内多数派的**原始写法**；只改少数派；平票直接 `ambiguous_majority` 失败并给出各组计数。

与 `normalize_text(casefold)` 的区别：后者改写每一格并摧毁多数派写法，是 pilot 中重复组翻倍的原因。系统提示词已写明：只有用户明确要求小写时才用 `casefold`。

放大率阈值：>1.5 警告，>3 标记 `waiver_required`（可配置项尚未做成配置，先按常量）。

### 2.6 verify 扩展（P1）

新增断言：`numeric_parse_rate`、`dtype_is`、`no_sentinels`、`no_case_variants`、`row_delta_eq`（相对导入源）、`protected_unchanged`（相对导入源）。

返回里每条断言带 `assertion_id`（`va_...`），并新增 `verification_scope.not_assertable`，明确列出"值是否正确""分布是否真实""标记行是否真是错误""插补值是否合理"都不可断言。

### 2.7 声明账本（P1，宿主标注）

`verify` 结果按会话累计。最终回答出现"所有/全部/均已/完全修复/all columns"等全称措辞时：

- 本次会话没有通过的 `verify` 断言 → 追加 `[host] 声明核验：...`；
- 存在失败断言 → 同样提示；
- 出现"适合建模/ready for modelling" → 提示没有下游评测。

宿主只追加标注，不改写模型原文，并写入审计事件 `claim.audit`。

## 3. 下一轮开跑前必须登记的口径（已写入报告）

1. **决定口径**：`decisions` 合并审批与提问，分开记：提案批准/拒绝；提问选择/默认回退/自由文本/未回答。自由文本保留原文，**不自动推断“拒绝”语义**；人要读原文，避免宿主替用户解释。
2. **时间闸**：`active_ms = turn_wall_ms - approval_wait_ms`，要求 active ≤ 15 分钟；同时报 `turn_wall_ms`、`approval_wait_total_ms`、`question_wait_total_ms`，以及参考值 `active_excluding_all_human_ms`（再扣除提问等待）。当前 `approval_wait_ms` 的端点是“卡片出现 → 批准并提交”，因此包含引擎提交时间；这样能保持与 pilot 01 的 6:52 可比，但会略微低估纯模型活跃时间。
3. **成本闸**：non-cache tokens（input + output + cache_write）≤ 500k；同时报 total 与 cache_read。任一响应缺失 usage 时 `non_cache_tokens = null`，闸门记 `unknown`，**不能当通过**。
4. **模型**：下一轮用 `xteristic/claude-sonnet-5-5`，不走 88api。模型字符串一旦开跑就不能中途换；换了要单列，不与本轮混批。
5. **审计范围**：每次 commit 审计被改列；导出前全表审计。
6. **豁免策略**：保护列、越界、效果不一致 = 硬失败；残差覆盖可豁免，但必须新 preview + 重新审批 + 记录理由。
7. **结论口径**：禁用"适合建模"；只能写"未做下游评测"。

pilot 01 仍按旧口径记为失败；新口径只对下一轮生效，不能回头改写历史结论。

### 3.1 用新脚本回填 pilot 01（只重算报告，不改结论）

同一份审计日志用新 `a2_report.py` 重算，得到：

- 决定 7 次：提案批准 4、提案明确拒绝 0；提问选择 2、默认回退 0、自由文本 1（自由文本原文是“本轮不批准删行”，不自动归类为拒绝，必须人读原文）。
- 墙钟 19 分 9 秒；审批等待 6 分 52 秒；提问等待 3 分 5 秒；`active_ms` 12 分 16 秒；再扣除提问等待的参考值 9 分 11 秒。
- 非缓存 token 413,295（input 51,874 + output 13,546 + cache_write 347,875）；total 1,643,665；cache_read 1,230,370；模型响应 31 次。
- 三个预算闸均为 `pass`。**预算通过不等于清洗正确**；pilot 01 的 609 个残差、心算去重数字、casefold 放大 19.7 倍仍然成立，结论仍是失败。

## 4. 本轮未完成 / 明确留白

- 5 次重复运行尚未开始；本轮只做整改、报告口径与单测。下一轮先用 `xteristic/claude-sonnet-5-5` 冒烟 1 次，再决定是否补到 5 次。
- 数据组 oracle 尚未接入；`_rid` 只是行身份，不是业务主键。
- 闸门阈值已进入报告常量（15 分钟 / 500k / 50 响应），但尚未做成配置文件。
- 桌面端的勾选框式确认（ack/n）仍只有设计，未实现；CLI 仍是唯一入口。
- `cache_write` 偏大（347,875）说明 prompt 前缀经常失效，下一轮开跑前应先稳定 system prompt 与消息顺序，再统计。

## 5. 重试与失败轨迹口径（2026-11-05）

### 5.1 Pi 实际做了什么

Pi 只在“可重试错误”上自动重试。当前依赖版本的重试文本包括：`overloaded`、`server_busy`、`rate limit`、`too many requests`、HTTP `429/500/502/503/504/520/524`、`service unavailable`、网络中断、流提前结束等。**`403`、`401`、余额不足、`insufficient_quota`、`billing` 属于不可重试错误**，会直接结束本轮。

**`529` 原本不在 Pi 1.4.0 的自动重试名单里。** 这是实测结论，不是推测：未打补丁时，本地模型返回 HTTP 529，CLI 直接收到 `stopReason=error` 并结束，没有出现 `auto_retry_start`。我们因此加了一个**只改一行**的依赖补丁：

- 补丁文件：`agent/patches/@earendil-works+pi-ai+1.4.0.patch`；
- 内容：把 `529` 加进 `RETRYABLE_PROVIDER_ERROR_PATTERN` 的状态码列表；
- 应用方式：`agent/package.json` 的 `postinstall` 执行 `patch-package`，所以 `npm install` / `npm ci` 之后自动生效；
- 端到端测试用一个只返回 `529`、错误文本为 `gateway overload`（不含任何其他重试关键词）的假模型，确认确实是 529 本身触发重试；
- Pi 升级时必须重新生成或复核补丁；如果补丁打不上，`postinstall` 会显式失败，不会静默退回“529 不重试”。

重试发生时，Pi 会调用 `_omitRecoveryAttempt`：

- 把失败的那条 assistant 消息，以及**这条消息自己发出的 toolCall 对应的 toolResult**，通过 `context_edit` 从“模型投影”里删除；
- 原始会话历史和我们的审计日志**不删除**；
- 之前已经成功完成的工具调用及其结果不受影响，仍然留在模型上下文里。

这正好回答“出错后能不能当没发生”：

- 如果错误发生在模型请求阶段，失败回合没有产生工具副作用，删除投影后重试是安全的；
- 如果失败前已经执行过工具、拿到过人的回答或提交过版本，模型虽然“忘了”，外部世界并没有回滚，重试可能重复动作，所以不能当干净样本。

### 5.2 四种分类

报告新增 `model_stability.classification`，取值如下：

| 分类 | 判定 | 能否进能力样本 | 处理 |
| :--- | :--- | :--- | :--- |
| `clean` | 无重试、无最终失败 | 可以 | 正常统计 |
| `recovered` | 有可重试错误，最终成功；且每次重试的失败回合内没有工具副作用、审批或提问回答 | 可以，但必须注明重试次数 | 成本照算；不能写成“零成本” |
| `dirty` | 重试后仍失败；或失败回合内已有工具副作用/审批/提问；或旧日志无法判定 | 不可以 | 单列，换新 Root 重跑该槽位 |
| `infra_failed` | 401/402/403、余额、鉴权、quota 等基础设施错误（优先于其它分类） | 不可以，也不算模型失败 | 先停，修配置/充值后换新 Root，不要连续重试烧钱 |

判定“失败回合内有没有副作用”用的是 `pi.turn_start` 到 `pi.auto_retry_start` 之间的 `tool.start`、`approval.decision`、`approval.commit`、`question.answered/defaulted/free_text`。为此 CLI 新增了 `pi.turn_start`、`pi.turn_end`、`pi.assistant_end`（含 `stopReason`）三个审计事件。前序已经成功完成的轮次不算“失败回合的副作用”，否则任何多步任务只要中途遇到一次 503 都会被判脏，`recovered` 会几乎为空。

`protocol_clean` 字段保留，但只表示 `clean`；`recovered` 不是 `protocol_clean`，也不能伪装成没有重试。

### 5.3 审计与成本纪律

- 审计日志记录每次重试的 `attempt`、`maxAttempts`、`delayMs`、`errorMessage`，以及结束时的 `success`/`finalError`；
- 重试成功后 CLI 写 `pi.retry_recovered`，并且**不再写最终的 `agent.error`**；之前的实现会把已经恢复的一轮误记为失败；
- `recovered` 的 token、墙钟、active 仍然计入本轮，失败尝试的成本不能抹掉；
- **不要手工删除审计里的错误行。** 模型投影由 Pi 负责删除，审计负责保留证据；删审计等于毁掉“这次到底发生了什么”的记录。
- 依赖补丁只加 529，不改 Pi 的其他重试策略；升级 Pi 时先跑 `npm install`，确认 `postinstall` 成功，再跑 Node 测试。补丁失败时不要用“手工改 node_modules”绕过，否则换机器就复现不了。

旧日志（2026-11-05 之前）里 `pi.auto_retry_start/end` 的 payload 是 `{}`，而且 CLI 有“重试成功仍写 `agent.error`”的 bug，所以旧日志一律按 `dirty` 处理，不能回填成 `recovered`。
