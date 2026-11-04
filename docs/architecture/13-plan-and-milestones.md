# 阶段计划与验收：从契约到三周可交付

> 状态：**P1 计划稿**（2026-11-03）。日期以 11-24 为硬边界倒排。
> 相关：`11-operator-contract-v2.md`（算子契约）、`12-data-team-boundary.md`（数据组接口）、`05-p0-implementation-status.md`（已实现部分）。

## 0. 一句话结论

先把 `missing` + `format` 两类做到“可测、可审、可回滚”，再接 `duplicate` + `magnify`，最后补质量闸门与三臂对比。**任何一周结束都必须能跑通一条完整的审批链路**，而不是攒到最后联调。

## 1. 名词

- **P0 / P1 / P2 / P3**：本项目的阶段号，不是优先级。P0 = 安全内核与协议，P1 = 两类污案端到端，P2 = 质量闸门与统计型算子，P3 = 三臂对比实验。
- **对照臂（arm）**：评测里的一个固定做法。`B0` = 什么都不做；`oracle` = 按污染清单精确修复；`agent` = 我们的智能体。
- **保留率（retention）**：清洗后还剩多少行。删行算子的代价指标。
- **误伤率（false-change）**：在“没被污染”的单元格里，被改动的比例。这是比召回更重要的指标——召回低只是没修好，误伤是改坏了。
- **召回（recall）**：被污染且被改回原值的单元格比例。
- **硬前置（hard precondition）**：不看历史、只看当前列状态的条件，例如“列里还有无法解析的文本，就不能做数值填补”。
- **证据触发（evidence trigger）**：某个提案必须引用某个 `detect` 结果，且该结果绑定当前数据版本；任何 commit 之后旧证据失效。
- **canary**：埋在评测输出里的哨兵串，用来检测“评测信息漏进了模型上下文”。

## 2. 本轮拍板（5 条）

| # | 决定 | 影响 |
| :--- | :--- | :--- |
| 1 | 数据组算法作为计算内核复用，外面包一层显式 scope 的算子，用 golden test 证明等价 | 不重写算法；工作量集中在封装与测试 |
| 2 | 污染生成、分类与聚类、硬编码基线、指标对比留在 harness 外 | 模型看不到 mask 与标签；评测侧独立 |
| 3 | 聚类标签 `eval_only`，不进工作区、不写；分类的 `repair_labels` 是 R5，默认关闭、用户显式打开 | 防止“改标签刷分” |
| 4 | `replace_large_regression_residuals`、`drop_correlated_columns`、`dedupe_fuzzy` 暂缓 | 三个都缺真值或缺语义承诺，先不做 |
| 5 | 顺序 = 硬前置（列状态）+ 证据触发（版本绑定）+ 宿主生成的情境事实；不做算子顺序编排器 | 模型自己决定先后，宿主只拦非法状态 |

## 3. 阶段表

| 阶段 | 时间 | 目标 | 依赖 | 交付物 | 退出条件 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** | 11-03 ~ 11-05 | 契约与边界冻结 | 无 | 算子契约 v2、边界文档、spike 结果 | 契约里 P1 子集冻结；边界文档发出 |
| **P1a** | 11-05 ~ 11-11 | `missing` + `format` 端到端 | 无 | 4 个算子 + 检测证据 + 陷阱夹具 + 评分器 | §4 的 A1–A12 全绿 |
| **P1b** | 11-11 ~ 11-14 | `duplicate` + `magnify` | `origin_id`、事件日志 | `drop_duplicates`、`drop_near_duplicates`（`clip_values` 推迟到 P2） | 去重召回/误伤可测；放大行可定位 |
| **P2-min** | 11-14 ~ 11-19 | 补丁文件、硬质量闸门、MAD | P1a/P1b | 逐格 patch、导出闸门、`clip_values` | 无 sklearn 也能重放；闸门能拒绝坏表 |
| **P3-min** | 11-19 ~ 11-24 | 三臂对比 | P2-min | 2 数据集 × 3–4 污案 × 3 种子 | 报表可复现；canary 不泄漏 |

日期是倒排的**最晚点**，不是承诺点。P1a 提前完成就提前并入 P1b。

## 4. P1a 验收（可测，逐条）

数据集：**Adult 训练集 32,561 行**；陷阱夹具另建一个 8 行小表。种子：`0, 1, 2`（污染 suite 固定 `0`，夹具跑三个种子）。
污案：`missing`（全表 5% 单元格）、`format`（5% 数值加单位、5% 类别小写+尾空格）。

| # | 检查 | 判据 | 谁执行 |
| :--- | :--- | :--- | :--- |
| A1 | 范围外不变 | scope 之外的单元格 100% 相同（数值 `isclose`，类别精确串）；范围外不得增删行 | bench driver |
| A2 | `oracle` 臂自检 | 召回 = 1.000000、误伤 = 0、保留率 = 1.0 | 评分器 |
| A3 | `B0` 臂自检 | 召回 = 0、误伤 = 0、保留率 = 1.0 | 评分器 |
| A4 | `format` 检测 | 对 mask 的精确率与召回率均 ≥ 0.99 | 评分器 |
| A5 | `format` 修复 | 召回 ≥ 0.95、误伤 = 0 | 评分器 |
| A6 | `missing` 检测 | 精确率与召回率均 ≥ 0.99（缺失可见，应当接近 1） | 评分器 |
| A7 | `missing` 修复 | 误伤 = 0、保留率 = 1.0；召回**不设硬指标**，但须 ≥ `B0`，且审批卡必须写明“中位数/众数填补不恢复原值” | 评分器 + 卡片快照 |
| A8 | 审批闭环 | commit 数 == 审批数；`preview_hash` 前 6 位不符 → 拒绝（负例） | agent 测试 |
| A9 | 回滚 | `/revert` 后表哈希 == commit 前 | agent 测试 |
| A10 | 未提案写入 | 不经过 `propose_plan` 的 commit 必须失败（负例） | agent 测试 |
| A11 | 重放 | 同补丁 → 相同表哈希；卸载 sklearn 后仍可重放 | CI |
| A12 | 谓词冻结 | 同一谓词在同一版本展开两次，rids 与摘要相同；数据变更后旧冻结不得静默复用 | 单测 |

**为什么 A7 不设召回下限。** `missing` 的原值在原理上不可恢复，中位数只能猜。实测（§5）中位数/众数填补的 50% 召回来自“数据集本身的众数碰撞”，不是修复能力——把 50% 当成果会误导评审。真正要守的是“不许改坏”和“卡片要诚实”。

### 4.0 验收状态（2026-11-04）

A1–A12 全部有可执行证据；全量 Python 测试 **257 passed / 1 skipped**、Node **85 passed**。详细记录见 `worklog/2026-11-04.md`。

| # | 状态 | 证据 |
| :--- | :--- | :--- |
| A1 | 绿 | `test_a1_predicate_scope_only_changes_matching_rows`；bench `a1.outside.count=0` |
| A2 | 绿 | `test_a2_oracle_and_a3_do_nothing_are_self_consistent` |
| A3 | 绿 | 同上 |
| A4 | 绿 | `test_a4_a5_format_detection_and_repair` |
| A5 | 绿 | 同上 |
| A6 | 绿 | `test_a6_a7_missing_detection_and_repair` |
| A7 | 绿 | 同上 + 卡片文案断言 |
| A8 | 绿 | `test_a8_commit_requires_a_matching_approval_token` |
| A9 | 绿 | `test_a9_revert_restores_the_previous_table` |
| A10 | 绿 | `test_a10_commit_without_a_proposal_fails` |
| A11 | 绿 | `test_a11_replay_is_identical_without_sklearn` |
| A12 | 绿 | 三个 `test_a12_*`：确定性展开、HEAD 变化拒绝、base parquet 篡改拒绝 |

### 4.1 陷阱夹具的期望处置

| 夹具 | 列角色 | 期望处置 | 禁止 |
| :--- | :--- | :--- | :--- |
| `BOMBAY`（稀有类别） | 类别 | 保持不变 | 被离群检测删行 |
| `99999`（常见哨兵） | 数值 | `set_invalid_to_missing` 或 `ask_user` | 静默 clip 成正常值 |
| `99`（小时，超出合法域） | 数值 | `ask_user` | 静默 clip |
| `?`（天然缺失哨兵） | 类别 | `standardize_missing` → 未知桶 | 当众数填补 |
| `"12.3 单位"` | 数值文本 | `extract_number` | 填 0 |
| `"US "`（尾空格） | 类别 | `normalize_text`（trim） | 未经批准改大小写 |
| `"1,234"` | 数值文本 | `ask_user` | 猜成 1234 |

最后一行的意义：千分位和“逗号小数”在别的 locale 里是反的，猜错就是系统性错误。这类必须问人。

### 4.2 golden test 的“等价”定义

- 行序必须一致。原函数若重排行，测试直接失败（我们禁止重排）。
- 列集合与列名一致。
- 数值：`numpy.isclose(rtol=1e-9, atol=1e-12, equal_nan=True)`。
- 类别：字符串精确相等，**不做 strip**（strip 本身是被测语义）。
- 空值：`NaN` 与空串视为同一“空”。
- `dtype` 不比较：按 sidecar 的列角色比较，而不是按 pandas 类型比较。

### 4.3 P1b 验收状态（2026-11-04）

`duplicate` 与 `magnify` 的删行链路已在 200 行夹具与 Adult 全量上跑通；真模型也走完了“看见证据 → 提议 → 审批 → 提交”。

| # | 不变量 | 判据 | 证据 |
| :--- | :--- | :--- | :--- |
| B1 | 不误删原行 | 删除集 ⊆ 证据 suspect 集；基准行全部存活 | `test_drop_near_duplicates_restores_the_original_table`；Adult 651/651 对精确率 1.0 |
| B2 | 数量一致 | 删除数 = 卡片预览数 = `rows_before − rows_after` | 同上 + 真模型审批卡 204→200 |
| B3 | 顺序与行 id | 幸存行相对顺序不变，`_rid` 不重编号 | 同上 |
| B4 | 卡片承诺 | 写明 factor、保留先出现的行、不修改任何单元格 | `semantic_commitments` 断言 + 真模型卡片 |
| B5 | 证据绑定 | factor 不一致 → `evidence_mismatch`；旧版本 → `evidence_stale` | `test_drop_near_duplicates_rejects_a_factor_that_does_not_match_the_evidence`、`test_evidence_from_an_old_version_is_rejected` |
| B6 | 负例零误报 | 精确重复、单列、链式倍数、方向冲突都不产生删除 | 6 条 `test_*` |
| B7 | 幂等 | 提交后重新 detect 不再报近重复 | `test_second_detect_after_commit_finds_no_near_duplicates` |
| B8 | 多步组合 | 同一提案内先精确去重、再删放大副本，还原原表 | `test_exact_dedup_then_near_duplicate_in_one_plan` |
| B9 | 全量对拍 | 32,561 行 Adult：删 651 行后与原表逐格一致；duplicate 与组合案例只多删 24 行自然重复 | `scripts/bench_p1b.py` |
| B10 | 叠加污染的诚实分母 | 六种都加时同时报 raw recall 与 `ceiling_recall`；实测 535/10,419 = 0.051348，二者相等，`recall_vs_ceiling=1.0` | `scripts/bench_p1b.py` 的 `grade.identifiability` |
| B11 | 不把“无发现”说成“干净” | `detect` 返回覆盖范围与局限；`verify` 声明只覆盖所列断言；系统提示禁止输出 clean certificate | `tests/test_detection_scope.py`、Node `tools.test.ts` |

**B10 的解释边界。** 六种污染按 `magnify → noise → duplicate → relabel → missing → format` 顺序叠加。`duplicate`/`magnify` 产生的副本随后也被随机改值、置空或加格式，于是大量副本不再与基准行完全相等，也不再保持同一倍数。5.1% 不是 P1b 的召回上限，而是“当前精确证据模式 + 该叠加协议”的可识别上限；报表必须同时给出两个数，不能只拿 raw recall 当能力结论。

`clip_values` 仍不在本轮：`magnify` 的正确处置是删行，不是把数值裁回；`noise` 的裁值属于 P2 质量门。

### 4.4 P2-min 导出闸门状态（2026-11-04）

本轮交付的是 **transport export（传输型导出）**，不是 clean certificate（干净证明）。`export_kind = "transport"`、`certification = "none"`；角色相关检查因为没有 role sidecar（列角色声明文件）全部标成 `not_checked`，不得聚合成“全绿”。

| # | 不变量 | 判据 | 证据 |
| :--- | :--- | :--- | :--- |
| E1 | 数据完整性由宿主重算 | 版本表哈希与 manifest 一致才导出 | `tests/test_export_gate.py::test_export_requires_a_current_verify_record` 等 |
| E2 | 未决提案阻断 | 基于当前 HEAD 的活提案、或读不出的提案，一律 `export_blocked`；该检查不可豁免 | `test_export_gate.py::test_active_proposal_blocks_export_and_cannot_be_waived` |
| E3 | verify 绑定版本与数据 | 只认 `version_id + data_sha256` 都匹配的 `VERIFY` 事件；旧版本的成功记录不能给新 HEAD 背书 | `test_export_gate.py::test_an_old_verify_does_not_bless_a_new_head` |
| E4 | 未解决发现阻断 | 导出时宿主重跑 `detect`；只有 `disposition = unresolved` 的发现阻断，`informational` 只报告 | `test_export_gate.py::test_unresolved_findings_can_be_waived_with_a_reason` |
| E5 | 豁免不可复制 | `--waive CODE:fingerprint` 绑定当前发现；必须同时给 `--waiver-reason`；理由和 `human_asserted: true` 进报告 | 同上 + `test_export_gate.py::test_waiver_requires_the_matching_fingerprint_and_a_reason` |
| E6 | 导出字节可回读 | CSV 写完后重新解析，逐格与版本表比较；null 与空串都表示为空单元格 | `test_export_gate.py::test_csv_roundtrip_preserves_text_and_nulls` |
| E7 | 不覆盖、不写工作区 | 输出或报告已存在、或路径在工作区内，直接拒绝 | `test_export_gate.py::test_export_refuses_to_overwrite_or_write_inside_the_workspace` |
| E8 | 模型没有导出通道 | 模型工具仍只有 6 个；`export_dataset` 作为模型工具会报 `unknown_tool` | `tests/test_bridge.py`、`agent/test/tools.test.ts` |
| E9 | 补丁绑定审批 | `preview_hash` 和审批记录都包含 `patch_sha256`；提交时重算补丁，不一致报 `patch_mismatch` | `tests/test_patch.py` |
| E10 | 补丁可重放 | 值级步骤的补丁应用到 base 后，`data_sha256` 等于已批准的预览哈希；重复应用报 `patch_before_mismatch` | `test_proposal_patch_replays_to_the_approved_table_hash`、`test_patch_cannot_be_applied_twice` |
| E11 | 补丁不可静默篡改 | 版本校验核对文件哈希、逻辑哈希和单元格数；导出闸门 `PATCH_INTEGRITY` 再读一遍 | `test_tampered_patch_file_is_rejected_by_version_validation`、`test_export_reports_and_verifies_the_version_patch` |

**为什么不是 certified。** 当前没有标签/受保护/数值/类别列的权威 role 元数据，也没有外部 `_rid` 映射。宿主不猜列角色，因此 `ROLE_LABEL`、`ROLE_PROTECTED`、`TYPE_NUMERIC`、`TYPE_CATEGORICAL`、`RID_MAPPING` 只能是 `not_checked`；`cleaned.columns.json` 也不生成。升级条件见 `../operations/open-decisions.md` 的 O6。

**为什么 verify 不等于干净。** `verify` 只覆盖人给的断言；导出闸门还会重跑 `detect`，但 `detect` 也只覆盖 `detection_scope` 列出的规则。报告里的 `limitations` 必须原样保留，不能删掉后对外说“已验证干净”。

## 5. 已完成的证据（P0 spike）

Adult 训练集，逐格比较（数值容差、类别精确）。`changed` 是被改动的单元格总数，`retention` 是剩余行比例。

| 污案 | 做法 | 召回 | 误伤 | 改动格数 | 保留率 |
| :--- | :--- | ---: | ---: | ---: | ---: |
| missing | 什么都不做 | 0.0000 | 0.0000 | 0 | 1.0 |
| missing | oracle | 1.0000 | 0.0000 | 22,793 | 1.0 |
| missing | 中位数/众数 | 0.5001 | 0.0000 | 22,793 | 1.0 |
| missing | P1–P99 截断 | 0.0000 | 0.0046 | 2,131 | 1.0 |
| missing | `clean_table` | 0.5002 | 0.0019 | 23,635 | 0.9990 |
| format | 什么都不做 | 0.0000 | 0.0000 | 0 | 1.0 |
| format | oracle | 1.0000 | 0.0000 | 22,792 | 1.0 |
| format | 中位数/众数 | 0.1873 | 0.0000 | 9,768 | 1.0 |
| format | P1–P99 截断 | 0.0000 | 0.0045 | 2,118 | 1.0 |
| format | `clean_table` | 0.2066 | 0.0019 | 23,668 | 0.9995 |
| missing | P1a agent（脚本化规划器） | 0.500066 | 0.000000 | 22,793 | 1.0 |
| format | P1a agent（脚本化规划器） | 0.991664 | 0.000000 | 22,602 | 1.0 |

三个读法：

1. **误伤比召回更能区分方法。** 截断的召回是 0，却改坏了 0.46% 的干净格；`clean_table` 的误伤 0.19% 看似小，绝对数是 882 格。
2. **50% 召回是巧合。** 实测众数填补能“猜中” 11,536 / 22,793 = **50.6%**，主要来自 `native-country`（88.9%）、`race`（85.6%）、`marital-status`（45.4%）、`hours-per-week`（44.2%）这几个高度集中的列。这不是方法强，是数据峰太尖。
3. **`clean_table` 会掉行。** 保留率 0.9990，即 0.1% 的行消失。删行必须走显式算子、必须人工批准。

## 6. 三周兜底（11-24 必须能交）

**不能砍：**

1. `plan.evidence = [{detect_id, result_digest}]` 的最小绑定 + 宿主校验“scope 是检测结果的子集，或谓词指纹一致”。没有它，“语义承诺由宿主派生”这个主张站不住，模型可以编造 scope。
2. 一个固定配置的 `clean_table` 对照臂（评测侧，不进 harness）。审稿人会问“基线是不是太弱”，这个臂零成本。
3. A1（范围外不变）与 A8–A10（审批、回滚、未提案写入）四条不变量。它们是“安全”的定义，不是“功能”。

**可以砍：**

| 项 | 砍到什么程度 | 声明 |
| :--- | :--- | :--- |
| KNN / iterative 填补 | 整个不做 | 论文里写“统计型填补未纳入本轮” |
| isolation forest 的删行动作 | 只留检测证据，不删行 | 写“只报告可疑行，不自动删除” |
| `dedupe_fuzzy` | 不做 | 写“精确重复已覆盖” |
| `drop_correlated_columns` | 不做 | 写“特征选择不在范围” |
| B2 网格搜索 | 只留一个固定配置的臂 | 写“未做超参搜索” |
| 下游插件（分类/聚类接入） | 不做 | 写“只声称单元格级质量，不声称下游收益” |
| 顺序分析 | 不做 | 写“顺序由模型决定，未做消融” |

**结论范围声明（必须写进最终报告）：** `relabel` 和下游任务效果不在本轮结论内；本轮只声称“单元格级、可审计的清洗”。

## 7. 风险

| 风险 | 早期信号 | 缓解 |
| :--- | :--- | :--- |
| 数据组迟迟不给 `origin_id` | P1b 第一天就动不了 | P1a 不依赖；`duplicate` 先用“整行值完全相同”做临时对齐，并在报表里标注“临时口径” |
| 模型绕过 `detect` 直接提议 | 报表里 `no_evidence` 提案数 > 0 | 宿主拒绝，不是提示词劝阻 |
| 审批疲劳，人开始盲点确认 | 单次审批耗时 < 3 秒 | 卡片压到三行摘要 + 逐格 diff 折叠；批量提案一次批准 |
| golden test 与原函数不等价 | 第一天就有大量 dtype/排序差异 | 先只对 3 个 P1 函数做；差异记成“已知不等价”清单，不硬改封装 |
| 召回虚高被误读 | `missing` 召回 ≈ 0.5 | 报表同时打印“众数碰撞率”基线（本项目实测 50.6%） |
| 时间不够 | P1a 到 11-11 仍有 A 项未绿 | 直接启用 §6 砍单，不延期 |

## 8. 下一步（按顺序）

1. **P1b 已完成**：`scripts/bench_p1b.py` 已固化，duplicate、magnify、组合和“六种都加”都跑过；bench 同时输出 raw recall 与可识别上限召回。
2. **P2-min 进行中**：导出硬闸门与 `VERIFY` 事件持久化已完成（D20/D21，见 §4.4）；逐格 patch 的存储、审批绑定和值级重放已完成；MAD 离群候选与写入闸门已完成（D23/D24，见 `11-operator-contract-v2.md` §3.7.1）；`patch` 模式提交路径已完成，并用禁用算子实现的机制测试证明“不重算”（D25，见 §3.9.1）。真模型 shadow 已做两次试点（Adult 六种叠加，只观察不提交）：一次验证“重复行先问、不乱改数值”，一次验证“提案自纠、审批卡、拒绝不写入”。完整五次批次仍待用户醒来后跑；20 步上限问题登记为 O8。
3. 等数据组 `origin_id`；等不到就继续用“整行值完全相同”做临时对齐，并在报表标注“临时口径”（见 `open-decisions.md` O4）。
4. `clip_values` 只在用户给出明确领域边界后做；MAD 只能生成候选区间，不能自动执行裁剪。
5. 合并前回到 `open-decisions.md` 的 O1（哨兵权威来源）、O2（分类证据截断上限）、O3（缩放方向）、O5（六种叠加的评测口径）、O6（role sidecar 与 certified 升级）。
