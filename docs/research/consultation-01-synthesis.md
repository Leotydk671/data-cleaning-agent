# Claude 审阅综合与待拍板事项

原始意见见 `consultation-01-claude.md`，本文件只记录我的判断，不替代原始记录。

## 一句话结论

Pi + A-lite 的工程骨架可以保留；真正决定实验成败的不是 Agent 循环，而是**行身份、split、test 冻结、独立 eval 和批量审批**。这些必须在写 Agent 之前定死。

## 我认为必须改的五件事

| 问题 | 当前设计 | 建议 | 为什么必须改 |
|---|---|---|---|
| test 集语义 | Agent 能看到 test，`drop_rows`/`drop_duplicates`/`set_cell` 可以作用于 test | benchmark 模式下 test 行成员冻结；test target 不进入 public；行级算子和 `set_cell` 只允许作用于 train；所有统计量只在 train 上 fit | 不同 run 的 test 集不同，下游指标不可比；删难样本可以直接刷分 |
| 行身份 | `_rid` 由 ingest 分配 | 数据组在交付时提供稳定行键；ingest 只复制，不重新排序、不跳行 | ingest 与数据组的行映射一旦错位，cell 级指标会静默算错 |
| split | ingest 在带噪表上按 8:2 随机分 | 数据组按干净实体分配 split；重复行和注入行继承来源实体的 split | 注入重复行跨 train/test 会造成泄漏 |
| 批量自主性 | 无 TTY 时 review/guarded fail-closed，只有 auto 能跑 | 增加 `ApprovalProvider` 接口，至少支持 `tty`、`scripted:approve_all`、`scripted:deny_ge_R4` | 否则“多级自主性”没有实验数据，只有口头设计 |
| 评测 | 以清洗后的数据和 Agent 的 model_ready 为主 | 独立 eval；固定 model_ready；B0/B1/B2 三个 baseline；cell 级修复率、损伤率、行级 P/R、下游指标、行为指标分开报告 | 没有 B1，无法证明 LLM Agent 比规则清洗更有价值；混入特征工程会污染结论 |

## 我对 Claude 意见的取舍

| Claude 建议 | 我的判断 | 处理 |
|---|---|---|
| 删除 Pydantic→TypeBox 构建期生成 | 同意 | 改为 Pydantic 输出 JSON Schema，TS 端运行时包装；少一条构建链 |
| 删除文件锁或乐观锁之一 | 基本同意，但保留 `expected_version` | 单用户单 run 不需要复杂跨平台锁；保留版本校验、临时文件加原子 rename、审批绑定 |
| dry-run 不作为独立模式 | 同意 | 并入 `propose_plan` 的预览，返回影响行数、单元格数、前后样例 |
| 删除 `convert_unit` | 条件同意 | 如果噪声清单没有单位问题，v1 不实现；保留接口 |
| 删除或严格限制 `set_cell` | 保留但严格限制 | 只允许 train、设置单 run 次数上限、单独统计；它是真实清洗的逃生口，不应完全删除 |
| 砍掉聚类 | 不完全同意 | 保留 `classification`/`clustering`/`none` 三种任务接口；v1 先做分类，聚类作为第二个任务接入。每次 run 的任务由配置固定，Agent 不自主选择 |
| 任务选择作为实验变量 | 同意 | 主实验固定任务；“Agent 能否选对任务”单独做小实验，不能混入主结果 |
| auto 永不 publish 与端到端冲突 | 同意澄清 | eval 读取 run 的 HEAD，不依赖 publish；publish 只是人工导出/授权，不是实验产物 |
| auto 可以提交 R4/R5 | 同意，但加硬红线 | 不改 target 语义、不动 test 行成员、单次删行和删列有上限；红线由 policy 确定性执行 |
| 格式无关 | 降级表述 | 准确说法是“ingest 规范化为二维表后，支持格式之间无关”；不宣称嵌套 JSON、多表关联无关 |
| 记忆系统和上下文压缩 | 不进 v1 | 先做通基础闭环；记忆作为后续研究变量单独接入 |

## 需要你拍板的六件事

### A. benchmark 是否冻结 test

推荐：**是**。benchmark 模式下：

- public 中 test 行的 target 为空或删除；
- Agent 只能看 train 的 profile/detect；
- test 只允许确定性 transform，不允许 drop、set_cell、改 target；
- eval 在 oracle 干净 test 上评分。

代价：Agent 不能在 test 上做“逐格修复”，但这本来就不是可泛化的清洗能力。

### B. 行身份用显式 `row_key` 还是物理序号

推荐：**benchmark bundle 强制一个不透明的 `row_key` 列**。

- 数据组在 public 和 oracle 行映射中使用同一个 `row_key`；
- `row_key` 随机、不含噪声信息、不得作为特征；
- ingest 只校验和复制，不重新生成；
- 外部无 `row_key` 的数据可以走 `src_ordinal` 兼容路径，但不能用于 cell 级 oracle 评测。

这比“CSV 物理行序号”稳，能避开空行、引号换行、Excel 表头等解析差异。

### C. 基础版是否实现脚本审批器

推荐：**是**。不是实现 `dq approve/resume` 命令，而是实现 `ApprovalProvider` 接口：

- `tty`：交互式；
- `scripted:approve_all`：全部同意，用于测上限；
- `scripted:deny_ge_R4`：拒绝高风险，用于测保守用户；
- 将来桌面端再加 `stdio`。

没有它，review/guarded 在无头实验中无法运行。

### D. 任务是否固定

推荐：**每次 run 由 `task.json` 固定任务**；Agent 不自主选择任务。三种任务接口都保留，v1 先打通分类，聚类随后接入，`none` 用于只做清洗和报告。

### E. v1 范围是否按下面砍

推荐砍掉或推迟：

- Pydantic→TypeBox 代码生成；
- 桌面端 stdio 协议设计（只保留事件 JSONL 文件）；
- dry-run 作为独立模式（并入 propose_plan 预览）；
- `convert_unit`（没有对应噪声就不做）；
- 跨平台文件锁（保留版本校验和原子写）。

保留：

- 7 个领域工具；
- 三档自主性；
- `set_cell` 的受控版本；
- `classification`/`clustering`/`none` 三种任务接口。

### F. auto 的硬红线

推荐在 policy 中写死，auto 也不能越过：

- 不修改 target 列的语义；
- 不删除或替换 test 行；
- 单次 run 删除行比例不超过阈值；
- 单次 run 删除列数不超过阈值；
- 超过预算（步数、token、墙钟）立即停止并记失败。

## 建议的 benchmark bundle

```text
dataset/<name>/
  public/
    data.<csv|parquet|xlsx>   # 含随机 row_key；不含噪声标签
    task.json                 # 任务、target、排除列、主指标
    user_hints.json           # 可选，模拟用户知识，不是 oracle
  oracle/                     # 仅 eval 可读
    clean.parquet
    row_map.csv               # row_key, oracle_row_id, kind, dup_group
    issues.jsonl              # issue_id, row_key, column, issue_type, dirty, clean
    schema.json               # 类型、合法类别、comparator
  MANIFEST.json               # 文件 hash、生成器版本、seed、读取器配置
```

`row_map.kind` 至少包含 `original`、`injected_duplicate`、`injected_spurious`。同一 `dup_group` 必须在同一 split；分类任务按 oracle target 分层。

## 下一步

1. 你确认 A–F 后，更新架构文档中的 test、split、审批和评测部分。
2. 与数据组锁 `row_key`、split、重复组、噪声清单和 comparator。
3. 写 `docs/data-contract/01-dataset-interface.md`。
4. 先做独立 eval 和 B0/B1/B2，再写 Agent 桥接。
