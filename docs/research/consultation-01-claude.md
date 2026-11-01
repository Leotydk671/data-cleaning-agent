# 架构审阅意见

## 1. 三个最可能致命的问题（按严重程度排序）

### 致命 1：行身份和切分的归属错误，eval 可能根本算不出来

- **`_rid` 由 ingest 分配，但数据组的行映射需要先存在。** 数据组做行映射时，ingest 还没运行，所以映射只能引用 public 文件里的物理位置。如果 ingest 的行序号规则与数据组的理解有任何偏差，就会错位，而且错位是静默的，算出来的所有 cell 级指标都是噪声。常见偏差来源：
  - CSV 跳过空行；
  - 引号内含换行；
  - Excel 多出表头行；
  - JSON 数组顺序。
- **`_split` 由 ingest 分配（8:2）会造成泄漏。** ingest 看不到"哪些行是注入的重复"。原行进 test、注入副本进 train，就是经典泄漏。只有数据组知道重复组，所以 split 必须由数据组按 oracle 实体分配，并传播到所有副本。
- **允许 drop_rows/drop_duplicates 作用于 test 行，会让下游指标不可比。** Agent 删掉难样本，test 准确率就会上升。现有设计只禁止"使用测试集统计量"，没禁止"改变测试集成员"。这是最隐蔽的作弊通道，而且不需要任何恶意，LLM 自然就会这么做。

### 致命 2：工程面过宽，Agent 线单人做不完，实验结果拿不到

需要同时完成的东西包括：
- 双语言、Pydantic→TypeBox 构建期代码生成；
- Pi TUI、三档审批、dry-run、revert、publish；
- 文件锁、乐观锁；
- 桌面端接口预留；
- 13 个算子。

这些里真正产出实验数据的只有 `dq run` 无头路径加 eval。按现在的顺序，很可能做到期末只有一个能聊天的 TUI，却没有一张多数据集、多次运行的结果表。

### 致命 3：评测口径会让结论不可信（不致"做不出"，但会被评审否掉）

- **"算子级准确率"依赖 Agent 用的算子与 oracle 问题类型一一对应。** 实际上同一问题可以用 cast_type、parse_datetime 或 set_cell 修，按算子匹配会系统性误判。应改为按 cell 终值比对。
- **LLM 通过 profile/inspect 能看到 test 行的值分布和标签。** map_categories、阈值这类决策都会受 test 影响，属于 transductive 泄漏。仅靠"统计型算子 split-aware"挡不住，因为决策者是 LLM 本身。
- **开发者知道噪声类型。** 算子表几乎就是注入噪声类型的镜像，"数据集无关"的主张会被直接质疑（详见第 8 节）。
- **R 级风险和"证据模糊"由谁判定没有定义。** 如果由 LLM 判定，三档自主性就不是确定性策略。

（以下属于"不优雅"级别：Pydantic→TypeBox 代码生成、文件锁加乐观锁双保险，对单用户 CLI 都是过度设计。）

---

## 2. 逐项决策评价

| 决策 | 建议 | 理由与修改点 |
|---|---|---|
| 短命 Python 子进程 | **保留** | 隔离好、无状态 bug、取消简单。代价是 pandas/pyarrow 冷启动约 0.5–1s，外加每次重读 Parquet，课程规模可接受。修改两点：① commit_plan 在单进程内执行整个 plan，不要每个算子一个进程；② 先测宽表（200 列以上）下的 profile 耗时，超过 5s 再考虑缓存，不要预先做常驻进程。 |
| 磁盘唯一事实源 | **保留，补 lineage** | 每次提交除了新版本 Parquet，还必须写 cell 级 diff 日志 `(rid, col, old, new, op_id)` 和行级日志 `(rid, dropped_by)`。这是 eval、报告和 revert 的共同基础，比每版全量快照更有用。可以只保留文件锁，删掉乐观锁或文件锁其中之一。单写者场景下 expected_version 保留即可，它还兼作审批绑定。 |
| 三个自主性档位 | **保留，但必须由确定性 policy 驱动** | ① R 级必须由 `policy` 根据算子类型和影响面计算，例如影响行比例、是否触及 target、是否不可逆，不能由 LLM 自报；② "证据模糊"必须量化，例如 detect 置信度低于 τ，或多个候选修复值并存；③ 三档的区别应该只是 `ask(risk, evidence) -> bool` 的阈值表，可单测。否则这三档只是三段 prompt。 |
| review 在 propose_plan 后确认 | **保留，补预览** | 用户批准的应该是"效果"而不只是"算子列表"。审批包里必须附 dry-run 摘要：每个算子影响的行数和 cell 数、前后样例、train/test 各自的影响。另外要加重提案上限（例如同一会话 3 次），防止 LLM 改一个参数就要求重审，造成审批疲劳。 |
| auto 可提交 R4/R5 但永不 publish | **修改** | 第一，"永不 publish"与"端到端自主"冲突。eval 应读取 run 的 HEAD 产物，而不是 published 产物，publish 只作为面向人的导出。要写明这一点，否则评审会问"auto 的端到端产物在哪"。第二，R5 必须有硬红线，auto 也不能越过：<br>- 不删、不改 target 列的语义（合并类别、删类）；<br>- 不删、不改 test 行成员；<br>- 单次 drop 不超过 X% 行；<br>- 不 drop 超过 Y 列。<br>红线之下的 R4/R5 可以自动提交，因为有 revert。 |
| 基础版不做 approve/resume | **同意不做 resume，但必须做可编程审批提供者** | 没有 TTY 就 fail-closed，意味着 guarded/review 无法批量跑，多级自主性也就没有任何实验数据。实验必需的是 `ApprovalProvider` 接口，并提供至少三种实现：`tty`、`scripted:approve_all`、`scripted:deny_ge_R4`，可选一个"模拟专家"（见第 8 节）。工程量远小于 approve/resume。 |

额外两条：
- **Pydantic→TypeBox 构建期代码生成：删除。** 改为 `dq schema` 输出 JSON Schema，TS 端在运行时用 `Type.Unsafe(schema)` 包装注册。这样少一条构建链路。
- **Pi 版本：锁定到具体 commit。** harness 升级不能出现在实验期间。

---

## 3. 无 oracle 条件下的公平、可复现评测

### 防泄漏的结构性措施（比指标本身更重要）

1. **test 标签不进 public。** public 中 test 行的 target 置空或删除，eval 从 oracle 取 test 标签。这样标签泄漏在物理上不可能发生。
2. **Agent 工具默认只看 train。** inspect/profile/detect 只在 `_split=train` 上计算和返回值。plan 编译为"在 train 上 fit、对全表 transform"的函数；对 test 只允许逐行确定性变换。
3. **test 行成员冻结。** 任何算子作用于 test 行时，drop 一律拒绝，只允许 add_flag。eval 也要断言 test 的 `_rid` 集合与输入完全一致。
4. **model_ready 对所有条件统一。** 编码、插补、缩放、模型和超参由 eval 固定，不由 Agent 决定。否则下游差异来自预处理，而不是来自清洗。

### 最小指标集

对每个 cell `(rid, col)`，设脏值为 d、oracle 值为 o、Agent 终值为 a。比较使用 oracle schema 中按列定义的 comparator，例如浮点容差、日期规范化、字符串是否大小写敏感。

| 指标 | 定义 |
|---|---|
| Error 集 E | d ≠ o |
| 检出召回 | \|{a ≠ d} ∩ E\| / \|E\| |
| 修复精确率 | \|{a = o} ∩ {a ≠ d}\| / \|{a ≠ d}\| |
| 修复召回 | \|{a = o} ∩ E\| / \|E\| |
| 损伤率 | \|{a ≠ o} ∩ ¬E\| / \|¬E\|（把原本正确的改错，必须单列） |
| 行级 | 注入重复组"恰好保留一条"的比例；误删原始行数 |
| 下游（分类） | 固定 LR + 固定 HistGBDT，在 Agent 的 train 上训练，在 oracle 干净 test 上报告 macro-F1 / balanced acc |
| 行为 | 工具调用数、token、成本、墙钟时间、ask 次数、审批次数、revert 次数、失败或中止 |

所有指标按 issue_type 分组报告，不只报告总数。每个条件至少跑 5 次，固定 temperature 和模型版本，报告均值和 95% CI。

### Baseline

- **B0 不清洗**：脏数据直接进入统一的 model_ready，作为下界。
- **B1 规则基线（必需）**：使用同一套 dq_core，运行 detect，按固定阈值执行全部默认建议，不使用 LLM，并且与 Agent 共用算子。只有 Agent 胜过 B1，才能证明 LLM 有价值。缺少 B1，整个实验只能说明"清洗有用"，说明不了"Agent 有用"。
- **B2 上界**：用 oracle 干净 train 训练。
- 报告归一化增益：(Agent − B0) / (B2 − B0)。

### 防"按 oracle 调参"

- 数据集分为 dev（可看 eval 细节）和 held-out（至少 1 个）。held-out 的噪声清单只给 eval，Agent 开发者在冻结前不看分项结果。
- 冻结时打 git tag，manifest 记录 prompt hash、代码 hash、模型 ID 和阈值。在 held-out 上只跑冻结版本，并记录 eval 调用次数。
- prompt 和代码中禁止出现任何数据集列名或领域词，可以用 grep 写进 CI 检查。

---

## 4. 最小数据交接契约

```
dataset/<name>/
  public/
    data.<csv|parquet|xlsx>     # 行已随机打乱，注入行位置不可推断
    split.csv                   # src_ordinal, split   (train|test)
    task.json                   # 公开任务定义
  oracle/
    clean.parquet               # oracle_row_id, <列...>, split
    row_map.csv                 # src_ordinal, oracle_row_id|null, kind, dup_group|null
    issues.jsonl                # 噪声清单
    schema.json                 # 每列 dtype、单位、合法类别、comparator
  MANIFEST.json                 # 全部文件 sha256、生成器版本、seed、src_ordinal 规则版本
```

**src_ordinal 定义（双方签字）**：表头之后数据记录的 0-based 序号，以参考读取器的解析结果为准，例如 `pyarrow.csv.read_csv` 加指定参数，Excel 指定 sheet 和 header 行。数据组用 `dq ingest --check` 验证行数和 row_map 完全一致，验证通过才算交付。

- **row_map.kind** ∈ {`original`, `injected_duplicate`, `injected_spurious`}
  - 重复：多个 src_ordinal 指向同一个 oracle_row_id，dup_group 相同。
  - 伪造行：oracle_row_id 为 null，期望动作是 drop。
- **issues.jsonl**：`issue_id, src_ordinal, column, issue_type(封闭枚举), dirty_value, clean_value, generator, seed`
- **task.json**：
  - 分类：`{type: classification|clustering|none, target: "<col>", exclude_features: [...], positive_class?}`
  - 聚类：额外包含 `k` 和 `reference: oracle_labels|oracle_recluster`
- **split 约束**：同一 dup_group 必须在同一 split；分层按 oracle target。

| 由数据组分配 | 由 ingest 分配 |
|---|---|
| src_ordinal 语义（隐含于文件）、oracle_row_id、split、dup_group、kind、issues、target、task、comparator、行打乱 | `_src_ordinal`（按契约解析）、`_rid = hash(file_sha, src_ordinal)`、`_split`（只从 split.csv 复制，不自行生成）、推断类型（仅供参考，不作为权威）、源文件 hash |

关键原则：ingest 只做确定性复制，不做任何随机决策。public 中不放任何可以反推注入的 ID 列。

---

## 5. 三种任务的典型失败

| 任务 | 失败 1 | 失败 2 | 是否污染结论 |
|---|---|---|---|
| 分类 | target 被"清洗"：map_categories 合并类别，或把少数类当异常删除，类分布改变导致指标变化 | ID 或泄漏列被当成特征，或删行改变类平衡，指标变化与质量修复无关 | 都会污染。需要硬红线、固定的 exclude_features 和统一的 model_ready |
| 聚类 | 内部指标可刷：删离群点、删列都能提升 silhouette | 结果主要由缩放、特征选择和 k 决定，清洗效应被淹没；另外 train/test 对聚类语义很弱，DBSCAN 一类算法无法 predict | 会污染。只用外部指标（对 oracle 标签或 oracle 重聚类的 ARI/NMI），k 和算法固定 |
| none | 过度清洗（normalize_text 改了合法值）。若 comparator 宽松就测不出来 | 缺少任务信号，Agent 行为与有任务时不同，不能和其他任务横向比较 | 前者污染 cell 指标，需要单列损伤率 |

跨任务的风险：**"任务选择作为实验变量"必须由实验配置给定，不能由 Agent 选择**。否则不同运行的任务不同，指标完全不可比。

---

## 6. 砍什么、补什么

**砍掉（或推迟）**
- 桌面端接口预留、stdio JSONL 协议设计：只保留"事件写 JSONL 文件"即可。
- Pydantic→TypeBox 代码生成。
- dry-run 作为独立的正交模式：并入 propose_plan 的预览。
- 文件锁和乐观锁二选一。
- `convert_unit`：需要领域知识，与"数据集无关"矛盾，留到后续。
- `set_cell`：要么删除，要么限制每次 run 的使用次数并单独报告。否则 LLM 可以凭世界知识逐格改值，既不可扩展，又会混淆"数据集无关"的结论。
- 格式先限定为 CSV + Parquet + XLSX 三种。

**补上：实验必需**
1. ApprovalProvider 加脚本化策略。
2. B1 规则基线（`dq run --planner rule`）。
3. 独立 eval，包含 cell 级 comparator、统一 model_ready 和 test 冻结断言。
4. train-only 视图和 test 标签不进 public。
5. cell 级 diff 日志。
6. run manifest：模型 ID、prompt hash、代码 hash、seed、完整工具 trace。
7. 预算上限：最大步数、最大 token，超出视为失败。
8. 至少一个 held-out 数据集。

**补上：工程加分**
TUI 打磨、approve/resume、桌面端、动态风险阈值调优、更多格式。

---

## 7. 按风险排序的四步实现

1. **数据契约和 eval 先行（不写 Agent）**
   - 退出条件：
     - 在 D1 上，`ingest --check` 与 row_map 100% 对齐；
     - 把 oracle clean 作为"Agent 输出"喂给 eval，修复召回为 1、损伤率为 0；
     - 把 public 原样喂入，修复召回为 0；
     - 同一输入跑两次，产物 hash 一致；
     - B0 和 B2 下游指标可算。
2. **dq_core 加 B1 规则基线，无头、无 LLM**
   - 退出条件：
     - `dq run --planner rule` 在两个数据集上端到端出结果；
     - test 的 `_rid` 集合不变的断言通过；
     - 泄漏性质测试通过：随机扰动 test 行特征后，所有 fit 参数和 B1 的 plan 完全不变；
     - revert 后 hash 回到原版本。
3. **Pi 无头 Agent，auto 模式加脚本审批**
   - 退出条件：
     - 2 个数据集各跑 5 次，无人值守完成率至少 80%（失败按类型归档）；
     - 每次都有完整 trace 和 manifest；
     - 报告与 B1 的对比及 CI。
4. **三档自主性、TUI 和 held-out**
   - 退出条件：
     - policy 单测证明"同一 plan 在三档下的 ask 决策确定"；
     - 在 held-out 数据集上用冻结 tag 跑三档乘以至少两种脚本用户策略，产出完整结果表；
     - ask 次数满足 review ≥ guarded ≥ auto；
     - TUI 能手动走通一次 guarded 流程（演示用）。

---

## 8. 未意识到的混淆变量和评审风险

**混淆变量**
- **开发者先验**：同组数据组知道噪声，你很可能间接知道。detector 和算子是照着生成器写的，合成噪声又天然和规则匹配。缓解方式：
  - held-out 数据集的噪声由组内另一人用不同的生成器参数或新类型生成；
  - 最好再加一个真实脏数据集（无 oracle），人工标注 200 个 cell 抽样评估。
- **LLM 记忆**：Titanic、Adult 这类公开数据集，LLM 可能记得干净值，"零训练"的效果实际上部分来自预训练记忆。必须做列名匿名化消融（列名换成 c1..cn、类别值重编码），报告性能下降幅度。
- **prompt 迭代本身就是在 dev 集上训练**。"零训练"要表述为"无参数更新"，并披露 prompt 迭代所用的数据集。
- **comparator 设计决定结果**：字符串是否大小写敏感、日期格式是否规范化，会让修复率差出几十个点。comparator 必须由数据组在 Agent 结果出来之前定稿并 hash 锁定。
- **模型和 API 漂移**：锁定模型快照 ID，所有条件在同一时间窗内跑完。
- **审批疲劳和真人 n 太小**：真人参与的结论无统计意义。主结果用脚本用户，真人只做定性演示。如果设计"模拟专家"（用 oracle 判断是否批准），要明确标注它是能力上界，不是真实用户。

**三个主张需要的证据**

| 主张 | 是否成立 | 需要的证据 |
|---|---|---|
| 数据集无关 | 目前只是"设计意图" | 至少 3 个数据集（领域、规模、列类型构成都不同），数据集之间代码和 prompt 的 git diff 为 0；含 1 个 held-out；列名匿名化消融；失败案例按 issue_type 披露 |
| 格式无关 | 只能主张"在 ingest 规范化为二维表之后无关" | 同一数据分别以 CSV、XLSX、Parquet 输入，规范表除元数据外 hash 一致，或 cell 级完全一致，且下游指标分布无显著差异。明确把嵌套 JSON、多 sheet 关联排除在范围外。另外要注意，格式特有的噪声（Excel 日期序列号、编码问题）本身就是质量问题，不要被 ingest 静默"修掉"，否则会虚增结果 |
| 多级自主性 | 现状不成立（判定依赖 LLM，且非 TTY 下无法运行） | ① policy 是确定性函数且有单测；② 档位改变可观测行为：ask 次数单调；③ 档位与质量存在权衡：例如 guarded 的损伤率低于 auto、而 ask 次数高于 auto，在脚本用户下可复现；④ 红线在 auto 下从未被越过（审计 trace 证明） |

最后一个评审风险：**"Agent 比 B1 好多少"是唯一能支撑"LLM Agent"选题的数字**。如果时间只够做一件事，优先保证 B1 加独立 eval 加 held-out，而不是 TUI 和审批 UX。
