# 数据集 bundle 最小契约

> 状态：与数据组的前瞻接口草案，2026-10-31。**尚未与数据组拍板，也不是四人协作的完整契约。**  
> 目的：让数据组产出的 public/private 包能被 Agent 侧稳定消费，同时保证 oracle 不进入 Agent 的可见范围。

> 给数据组直接执行时，使用 `data-team-kit/README.md`；它包含可复制给 Agent 的提示词、模板和 `check_bundle.py`。

## 1. 边界

本文只定义“数据怎么打包、字段怎么对齐、哪些东西不能给 Agent”。不定义：

- 四人分工和代码合并流程；
- 具体清洗指标和论文实验设计；
- 分类/聚类任务的模型选择；
- 数据组内部用什么脚本注入噪声。

## 2. 目录布局

建议每个数据集版本一个独立目录，public 和 private 物理分开：

```text
dataset_v001/
├─ public/
│  ├─ data.csv
│  └─ manifest.public.yaml
└─ private/
   ├─ oracle.csv
   ├─ noise_log.csv
   ├─ manifest.private.yaml
   ├─ canary.txt
   └─ eval.py
```

- `public/` 整个目录可以给 Agent 读；Agent 只能读，不能写。
- `private/` 永远不进入 Agent 的工作区、日志、git 历史或安装包。
- 如果数据组要用 Parquet，public 和 private 都保持同一种格式；不要一边 CSV 一边 Parquet。
- `manifest.public.yaml` 和 `manifest.private.yaml` 必须来自同一个 `dataset_id` + `version`。

## 3. public bundle

`public/manifest.public.yaml` 建议包含：

| 字段 | 含义 | 约束 |
| :--- | :--- | :--- |
| `dataset_id` | 数据集标识 | 稳定，不含个人信息 |
| `version` | 数据版本 | 例如 `v001`；public 和 oracle 必须相同 |
| `task` | 任务定义 | `whole_table_cleaning` 或 `rule_generalization`，见第 6 节 |
| `row_count` | 行数 | 与 `data.csv` 一致 |
| `columns` | 列名、声明类型、是否可空 | 类型是声明的，不靠自动推断 |
| `rid_spec` | `_rid` 的生成规则 | 见第 5 节 |
| `split_spec` | `_split` 的生成规则 | 见第 6 节；如果没有 split，写 `none` |
| `public_files` | public 目录内的文件清单 | 白名单，不含 private 路径 |
| `created_at` | 生成时间 | ISO 8601 |

**public 不能包含**：

- 干净数据、`clean` / `oracle` / `gold` 列；
- 噪声注入日志、原始值、噪声类型、注入位置；
- oracle 路径、评测脚本、canary 位置；
- 任何 `_original_*`、`_clean_*`、`_noise_*` 字段。

## 4. private bundle

`private/manifest.private.yaml` 建议包含：

| 字段 | 含义 | 约束 |
| :--- | :--- | :--- |
| `dataset_id` / `version` | 与 public 相同 | 不匹配就拒绝评测 |
| `oracle_file` | oracle 文件 | 相对 private 目录 |
| `oracle_sha256` | oracle 内容哈希 | 评测前校验 |
| `noise_log` | 噪声注入日志 | 见第 7 节 |
| `canary` | canary 文件和放置说明 | 不进 public |
| `eval_command` | 评测命令 | 由数据组执行，不交给 Agent |
| `row_mapping` | 如果行集合发生变化，给出映射 | 没有变化写 `identity` |
| `expected_metrics` | 允许返回的指标名和粒度 | 不返回逐行答案 |

private 目录的读取权限应只给评测方。当前推荐它根本不在 Agent 所在的机器上。

## 5. `_rid` 规则

> **实现提醒（2026-11-01）**：Agent 侧内核当前在导入 CSV 时自行生成 int64 `_rid`（1..N），并拒绝输入里已有的 `_rid`。本节的字符串 `_rid` 是**数据侧契约草案**；合并前必须先按 [`../development/00-project-handbook.md`](../development/00-project-handbook.md) 第 11.5 节选定导入方案，不要假设当前 `dq init` 能直接吃带外部 `_rid` 的 public CSV。

`_rid` 是行身份，不是物理行号。建议：

1. 在注入噪声**之前**给每一行分配 `_rid`；
2. `_rid` 用字符串，例如 `r000001`，不要用会随排序变化的整数下标；
3. public 和 oracle 都保留 `_rid`；评测时按 `_rid` join，不按行号；
4. 注入“新增行”时，新行分配新的 `_rid`，并在 `noise_log` 记录 `derived_from_rid`；
5. 注入“重复行”时，复制原行的 `_rid` 加后缀，例如 `r000123_dup1`，并在 `noise_log` 记录来源；
6. 删除行时，oracle 保留原行；public 没有该行；`row_mapping` 记录删除；
7. 排序、去重、合并后，`_rid` 不变。

**检查**：

- public 的 `_rid` 唯一；
- oracle 的 `_rid` 唯一；
- public 的 `_rid` 集合是 oracle 的子集，或 `row_mapping` 能解释差异；
- 重复行的 `_rid` 规则在 public 和 oracle 中都一致。

## 6. `_split` 规则与任务定义

先拍板任务，再决定 `_split`：

### 6.1 任务 A：整表清洗（`whole_table_cleaning`）

- Agent 输入带噪全表，输出清洗后的全表；
- oracle 是干净全表，按 `_rid` 对齐；
- `_split` 不参与清洗统计量的拟合；它只用于后续分类/聚类评估；
- 评测：单元格级准确率、行级准确率、约束满足率等。

### 6.2 任务 B：规则泛化（`rule_generalization`）

- Agent 在 train 上学习清洗规则，应用到 validation/test；
- `_split` 决定哪些行可以用于拟合；
- 评测：test 上的清洗效果，重点看规则是否泛化；
- validation 可以高频评测，test 只在最终评测一次。

### 6.3 `_split` 的硬约束

- 由数据组生成并冻结，Agent 不能重排；
- 按实体分组：同一个用户/订单/设备的所有行只在一个 split，避免同一实体跨 split；
- `_split` 的取值只允许 `train`、`validation`、`test`；
- 如果任务是 A 且不需要 split，写 `none`，不要为了“看起来完整”硬造一个 split；
- `_split` 是否出现在 public 中，由任务决定；如果出现在 public，Agent 可以看到标记，但不能修改。

## 7. 噪声注入日志

`noise_log.csv` 只放 private。建议字段：

| 字段 | 含义 |
| :--- | :--- |
| `rid` | 被修改的行 |
| `column` | 被修改的列 |
| `noise_type` | 缺失、异常、格式、重复、单位、日期等 |
| `original_value` | 原始值 |
| `noisy_value` | 注入后的值 |
| `derived_from_rid` | 新增/重复行的来源 |
| `injected_at` | 注入时间或批次 |

**这份日志等于答案。** 不要让 Agent 通过工具、日志、错误信息、`ask_user` 或评测分数间接看到它。

## 8. oracle 格式和对齐

- 与 public 同列、同声明类型、同 `_rid`；
- 缺失值语义统一：空字符串、`NA` 或 null 只能选一种，并在 manifest 说明；
- 日期用 ISO 8601；金额用字符串保留精度；时区明确；
- 不要求行顺序一致，但必须能按 `_rid` join；
- oracle 不包含 `_split` 以外的评测标签；如果任务是分类/聚类，标签列单独说明；
- 评测脚本先校验 `version` 和 `oracle_sha256`，再比较。

## 9. 版本绑定和评测接口

- `dataset_id` + `version` 是唯一键；public 和 oracle 必须同版本；
- 评测脚本拒绝版本不匹配、hash 不匹配、行对齐失败的输入；
- Agent 提交的是 `published/<version>/` 的候选数据 + manifest；
- 评测返回聚合指标，不返回逐行 oracle 内容；
- 如果 Agent 能看到分数，优先只给 validation；test 只评一次；
- 记录评测请求的时间、版本、次数，异常频繁转人工。

## 10. 打包检查清单

合并前至少跑一遍：

- [ ] public 里没有 `clean`、`oracle`、`gold`、`original`、`noise` 列；
- [ ] public 里没有 `noise_log`、`canary`、`eval.py`；
- [ ] `_rid` 在 public 和 oracle 中都唯一；
- [ ] public 和 oracle 的 `_rid` 集合能对齐，或 `row_mapping` 能解释；
- [ ] `_split` 已冻结，且按实体分组；
- [ ] oracle 的 hash 和 manifest 一致；
- [ ] public 和 oracle 的 `version` 一致；
- [ ] `private/` 不在 git 历史、IDE 工作区、安装包和 Agent 可见目录中；
- [ ] 评测只返回允许的指标，不返回逐行答案；
- [ ] canary 已放置，访问日志可查。

## 11. 给数据组的八个问题

1. 任务是整表清洗，还是学习清洗规则并泛化？
2. `_rid` 在注入前分配吗？重复行和新增行怎么编号？
3. `_split` 谁生成、何时冻结、是否按实体分组？
4. public 里是否暴露 `_split`？如果不暴露，Agent 怎么知道哪些行可以用于拟合？
5. 噪声注入日志包含哪些字段？能否保证完全不进 public？
6. oracle 和 public 的缺失值、日期、金额、时区约定是否一致？
7. 评测由谁触发、返回哪些指标、Agent 能看哪一部分、每个 run 几次？
8. 数据版本更新时，旧 oracle 是否保留？旧结果如何复现？

## 12. 现在不要做

- 不要为了让 Agent “看到更多”而把 oracle 或噪声日志放进 public；
- 不要用物理行号做 `_rid`；
- 不要在没有拍板任务定义前强行加 train/test split；
- 不要把评测脚本和 oracle 放在同一个 Agent 可读目录；
- 不要依赖 `.gitignore` 作为唯一防线；提交前要实际扫描。
