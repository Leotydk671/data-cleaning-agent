# 算子契约 v2：显式目标、冻结补丁、导出闸门

> 状态：**P0 设计稿；P1 子集冻结，P2 部分标 draft**（2026-11-03）。  
> 范围：单表记录级清洗。**不覆盖**多表实体对齐、时序补齐、自由文本清洗、编码/缩放/重采样等特征工程。  
> 目的：让数据组提供的清洗算法进入 harness 时，仍然满足“人批准的内容 = 实际发生的内容”。  
> 相关：`10-semantic-commitments.md`（语义承诺）、`04-agent-side-p0-gates.md`（安全不变量）、`12-data-team-boundary.md`（数据组边界）。

## 0. 一句话结论

每个算子必须能在一句话里说清三件事：**改哪一类东西、改多少、依据是什么**。说不清的，不许进算子集。

## 1. 名词

- **目标集（target set）**：这次操作实际允许改动的单元格集合。由“行选择器 × 列集合 × 算子固定的单元格选择器”三部分确定。
- **变更类别（change class）**：这次操作在语义上做了什么。见第 3.2 节。它决定风险档、审批措辞和是否需要人特别确认。
- **冻结（freeze）**：在 `propose_plan` 时把目标集展开成具体的 rid/单元格列表，计算摘要并写进提案；提交时只执行这个冻结集。
- **爆炸半径（blast radius）**：一次操作改动的单元格数、影响的行数、占总量的比例，以及按列的分布。
- **解析参数（`resolved_params`）**：宿主在 propose 时算出的实际参数，例如每列的中位数、裁剪上下界、目标格数、目标集摘要。它不是模型写的，是宿主算的。
- **逐格补丁（patch）**：`(rid, column, before, after)` 的列表。P2 用于统计型算子；P1 只存 `resolved_params` 和摘要。
- **列状态（column state）**：某一列“现在能不能被某个算子安全处理”。它与 sidecar 里的“声明类型”不是一回事：声明为 numeric，不代表当前所有值都能解析。
- **保护列（protected columns）**：不允许被改动的列，例如评测标签、稳定行标识、业务主键。由 sidecar 声明，宿主强制。
- **导出闸门（export gate）**：宿主在导出 `cleaned.csv` 前强制执行的一组检查。模型绕不过去。
- **质量门（quality gate）**：基于 sidecar 约束（范围、合法域、唯一性、非空、跨列规则）的检查。P2 实现；分硬/软两档。

## 2. 为什么需要 v2

现有的 17 个算子都是“显式 scope + 单列 + 确定性函数”，宿主能算 diff、能写语义承诺。数据组的函数是另一套调用约定：

```python
knn_impute_numeric(table, numeric, n_neighbors=5) -> 新表
drop_outlier_rows_isolation_forest(table, numeric) -> 新表
```

函数自己决定填哪些格、删哪些行、用什么回退。审批卡片只能写“对 6 个数值列做 KNN 填补”。人签字时不知道：

- 到底改 9,700 格还是 200 格；
- 哪些行六个数值列全空、会悄悄走中位数回退；
- 孤立森林的 `contamination="auto"` 会删多少行，会不会把真实的稀有类别 BOMBAY 一起删掉。

这就是“空白支票”：**人批准的是方法的名声，不是这次具体的改动**。v2 要把这张支票变成一张写清金额、收款人和用途的票据。

## 3. 契约

### 3.1 目标集

目标集 = **行选择器 × 列集合 × 单元格选择器**。

行选择器（`scope`）只允许三种（P1）：

| 类型 | 写法 | 用途 |
| :--- | :--- | :--- |
| 全部行 | `{"kind": "all"}` | 整列标准化、整表去重 |
| 谓词 | `{"kind": "predicate", "conditions": [...], "mode": "all"}` | 按列值选行，例如 `status == "active"` |
| 行号 | `{"kind": "rids", "rids": [1, 2, 3]}` | 人工指定的小集合 |

P2 增加 `{"kind": "evidence_ref", "evidence_id": "ev_...", "selector": {...}}`：模型引用证据，宿主展开成 rid 集合并冻结。P1 先用谓词 + 宿主展开 + 摘要，足够覆盖 Adult 这种几万行的表。

列集合：单列用 `column`，值级算子可批量用 `columns`（见 3.6）。

单元格选择器由算子固定，不由模型提供：

| 算子 | 单元格选择器 |
| :--- | :--- |
| `impute` | 该列当前为空（null 或空串）的格；哨兵值不算空，也不作为填补来源 |
| `extract_number` | 该列当前非空、恰好一个数字词，且数字与单位/货币/百分号之间有分隔的格 |
| `clip_values` | 该列所有非空格 |
| `standardize_missing` | 命中 `sentinels` 的格（比较前先 strip） |
| `drop_rows` | 整行 |
| `drop_duplicates` | 被判为重复、且按 `keep` 要删的行 |
| `drop_near_duplicates` | 整行；证据判定为“另一行的固定倍数副本”的行 |

`extract_number` 的“可提取”判定由宿主统一给出，模型不能用自己的正则绕过：`"12.3 单位"` 可提取；`"1,234"`、`"12,3"`、`"1 234"`、`"2024-01-02"`、`"A1"`、`"v2.0"` 一律不动。这些格在提案里产生 `ambiguous_numeric_text_skipped` 标志，模型应改走 `ask_user`，而不是猜一个数字。

模型不能自己发明“只改第 3、7、12 格”这种单元格谓词。要缩小范围，只能收窄行 selector，或者用 `set_cell` 逐格写。

**冻结规则（P1 实现）**：propose 时在 base version 上展开行 selector，记录 `scope_rid_digest` 与 `scope_hit_count`；单元格选择器由算子按列状态固定；最终结果哈希、diff 哈希和 step stats 一起进入 `preview_hash`。commit 时从同一 base version 重新展开并比对 `preview_hash`；HEAD 变化、证据过期、结果漂移都中止。提案里不保存全量 rids，避免第二份可篡改的“真相”。测试 A12 在宿主侧直接取 rids 做独立比对。

### 3.2 变更类别

| 类别 | 含义 | 典型算子 | 默认风险 |
| :--- | :--- | :--- | :--- |
| `retype` | 只改表示，不改逻辑值 | `cast_type` | R1 |
| `recode` | 同一个逻辑值的标准化写法 | `normalize_text`、`map_categories`、`extract_number`、`convert_unit`、`merge_category_spelling` | R2 |
| `fill_missing` | 空 → 值 | `impute`、`fill_constant` | R3 |
| `overwrite_observed` | 已观测的非空值 → 另一个值 | `clip_values`、`set_invalid_to_missing`、`repair_residuals` | R4（批量或涉及标签时 R5） |
| `delete_rows` | 删行 | `drop_rows`、`drop_duplicates`、`drop_near_duplicates` | R4 |
| `delete_columns` | 删列 | `drop_column`、`drop_constant_column`、`drop_mostly_missing` | R5 |
| `relabel` | 改标签 | `repair_labels` | R5 |
| `annotate` | 只加标记，不改数据 | `add_flag` | R0 |

变更类别由算子固定，不由模型声明。卡片必须写出类别；`overwrite_observed` 和 `relabel` 必须单独高亮。`extract_number` 只改“可提取”的格，歧义/日期/标识符不动，因此按 `recode` 计，不按 `overwrite_observed` 计。

### 3.3 参数显式化

函数的隐藏决定必须变成参数，卡片上可见、可改：

| 隐藏决定 | 显式参数 |
| :--- | :--- |
| KNN 用几邻居 | `n_neighbors` |
| 在哪些行上拟合 | `fit_scope` |
| 全空列/全空行怎么办 | `on_all_missing: reject \| median \| error` |
| 孤立森林删多少 | `contamination`（固定小数，不用 `auto`） |
| 裁剪的上下界 | `lo`、`hi`（MAD 只用于生成候选，不直接执行） |
| 残差修复改不改已观测值 | `overwrite_observed: false`（默认不改） |
| 类别合并成哪种写法 | 显式 `mapping`，不用“出现最多的写法” |

| 缺失哨兵怎么认 | 内置保守集；`impute` 不作为填补来源，`map_categories` 源/目标命中即拒绝，`standardize_missing` 转未知桶 |
| 标签修复的置信度与上限 | `min_confidence`、`max_flip_ratio`、`folds` |

原则：**默认值可以来自数据组的经验，但必须出现在参数表里，不能藏在函数体内。**

### 3.4 拟合范围（`fit_scope`）

统计型算子的统计量（中位数、众数、KNN 邻居、孤立森林阈值、回归系数）只能从 `fit_scope` 指定的行产生。

- P1：只支持 `all`。因为 bench 只把训练表物化进 workspace，测试表不进入。
- P2：支持 `train`，宿主校验 `fit_scope ⊆ train`；`apply_scope` 可以与 test 行相交，但值级补丁一律拒绝写 test 行。
- **当前实现**：`impute_knn` 只接受 `fit_scope = "all"`。在工作区没有 split 元数据之前，审批卡必须写明“用全表 N 行拟合，其中可能包含将来作为测试集的行”，不得声称已做训练/测试隔离。
- 任何情况下，测试行不得进入拟合统计。

### 3.5 返回值与冻结

P1（确定性算子）：

- 算子返回“修改后的表 + 每步统计”；
- 宿主额外记录 `resolved_params`：实际中位数/众数、目标格数、目标集摘要、回退策略；
- 重放时从同一 base version 重新计算，得到相同 `resolved_params` 和相同哈希。

P2（统计型算子）：

- 算子在影子副本上计算，产出逐格补丁；
- 宿主校验 **补丁 ⊆ 冻结目标集**，多一格都拒绝；
- 补丁单独存文件，manifest 只存 `patch_sha256` + 摘要；
- 重放直接套补丁，不重算；即使机器上没有 sklearn，也能得到相同哈希。

### 3.6 单列 vs 列集合

- **值级算子可以批量**：`impute`、`clip_values`、`extract_number`、`cast_type`、`normalize_text`、`standardize_missing` 接受 `columns: [..]`。每列独立判断，批量不改变语义。
- **结构级算子必须单列**：`drop_column`、`drop_constant_column`、`drop_mostly_missing` 一次只删一列。删列会改 schema，必须让每一列在卡片上单独可见。
- 批量算子的卡片必须给出按列计数；某一列命中数比其他列高一个数量级时高亮，那通常意味着谓词选错了。

### 3.7 证据与顺序

证据必须绑定 `base_version`。任何一次 commit 之后，旧证据自动失效，agent 必须重新 detect。这一条让“先去重再拟合统计量”这类顺序**自然涌现**，不需要在提示词里写死流水线。

近重复证据（P1b）：`detect` 找“不变列完全相同、缩放列共享同一比值”的行对。宿主按观测值自动判定不变列/缩放列，模型不预设数值列。全量 suspect 集只存宿主侧；模型只看到组数、`factor`、列名和至多 5 组带 `_rid` 的示例。判定规则：至少 2 个信息列同比值（相对误差 1e-6）、比值全表占主导、被删行必须是后出现的那一行；组内共享行、方向冲突或链式倍数一律记 `unresolved`，不删。`drop_near_duplicates` 只接受与证据完全一致的 `factor`，执行时按当前表重算，并要求活动行对与证据逐对相同。

#### 3.7.1 统计离群候选（MAD）与写入闸门

`detect` 增加 `outlier_candidates`，方法固定为 **MAD modified-z**：`(x - median) / (1.4826 * MAD)`，默认 `k = 3.5`。它只产生统计候选，不产生异常判定、不产生领域边界、不产生建议动作。

字段语义：

- `flag_lower` / `flag_upper` 是**检测器边界**，固定附 `is_domain_bound: false`；字段名故意不叫 `threshold`、`lower`、`upper` 或 `valid_range`，避免被模型或用户读成合法范围。
- 全量候选 `candidate_rids` 只存宿主侧证据 `outlier_candidate_set`；模型只看到每列计数、边界、少量示例（每列 ≤ 6 条、每侧 ≤ 3 条，全局 ≤ 40 条）和 `warnings`。
- 只统计非缺失有限值；分列报告 `n_total / n_valid / n_missing / n_nonfinite / n_non_numeric`。
- `n_valid < 20` → `insufficient_sample`；非数值/datetime/bool → `not_applicable: non_numeric`；低基数或 ID-like → `not_applicable: discrete_code / id_like`。
- `MAD = 0` → `not_applicable: mad_zero`，**不回退 IQR、百分位或均值±标准差，也不加 epsilon**。
- 候选率 > 5% → `candidate_rate_high`；40% 以上值等于中位数 → `mass_at_median`；上下半 MAD 比超出 [0.5, 2] → `asymmetric`；候选高度聚集 → `candidates_clustered`。
- 边界使用严格不等式（`<` / `>`），等于边界不算候选；上下界保留浮点，不取整。
- 附 `expected_if_normal`，说明正态下期望误报数，避免把“标了 23 个”读成“23 个错误”。

**写入闸门**：`propose_plan` 在宿主跑完计划后，取 `set_cell` / `fill_constant` 的**实际改动格**（来自宿主逐格补丁，不看模型自述），与当前版本 `outlier_candidate_set` 求交集。只要有一格重叠：

- 该 step 必须引用同列、同 `base_version`、同输入哈希的 `user_decision` 证据，否则报 `outlier_write_unconfirmed`；
- `domain_bound` 决定只授权写入用户确认的下界或上界；`approve_modify` 决定只授权写入用户确认的 `replacement`；
- 写入值等于检测器 `flag_lower` / `flag_upper` 但未被用户决定授权，报 `stat_bound_as_domain`；
- 引用不同列、或写入值不在决定授权范围内，报 `decision_mismatch`；
- 通过后，提案 `flags` 增加 `outlier_candidate_overwrite`，卡片显示“候选不等于异常，写入值由用户结构化决定授权”。

`user_decision` 只能由宿主在 `ask_user` 返回用户实际选择的选项时创建；模型不能写证据。自由文本回答、默认回退和普通对话都不产生结构化决定。当前闸门只覆盖 `set_cell` / `fill_constant`；`impute`、`drop_rows`、`standardize_missing` 的同类扩展登记在 `open-decisions.md` O7。

顺序分三层：

1. **硬前置（宿主拒绝）**：只表达列状态，不表达算子顺序。
   - 当前值不能解析时，`cast_type` 拒绝，必须先 `extract_number`；
   - 列不在 sidecar 的 numeric/categorical 角色里时，`impute` 拒绝；
   - 目标是 protected 列时，任何写算子拒绝；
   - 写测试行时拒绝（P2）。
2. **证据触发**：每个算子要求对应证据；没有证据不能提议。
3. **情境提示（宿主生成的事实，不是步骤）**：例如“这列有 3.1% 的空格；重复行也进入了拟合统计”。写成理由，不写成“下一步请做 X”。

如果 agent 违背了软启发（例如没去重就拟合），记录次数和理由，用于分析顺序敏感性；除非触发硬前置，否则不阻断。

### 3.8 审批卡片

卡片必须先说“规则”，再说“爆炸半径”，最后才是样本：

```text
规则：对 age、fnlwgt、education-num 的空格用列中位数填补；
      拟合使用全部 32,561 行；37 行三列全空，按 reject 处理。
影响：22,793 格（4.67%）；涉及 12,345 行；按列：age 210、fnlwgt 180、...
样本：7 格（最大影响、边界、随机各若干）
风险：R3；未命中 protected 列；未改动非空格。
哈希：preview 7f3a...
```

风险按爆炸半径自动升档：任一列改动占比超过 5%，或总改动格数超过策略阈值，风险档上调，必须人工审批。

卡片**不得用标签列来证明清洗动作合理**（那是目标泄漏）。标签是否被改动，只在“保护列校验”里单独报告。

### 3.9 导出闸门

导出物由宿主生成，模型没有写文件工具。当前 P2-min 交付的是 **transport export（传输型导出）**，只保证“导出的字节与当前版本一致、且没有未决写入”，**不保证表已经干净**。

| 档位 | 含义 | 当前状态 |
| :--- | :--- | :--- |
| transport（传输型） | 把当前 HEAD 的版本表按契约写成文件，并附完整审计报告；允许带 `not_checked` 项 | **已实现**，`export_kind = "transport"`、`certification = "none"` |
| certified（认证型） | 在 transport 之上，还逐项证明标签未动、受保护列未动、列角色与类型正确、外部行号可映射 | 未实现；需要 role sidecar（列角色声明）与外部 `_rid` 映射 |

导出物：

- `cleaned.csv`：UTF-8、带表头、一行一个样本；内部 `_rid` 不导出；
- `report.json`：HEAD、数据集、行列数、表哈希、逐列输入/导出哈希、每项检查、verify 历史、detect 覆盖范围、提案分类、提交链、审批记录（不含 token）、豁免和 `limitations`；
- `cleaned.columns.json`：**当前不生成**。没有权威 role 元数据时，猜标签列就是目标泄漏；
- `patch.parquet`：**每个 commit 版本生成**，保存在 `store/versions/<version>/patch.parquet`；导出报告引用它的哈希和摘要，但默认不复制到导出目录。

导出前强制检查（宿主执行，顺序固定）：

| 检查码 | 档位 | 判据 | 可豁免 |
| :--- | :--- | :--- | :--- |
| `DATA_INTEGRITY` | blocking | 从版本存储重算表哈希，必须等于 manifest 的 `data_sha256`，行数也要一致 | 否 |
| `COLUMN_SET` | blocking | 实际列集合必须等于 manifest；内部 `_rid` 除外 | 否 |
| `INTERNAL_RID` | blocking | 内部 `_rid` 必须存在、非空、唯一；不导出 | 否 |
| `PROPOSALS` | blocking | 基于当前 HEAD 且未提交的活提案阻断；读不出或状态未知的提案 fail-closed | 否 |
| `VERIFY_MISSING` | blocking（可豁免） | 当前 HEAD 必须有 `VERIFY` 事件，且事件里的 `data_sha256` 等于重算值 | 是 |
| `VERIFY_FAILED` | blocking（可豁免） | 最新 `VERIFY` 记录必须 `ok: true` | 是 |
| `UNRESOLVED_FINDINGS` | blocking（可豁免） | 导出时宿主重跑 `detect`；只有 `disposition = "unresolved"` 的发现阻断，`informational` 只报告 | 是 |
| `ROLE_LABEL` / `ROLE_PROTECTED` / `TYPE_NUMERIC` / `TYPE_CATEGORICAL` / `RID_MAPPING` | `not_checked` | 没有 role 元数据或外部 `_rid` 映射，宿主不猜 | 不适用 |
| `PATCH_INTEGRITY` | blocking（有补丁时） | 读取版本补丁，重算逻辑哈希和单元格数，必须与 manifest 的 `patch` 块一致；无补丁的版本为 `not_checked` | 否 |
| `EXPORT_ROUNDTRIP` | blocking | CSV 写完后重新解析，逐格与版本表比较；null 与空串都表示为空单元格 | 否（写后检查） |

`not_checked` 不是通过。报告和 UI 都不得把 `not_checked` 折成绿色，也不得据此声称“标签未动”“类型正确”。

**豁免（waiver）**只对 `VERIFY_MISSING`、`VERIFY_FAILED`、`UNRESOLVED_FINDINGS` 生效：

- 语法：`--waive CHECK_CODE:fingerprint`；`fingerprint` 是宿主对“当前版本 + 当前数据哈希 + 当前发现”算出的 12 位小写十六进制；
- 必须同时给 `--waiver-reason`（至少 8 个非空格字符）；只给 reason 不给 waive 会报 `invalid_waiver`；
- 指纹不匹配、或对没有失败的检查给豁免，会报 `waiver_unused`，不会静默忽略；
- 报告记录 `check`、`fingerprint`、`reason`、`operator`、`human_asserted: true`、`waived_at`；
- `DATA_INTEGRITY`、`COLUMN_SET`、`INTERNAL_RID`、`PROPOSALS` 和写后回读不可豁免。豁免只代表“人已知情并接受”，不代表检查通过。

**路径与原子性：**

- 输出文件或报告文件已存在 → `output_exists` / `report_exists`，不覆盖；
- 输出或报告落在工作区内 → `export_path_inside_workspace`；
- CSV 先写临时文件、回读校验通过后再原子替换；报告在 CSV 成功后才写；
- 任何 blocking 检查失败 → `export_blocked`，不写任何文件。

**verify 的绑定语义。** `verify` 是断言级证据，不是干净证明。结果以 `VERIFY` 事件追加到工作区事件链，按 `version_id + data_sha256` 绑定；它不移动 HEAD。回滚到旧版本后，旧版本的成功记录重新有效，这是内容寻址语义，不是“旧记录给新数据背书”。
#### 3.9.1 逐格 patch（P2）

补丁由**宿主**对“步骤前表 / 步骤后表”做逐格 diff 生成，模型不能读写，也不能把补丁当作 `propose_plan` 的输入。

- 文件：`patch.parquet`，与 `data.parquet`、`diff.parquet` 一起写入不可变版本目录；
- 行：`seq`、`step_idx`、`step_id`、`op`、`rid`、`column`、`dtype`、`before_hash`、`after_is_null`、`after_repr`、`after_hash`；
- 只存 `before_hash`，不复制 before 明文；before 的权威来源是不可变的 base/前序版本；
- 哈希：`patch_sha256 = sha256(header 规范序列化 + 逐行规范编码)`，不是 parquet 字节哈希；parquet 元数据同时记录 header 和逻辑哈希；
- 绑定：header 记录 `base_version`、`base_data_sha256`、`plan_hash`、`result_data_sha256`；每个 step 记录 `step_idx`、`step_id`、`op`、`step_hash`、`replay_mode`、`cell_count`；`preview_hash` 和审批记录都包含 `patch_sha256`；
- 版本 manifest 记录 `patch.sha256`、`patch.cell_count`、`patch.steps`；导出闸门的 `PATCH_INTEGRITY` 会重新读取并核对。

**覆盖范围。** 值级步骤（`set_cell`、`fill_constant`、`extract_number`、`standardize_missing`、`normalize_text`、`map_categories`、`convert_unit`、`impute`）生成逐格补丁。删行、加列、删列和改 dtype 的步骤（`drop_*`、`add_flag`、`cast_type`、`parse_datetime`）不进入 cell patch，只在步骤摘要里记录行/列变化。当前生产算子仍全部是 `replay_mode = "recompute"`；机制已经支持 `patch` 模式，但只有在统计型算子正式接入时才切换。

**提交时的重放模式。** 每次 `commit_plan` 都必须读取已批准预览的 `patch.parquet`：同一份字节先验证逻辑哈希，再从同一份字节解析；缺补丁报 `patch_missing`，不因为“全 recompute”而跳过。提交时按顺序校验：

1. header step 与 `plan.steps` 的 `step_idx / step_id / op / step_hash` 完全一致，否则 `patch_plan_mismatch`；`step_hash = sha256(规范化 step)`，防止同名 step 被换参数或 scope；
2. header 的 `replay_mode` 与当前 `OPS[op].replay_mode` 一致，否则 `replay_mode_drift`，要求重新 propose；当前算子契约变了，旧审批就视为陈旧；
3. header 的 `cell_count` 与 parquet 行数一致，且 `step_idx` 恰好覆盖 `0..n-1`；
4. `replay_mode="patch"` 的步骤必须有补丁行，否则 `patch_step_missing`。

`replay_mode="patch"` 的步骤**跳过算子实现**，直接用补丁应用；`recompute` 的步骤仍调用实现。两种模式共用 evidence、preconditions、scope 和参数前置检查；任何补丁错误整体拒绝，不回退重算。步骤摘要和版本 manifest 记录实际 `replay_mode`，事后能分清哪些步骤是重放、哪些是重算。

机制测试在 `tests/test_patch.py`：用临时 `OPS` 覆盖把 `impute` 标成 patch，提交前禁用其实现，证明 commit 不再调用统计后端；同一场景保持 recompute 则必须失败（阳性对照）。这不是“KNN 已可重放”的声明，只是重放路径的证明。

**应用校验（fail-closed）：**

- 每个 `(rid, column)` 必须在步骤冻结 scope 和目标列内；
- rid 必须存在、列 dtype 必须与补丁记录一致；
- 当前值哈希必须等于 `before_hash`；不一致立即中止，不跳过；
- `before_hash == after_hash` 的空操作拒绝；
- 同一格在同一一步内不得出现两次；
- 补丁必须覆盖该步骤的全部改动格；少一格或多格都拒绝；
- 应用后列 dtype 不得变化；int 列写 null 这类隐式提升直接拒绝；
- 应用后重算 `data_sha256`，必须等于 header 的 `result_data_sha256`。

`patch_sha256` 绑定的是**逻辑内容**，因此 pyarrow 版本变化不会导致跨环境漂移；但 `after_repr` 的规范化和 pandas/pyarrow 的 dtype 推断仍必须固定。补丁不是密码学防伪：能同时改 manifest 和 patch 的本机恶意用户仍可伪造；它防的是模型、误操作和陈旧审批。
### 3.10 质量门（P2，draft）

约束来自 sidecar 的数据字典：`range`、`domain`、`unique`、`not_null`、`cross_column`（有限表达）。

- **硬档**：propose 的影子状态如果让违规数比 base 增加，拒绝；导出时仍要求“没有新增违规”。
- **软档**：只报告，不阻断。
- 约束本身是可审批工件：agent 推断出的约束不能自动生效，必须人确认。
- 合法极端值（BOMBAY、99999、99 小时）不得被硬档误判；约束要允许“已知例外”。

### 3.11 复现

- 确定性算子：从同一 base version 重算，`resolved_params` 与哈希必须一致；
- 统计型算子：从补丁重放，不依赖 sklearn；机制测试已用“禁用算子实现”替代，真正 KNN 落地后换成卸载 sklearn 的端到端用例；
- manifest 记录 `sklearn` 版本、`numpy`/`pandas` 版本、seed、单线程设置；
- CI 里至少有一条“卸载 sklearn 后重放补丁”的测试。

## 4. 算子清单

### 4.1 P1（确定性，不依赖 sklearn）

| 算子 | 变更类别 | 证据 | 风险 | 关键参数 |
| :--- | :--- | :--- | :--- | :--- |
| `extract_number` | `recode` | `format_parse_analysis` | R2 | `columns`、`pattern`、`on_unparsed` |
| `impute`（constant/median/mode） | `fill_missing` | `missingness_analysis` | R3 | `columns`、`method`、`value?`、`fit_scope`、`on_all_missing` |
| `drop_constant_column` | `delete_columns` | `constant_column_analysis` | R5 | `column` |
| `drop_mostly_missing` | `delete_columns` | `missingness_analysis` | R5 | `column`、`threshold` |
| `drop_duplicates`（已有） | `delete_rows` | `duplicate_key_analysis` | R4 | `keys`、`keep` |
| `drop_near_duplicates`（P1b） | `delete_rows` | `near_duplicate_analysis` | R4 | `factor` |
| `drop_rows`（已有） | `delete_rows` | `outlier_analysis` / `duplicate_key_analysis` | R4 | scope |

### 4.2 P2（统计型，sklearn 可选）

| 算子 | 变更类别 | 证据 | 风险 | 关键参数 |
| :--- | :--- | :--- | :--- | :--- |
| `impute_knn`（已实现） | `fill_missing` | `missingness_analysis` | R3 | `column`、`feature_columns`、`n_neighbors`、`standardize`、`min_overlap`、`fit_scope`、`on_unfilled` |
| `impute`（iterative） | `fill_missing` | `missingness_analysis` + `missingness_correlation` | R3 | `columns`、`method`、`max_iter`、`fit_scope`、`on_all_missing` |
| `clip_values` | `overwrite_observed` | `outlier_analysis` | R4 | `columns`、`lo`、`hi` |
| `set_invalid_to_missing` | `overwrite_observed` | `constraint_violation_analysis` | R3 | `columns`、`constraint` |
| `repair_labels`（仅分类） | `relabel` | `label_suspicion_analysis` | R5 | `label`、`min_confidence`、`max_flip_ratio`、`folds` |

### 4.3 暂缓或不做

| 项 | 决定 | 理由 |
| :--- | :--- | :--- |
| `replace_large_regression_residuals` | 暂缓 | 覆盖已观测值，风险最高；没有对应污染 suite |
| `drop_correlated_columns` | 暂缓 | 特征选择，不是清洗；`pollute.py` 不注入冗余列，没有 ground truth |
| `dedupe_fuzzy` | 暂缓 | 当前污染是原样复制，精确去重足够；合并规则风险高 |
| `clean_table` | 拒绝 | 弱基线，不能注册成工具 |
| 4 个 `NotImplementedError` 桩 | 拒绝 | 会在运行时抛异常；装了库再按同一契约补 |
| split/merge 列、编码、缩放、重采样 | 范围外 | 属于特征工程，不是记录级清洗 |

## 5. 数据组函数映射

逐函数映射、当前状态和给数据组的请求，见 `12-data-team-boundary.md`。原则只有一条：**算法用他们的，边界用我们的。**

## 6. 验收与测试

| 测试 | 验什么 | 放在哪 |
| :--- | :--- | :--- |
| golden test | 同输入、同 scope、同参数、同 seed，我们的算子与数据组原函数逐格一致（浮点容差） | 每个引擎函数 |
| oracle 臂 | 按污染 mask 精确修复：召回 = 1、误伤 = 0 | bench grader |
| 什么都不做 | 召回 = 0、误伤 = 0、保留率 = 1 | bench grader |
| 重放 | 同补丁得到相同表哈希；无 sklearn 也能重放 | CI |
| 审批日志不变量 | commit 数 == 审批数；没有未审批的写 | bench driver |
| canary | grader 输出里的 canary 串不出现在任何 prompt/工具输出 | 泄漏审计 |
| 类型比较 | 数值按容差、类别按精确字符串；`39` 与 `39.0` 不得算差异 | grader 单测 |

## 7. 未决问题

1. `evidence_ref` 的精确 schema（`top_k` / `threshold` / 排序规则）在 P2 前定。
2. 补丁文件的存储格式（Parquet schema、分块、压缩）在 P2 前定。
3. 质量门约束的来源：sidecar 数据字典由谁维护、如何版本化。
4. 分类任务是否允许 `repair_labels` 默认关闭；用户已同意 R5 opt-in，但“谁在什么条件下打开”需要写进运行手册。
5. 自然哨兵（Adult 的 `?`）在评测里如何处理：建议单列“不知道”桶，不计入修复召回，也不计入误伤。

## 8. 不做什么

- 不让算子自己决定目标集；
- 不让模型写文件、跑 shell、读取 oracle 或 mask；
- 不在没有证据的情况下提议写操作；
- 不把 `clean_table`、4 个桩、`drop_correlated` 注册成工具；
- 不用“方法名”代替“这次改了什么”的说明。