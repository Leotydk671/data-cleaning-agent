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

现有的 13 个算子都是“显式 scope + 单列 + 确定性函数”，宿主能算 diff、能写语义承诺。数据组的函数是另一套调用约定：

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
| `impute` | 该列当前为空的格 |
| `extract_number` | 该列当前非空、但不能直接解析为数字的格 |
| `clip_values` | 该列所有非空格 |
| `standardize_missing` | 命中 `sentinels` 的格 |
| `drop_rows` | 整行 |
| `drop_duplicates` | 被判为重复、且按 `keep` 要删的行 |

模型不能自己发明“只改第 3、7、12 格”这种单元格谓词。要缩小范围，只能收窄行 selector，或者用 `set_cell` 逐格写。

**冻结规则**：propose 时把目标集展开成具体单元格/行集合，计算 `target_digest`，写入提案和 manifest。提交时只执行冻结集；集合漂移（数据变了、行没了、列没了）就中止。

### 3.2 变更类别

| 类别 | 含义 | 典型算子 | 默认风险 |
| :--- | :--- | :--- | :--- |
| `retype` | 只改表示，不改逻辑值 | `cast_type` | R1 |
| `recode` | 同一个逻辑值的标准化写法 | `normalize_text`、`map_categories`、`convert_unit`、`merge_category_spelling` | R2 |
| `fill_missing` | 空 → 值 | `impute`、`fill_constant` | R3 |
| `overwrite_observed` | 已观测的非空值 → 另一个值 | `extract_number`、`clip_values`、`set_invalid_to_missing`、`repair_residuals` | R4（批量或涉及标签时 R5） |
| `delete_rows` | 删行 | `drop_rows`、`drop_duplicates` | R4 |
| `delete_columns` | 删列 | `drop_column`、`drop_constant_column`、`drop_mostly_missing` | R5 |
| `relabel` | 改标签 | `repair_labels` | R5 |
| `annotate` | 只加标记，不改数据 | `add_flag` | R0 |

变更类别由算子固定，不由模型声明。卡片必须写出类别；`overwrite_observed` 和 `relabel` 必须单独高亮。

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
| 标签修复的置信度与上限 | `min_confidence`、`max_flip_ratio`、`folds` |

原则：**默认值可以来自数据组的经验，但必须出现在参数表里，不能藏在函数体内。**

### 3.4 拟合范围（`fit_scope`）

统计型算子的统计量（中位数、众数、KNN 邻居、孤立森林阈值、回归系数）只能从 `fit_scope` 指定的行产生。

- P1：只支持 `all`。因为 bench 只把训练表物化进 workspace，测试表不进入。
- P2：支持 `train`，宿主校验 `fit_scope ⊆ train`；`apply_scope` 可以与 test 行相交，但值级补丁一律拒绝写 test 行。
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

导出物由宿主生成，模型没有写文件工具：

- `cleaned.csv`：UTF-8、带表头、一行一个样本；内部 `_rid` 按导入映射反查回外部 `_rid`；
- `cleaned.columns.json`：`{dataset, label, numeric, categorical}`，从最终 manifest 推导，不由模型填写；
- `report.json`：每步的 op、scope、证据 id、变更类别、`resolved_params`、目标集摘要、未解决问题；
- `patch.parquet`（P2）：逐格补丁。

导出前强制检查：

1. 标签列存在，且内容哈希与输入一致（除非显式调用了 `repair_labels` 且已审批）；
2. 每个 protected 列的内容哈希与输入一致；
3. 每个 numeric 列能被 `float()` 读入，且没有空值；
4. 每个 categorical 列非空；
5. 列集合与 manifest 一致；
6. 外部 `_rid` 唯一、非空、能反向映射。

任何一条不过，**不导出**，返回结构化错误，agent 必须修或问人。

### 3.10 质量门（P2，draft）

约束来自 sidecar 的数据字典：`range`、`domain`、`unique`、`not_null`、`cross_column`（有限表达）。

- **硬档**：propose 的影子状态如果让违规数比 base 增加，拒绝；导出时仍要求“没有新增违规”。
- **软档**：只报告，不阻断。
- 约束本身是可审批工件：agent 推断出的约束不能自动生效，必须人确认。
- 合法极端值（BOMBAY、99999、99 小时）不得被硬档误判；约束要允许“已知例外”。

### 3.11 复现

- 确定性算子：从同一 base version 重算，`resolved_params` 与哈希必须一致；
- 统计型算子：从补丁重放，不依赖 sklearn；
- manifest 记录 `sklearn` 版本、`numpy`/`pandas` 版本、seed、单线程设置；
- CI 里至少有一条“卸载 sklearn 后重放补丁”的测试。

## 4. 算子清单

### 4.1 P1（确定性，不依赖 sklearn）

| 算子 | 变更类别 | 证据 | 风险 | 关键参数 |
| :--- | :--- | :--- | :--- | :--- |
| `extract_number` | `overwrite_observed` | `format_parse_analysis` | R2 | `columns`、`pattern`、`on_unparsed` |
| `impute`（constant/median/mode） | `fill_missing` | `missingness_analysis` | R3 | `columns`、`method`、`value?`、`fit_scope`、`on_all_missing` |
| `drop_constant_column` | `delete_columns` | `constant_column_analysis` | R5 | `column` |
| `drop_mostly_missing` | `delete_columns` | `missingness_analysis` | R5 | `column`、`threshold` |
| `drop_duplicates`（已有） | `delete_rows` | `duplicate_key_analysis` | R4 | `keys`、`keep` |
| `drop_rows`（已有） | `delete_rows` | `outlier_analysis` / `duplicate_key_analysis` | R4 | scope |

### 4.2 P2（统计型，sklearn 可选）

| 算子 | 变更类别 | 证据 | 风险 | 关键参数 |
| :--- | :--- | :--- | :--- | :--- |
| `impute`（knn/iterative） | `fill_missing` | `missingness_analysis` + `missingness_correlation` | R3 | `columns`、`method`、`n_neighbors`/`max_iter`、`fit_scope`、`on_all_missing` |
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