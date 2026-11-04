# 决策台账

> 用途：一页看完“已经定了什么、在哪生效、什么时候定的”。
> 规则：拍板即入账；**未决**的进 `open-decisions.md`，不要混进这里；每条只写一句结论和生效位置，细节留在被引用的文档里，避免同一事实两处维护。
> 起点：本台账自 2026-11-03 起记。更早的决定散落在各文档，列在 §3 便于回填，未回填的不假装有日期。

## 1. 已拍板（2026-11-03 起）

| # | 日期 | 决定（一句） | 生效位置 | 代价 / 备注 |
| :--- | :--- | :--- | :--- | :--- |
| D1 | 2026-11-03 | 数据组的清洗算法作为计算内核复用，外面包一层显式 scope 的算子，用 golden test 证明等价 | `architecture/11`、`architecture/13` §2 | 不重写算法；工作量集中在封装与测试 |
| D2 | 2026-11-03 | 污染生成、分类与聚类、硬编码基线、指标对比留在 harness 外 | `architecture/12` §2 | 模型看不到 mask 与标签 |
| D3 | 2026-11-03 | 聚类标签 `eval_only`、不进工作区、不写；分类的 `repair_labels` 是 R5，默认关闭 | `architecture/13` §2 | 防止“改标签刷分” |
| D4 | 2026-11-03 | `replace_large_regression_residuals`、`drop_correlated_columns`、`dedupe_fuzzy` 暂缓 | `architecture/11` §4.3 | 三个都缺真值或缺可写清的语义承诺 |
| D5 | 2026-11-03 | 顺序 = 硬前置（列状态）+ 证据触发（版本绑定）+ 宿主事实；不做算子顺序编排器 | `architecture/11` §3 | 模型自己决定先后，宿主只拦非法状态 |
| D6 | 2026-11-03 | golden 向量里放真实数据抽样行（Adult 200 行，`format`/`missing` 两类）；向量用 parquet，头部记 sha256、依赖版本、seed；另加 skipif 的全量对拍 | P1a 测试、`architecture/13` §4.2 | 仓库里会有数据行（公开数据集，无隐私问题）；重新生成向量需要数据组的包 |
| D7 | 2026-11-03 | `format` 与 `missing` 用两套“修好了”的判定：`format` 按原值（召回 ≥ 0.95）；`missing` 按“策略一致 + 卡片诚实”，不设召回线，原值命中率只进报表 | `architecture/13` §4 的 A5 / A7 | 避免把“众数碰撞”当成修复能力（实测 50.6%） |
| D8 | 2026-11-03 | 数据组函数与我们的语义冲突时，默认偏离并写进“已知有意偏离”清单；只有影响可复现性时才 bug-compatible | `architecture/12` §3、`architecture/13` §4.2 | 偏离要能被评审解释，不能静默 |
| D9 | 2026-11-03 | 11-24 前不跑真模型做 P1a 验收；用脚本化规划器，真模型放到 P1b 第一件事 | `architecture/13` §3 / §6 | 脚本化规划器能验完全部 A 项；真模型验的是“会不会用工具”，属于另一层 |

| D10 | 2026-11-04 | 多列算子的证据按列绑定，并在执行后核对“改动数 ≤ 证据问题数”的上界；提案不保存全量 rids | `architecture/11` §3.1、`src/dq_core/ops.py` | 堵住“拿 A 列证据改 B 列”；上界是廉价替代，不是逐格证明 |
| D11 | 2026-11-04 | 歧义数字、日期样式、ASCII 粘连标识符不得被 `extract_number` 改写；宿主产生 `ambiguous_numeric_text_skipped` 标志，模型应走 `ask_user` | `architecture/11` §3.1、`src/dq_core/cell_text.py` | 宁可少修，不可把 `"1,234"` 猜成 `1` |
| D12 | 2026-11-04 | 内置保守哨兵集；`impute` 不以其为填补来源，`map_categories` 源/目标命中即拒绝，`standardize_missing` 负责“未知桶” | `architecture/11` §3.1、`src/dq_core/cell_text.py` | 哨兵集是否改由数据组 sidecar 声明，见 `open-decisions.md` O1 |
| D13 | 2026-11-04 | 案例变体只在“有尾随/前导空白签名”时合并；纯大小写差异不自动合并 | `src/dq_core/session.py`、`tests/test_p1a_acceptance.py` | 代价：纯大小写污染本版不修，已知有意偏离 |
| D14 | 2026-11-04 | golden 向量提交为 200 行 parquet + `header.json`（sha256、依赖版本、seed）；全量对拍用 skipif | `tests/fixtures/golden/`、`tests/test_golden_vectors.py` | 向量里保留真实抽样行；偏离写在 header 与 worklog |
| D15 | 2026-11-04 | 放大副本用独立证据 `near_duplicate_analysis` 和新算子 `drop_near_duplicates(factor)`：宿主自动发现不变列/缩放列，全量 suspect 集不进模型与提案；效果要求“≥2 个信息列同比值、比值占主导、被删行在后”；共享行/方向冲突/链式倍数转 `unresolved` | `src/dq_core/near_duplicate.py`、`architecture/11` §3.1/§3.7/§4.1、`tests/test_p1b_near_duplicates.py` | 真模型探针证实：旧 `detect` 下放大行完全不可见；新算子 factor 必须与证据一致 |
| D16 | 2026-11-04 | `drop_duplicates` 的卡片必须写明“保留每组第一条、删除其余行，包括原表本来就有的重复行” | `src/dq_core/approval_view.py` | Adult 实测：9,768 行污染副本 + 24 行自然重复 = 删 9,792 行；不能悄悄删 |
| D17 | 2026-11-04 | 同一提案可含多个删行步骤，但证据按“当前表重算的活动行对”校验：只有不影响近重复对的前置步骤才被接受，否则 `evidence_stale` | `src/dq_core/ops.py` `_verify_near_duplicate_evidence` | 允许“先精确去重、再删放大副本”；改值或删到基准行会中止 |
| D18 | 2026-11-04 | “检测器没报”不等于“表干净”：`detect` 必须返回覆盖范围与局限，`verify` 必须声明只覆盖所列断言；模型不得输出 clean certificate | `src/dq_core/session.py`、`agent/src/system-prompt.md`、`tests/test_detection_scope.py` | 防止在 95% 副本残留时因“无发现”而误报完成 |
| D19 | 2026-11-04 | bench 同时报 raw recall 与 `ceiling_recall`；叠加污染下的低召回先按“可识别上限”解释，不在没有 provenance 时把 raw recall 当能力结论 | `scripts/bench_p1b.py`、`architecture/13` §4.3 B10 | 六种都加实测 535/10,419，raw 与 ceiling 都是 0.051348 |
| D20 | 2026-11-04 | 导出是宿主专属的 **transport export**，不是 clean certificate：导出时由宿主重算数据哈希、重跑 detect、检查活提案与当前版本 verify；角色相关六条因无 role 元数据只能标 `not_checked` | `src/dq_core/export.py`、`docs/architecture/11` §3.9.1、`tests/test_export_gate.py` | 不猜标签/受保护列，不伪造 `cleaned.columns.json`；后续有 sidecar 才升级 certified |
| D21 | 2026-11-04 | `verify` 结果作为 `VERIFY` 事件追加到工作区事件链，按 `version_id + data_sha256` 绑定；导出只认当前 HEAD 且数据哈希一致的记录，旧版本的成功 verify 不能给新 HEAD 背书 | `src/dq_core/workspace.py`、`src/dq_core/session.py`、`tests/test_export_gate.py` | verify 仍是断言级证据，不是干净证明；回滚到旧版本后旧记录重新有效，这是内容寻址语义 |
| D22 | 2026-11-04 | 逐格 patch 由宿主对“步骤前表/步骤后表”生成；只存 `before_hash` 与 after 规范表示，逻辑哈希绑定 `base_version + plan_hash + result_data_sha256`；`preview_hash`、审批记录和版本 manifest 都覆盖 `patch_sha256`；当前所有算子 `replay_mode = "recompute"`，补丁先作审计与双路径测试 | `src/dq_core/patch.py`、`architecture/11` §3.9.1、`tests/test_patch.py` | 统计型算子接入后才把对应步骤改成 `replay_mode = "patch"`；补丁不是密码学防伪，防的是模型、误操作和陈旧审批 |
| D23 | 2026-11-04 | `detect` 增加 MAD modified-z 离群候选：默认 `k = 3.5`，只产生统计候选；`flag_lower` / `flag_upper` 固定 `is_domain_bound: false`；MAD=0、样本不足、非数值、ID-like 一律 `not_applicable`，不回退其它统计量 | `src/dq_core/outliers.py`、`src/dq_core/session.py`、`architecture/11` §3.7.1、`tests/test_outliers.py` | 候选不是异常，不等于已处理；MAD 看不见范围内的噪声，双峰时可能无候选 |
| D24 | 2026-11-04 | 覆盖离群候选格的 `set_cell` / `fill_constant` 必须引用同列、同版本、用户实际选择的 `user_decision`；结构决定只由宿主在 `ask_user` 选项被选中时创建，自由文本/默认回退不授权；拒绝码 `outlier_write_unconfirmed` / `stat_bound_as_domain` / `decision_mismatch` | `src/dq_core/outlier_guard.py`、`src/dq_core/session.py`、`agent/src/question.ts`、`architecture/11` §3.7.1、`tests/test_outliers.py` | 防止模型把统计边界当领域边界、用通用写算子模拟裁剪；`impute` / `drop_rows` 的扩展见 O7 |
| D25 | 2026-11-04 | 提交时总是读取已批准预览补丁；计划定步骤身份（`step_hash`），补丁 header 定 `replay_mode`，当前 `OPS` 只做一致性断言；`patch` 步骤跳过算子实现，`recompute` 步骤照常执行；任何不一致报 `patch_plan_mismatch` / `replay_mode_drift` / `patch_step_missing`，绝不回退重算 | `src/dq_core/patch.py`、`src/dq_core/ops.py`、`src/dq_core/session.py`、`architecture/11` §3.9.1、`tests/test_patch.py` | 预览补丁被清理后旧提案不能提交，这是有意的 fail-closed；生产算子仍全部 `recompute`，机制测试只证明重放路径 |

| D26 | 2026-11-04 | KNN 填补做成独立算子 `impute_knn`，不塞进 `impute` 的 method：读集（特征列）≠ 写集（目标列），且 `model_based_imputation` 必须成为算子表的静态属性而不是动态约定；实现用纯 numpy 的 nan-euclidean，sklearn 只在测试里作差分 oracle | `src/dq_core/knn.py`、`src/dq_core/ops.py`、`src/dq_core/contracts.py`、`architecture/11` §4.2、`tests/test_knn.py` | 不引入 scipy/sklearn 运行时依赖；邻居并列按 `(dist, _rid)` 稳定排序，保证跨机器重放一致 |
| D27 | 2026-11-04 | `impute_knn` 只写目标列的缺失格，写回必须用该列已声明的表示（string 按观测小数位半偶舍入、`decimal[s]` 量化到 s、`int64` 非整数即拒绝）；`feature_columns` 必须显式且与目标列不相交；合格 donor 不足 k 时不填、不退化均值；哨兵与不可解析格按坐标掩码，不整行剔除 | `src/dq_core/ops.py`、`src/dq_core/knn.py`、`tests/test_knn.py` | 已知有意偏离：结果不与数据组函数逐值相等（有舍入、不填零、不改其他列）；`standardize` 必填，`none` 用于对齐基线 |
| D28 | 2026-11-04 | 工作区可声明 `protected_columns`（`dq init --protected`），任何计划步骤只要写入受保护列就以 `protected_column_write` 拒绝；列表进入 `Policy.version()`，变更会使旧提案失效 | `src/dq_core/workspace.py`、`src/dq_core/session.py`、`src/dq_core/cli.py`、`tests/test_knn.py` | 目前是“禁止写入”，不是“需要额外审批”；标签列由操作者在建库时声明，模型无法在会话内修改 |
| D29 | 2026-11-04 | 审批卡增加 KNN 留出回测（确定性哈希抽 5% 已观测格，报告 KNN 与中位数基线的 MAE）；回测属于解释信息，放在 `step_details`、不进 `preview_hash`，提交时不重算 | `src/dq_core/knn.py`、`src/dq_core/approval_view.py`、`src/dq_core/session.py`、`tests/test_knn.py` | 随机留出只估计 MCAR 情形；缺失非随机时真实误差更大，卡片上必须写明 |
| D30 | 2026-11-04 | `auto` 档本期不做；未来若做，语义是“事先授权 + 事后可回滚 + 报告诚实”，不是“放宽检查”。model-based 填补、删行、改列集、`cast_type`、类别合并永远不进入免审批白名单 | 本文档 §2、`open-decisions.md` O9 | 方法强弱与审批权限正交：越依赖模型判断的方法，越不能靠“档位”自动放行 |

## 2. P1a 的执行顺序（同一次拍板的产物）

薄评分器（1 天上限）→ 两个新算子 → 列级证据 → 复用已有算子做对拍 → A8–A10 负例 → 脚本化端到端。**尺子先行，但尺子要薄。**

## 3. 更早的决定（待回填日期）

| # | 决定 | 权威位置 |
| :--- | :--- | :--- |
| — | 以 Pi 为 harness 底座、按 A-lite 扩展，不全自研也不 fork 后改 | `concepts/00-start-here.md`、`architecture/01` |
| — | 模型只看到 6 个工具（`inspect` / `profile` / `detect` / `propose_plan` / `verify` / `ask_user`），无 shell / 文件读写 | `architecture/01`、`04` |
| — | 写操作必须“预览 → 人输入 `preview_hash` 前 6 位 → commit → verify → 可 `/revert`” | `architecture/04`、`09` |
| — | 审批卡上的语义承诺由宿主派生，不靠模型自觉 | `architecture/10` |
| — | 13 个算子 + 风险分级 R0–R5 + 8 类变更 | `architecture/11` |
| — | CLI 先行，桌面端后置；桌面端预留接口 | `architecture/01`、`06` |
| — | oracle 只出现在评测侧，不进 agent 可见面 | `evaluation/01` |

## 4. 怎么用这张表

- 每次拍板：先在这里加一行，再去改被引用的文档；顺序反了会出现“文档写了、台账没记”。
- 每周结束：扫一遍 `open-decisions.md`，看有没有触发条件已经满足的。
- 发现两处说法不一致：以本表指向的权威位置为准，其余位置改成指针。