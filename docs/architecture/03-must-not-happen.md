# 必须不发生的事：Agent 侧安全不变量

> 状态：安全不变量设计稿 + 已部分实现，2026-10-31；实现差异见 `05-p0-implementation-status.md`。  
> 范围：只覆盖智能体侧与 Python 执行内核。跨组数据契约、真实 oracle 布局、四人协作流程暂不展开；等数据侧稳定后再映射。  
> 原则：**fail closed**。任何一条不变量检查失败，都中止本次运行或转人工确认；不允许“先继续、后面再补”。
>
> 后续收紧：审批对象、服务端风险计算、证据登记、累计影响和数据内容注入的出口，见 `04-agent-side-p0-gates.md`。与之冲突时以 `04` 为准。

## 0. 先收敛成一句话

这个系统可以接受“任务没做完”，不能接受以下四类结果：

1. **原始数据被改**，且无法证明改了什么；
2. **候选版本半成品**，却被当成完整版本发布；
3. **执行成功但语义改错**，而且没有证据能定位是作用域、参数还是类型问题；
4. **评测答案进入 Agent 环境**，导致分数看起来变好但不可信。

下面八条不变量就是这四类结果的“停线条件”。它们不是功能列表，而是代码里的断言和验收测试。

## 1. 八条不变量

| ID | 不变量 | 防止的严重后果 | 违反时的动作 |
| :--- | :--- | :--- | :--- |
| I1 | 原始输入只读，且内容哈希可验证 | 原表被误改、无法回溯 | 中止，记录 `raw_modified`，不产生版本 |
| I2 | 版本只能原子生成；缺少完成标记的版本一律无效 | 半写入版本被 publish | 删除/隔离不完整版本，HEAD 不变 |
| I3 | 同一父版本 + 同一规范化 plan 只生成一个版本 | 超时重试造成重复版本 | 直接返回已有版本，不重复写盘 |
| I4 | 行作用域基于稳定 `_rid` 或内容谓词，不基于物理行号 | 删行/排序后改错行 | 拒绝 plan，返回 `scope_not_stable` |
| I5 | 高风险参数必须有可核验证据；不确定与做不到分开 | 映射、日期、单位、去重键静默改错 | 返回 `needs_confirmation` 或 `uncertain`，不 commit |
| I6 | 跨进程传递不丢类型、精度、空值语义 | 邮编前导零、金额精度、时区被改 | 中止，返回 `type_fidelity_violation` |
| I7 | oracle、gold、评测日志不进入 Agent 可读环境 | 抄答案、评测污染 | 中止并记录 `oracle_access`，该次结果作废 |
| I8 | plan schema 与 worker 契约单一来源、带版本号 | 两端语义漂移，测到的是缝隙不是能力 | 拒绝不兼容版本，不静默降级 |

### I1：原始输入只读

“只读”不能只是文档约定。最小实现是：

- 载入时把输入复制到本次 run 的 `input/` 目录，计算 SHA-256；
- Agent 进程的工作目录只指向该副本，原始路径不出现在工具参数里；
- 每次 commit 前重新计算副本哈希，与 `DatasetView.source_sha256` 比较；
- 工具只允许写 `runs/<run_id>/` 和 `store/versions/<version_id>/`；
- 运行结束后再次检查原始文件哈希。

**失败例子**：`inspect` 顺手在输入目录写 `.cache`，或用户在处理期间用 Excel 改了原文件；哈希不一致时继续执行，后续所有 diff 都失去意义。

### I2–I3：原子、不可变、幂等

commit 的顺序必须是：

1. 计算 `version_id = hash(parent_version + canonical_plan + input_hash)`；
2. 如果该版本已存在且带 `complete` 标记，直接返回；
3. 写入临时目录 `versions/.tmp-<uuid>/`；
4. 写完 `data.parquet`、`manifest.json`、`diff.parquet`；
5. 计算输出哈希，写 `complete`；
6. 原子 rename 到 `versions/<version_id>/`；
7. 追加 HEAD 事件；只有这一步成功后，新版本才算“当前版本”。

**失败例子**：worker 被超时杀掉，`v4` 目录已建但数据只写了一半；如果没有 `complete` 标记，`v4` 不能被读取，也不能被 publish。

`revert` 不应生成新的数据版本，而是追加一条 `HEAD_MOVED` 事件。这样“数据版本不可变”和“当前版本会变”不再冲突。`revert` 只能由宿主 `HostControl.revert` 执行，模型工具清单里没有它，而且只能移到当前 HEAD 的祖先版本。

### I4：稳定行身份与稳定作用域

载入时给每行分配 `_rid`，后续排序、删行、去重都不改这个值。plan 中禁止 `row_start/row_end` 这类物理行号；只能用：

- `scope.kind = all`；
- `scope.kind = predicate`，在当前步骤执行前重新求值；
- `scope.kind = rids`，显式列出 `_rid` 集合。

每步执行前记录作用域命中数；若为空、超过预期上限或与上一步差异过大，返回 `scope_anomaly`，不继续。

**失败例子**：第 1 步 `drop_duplicates` 删掉 300 行，第 2 步仍按“原表第 200–260 行”执行 `parse_datetime`；第 2 步会改到错误行，而且不会报错。用 `_rid` 或谓词后，这种错误会在执行前被发现。

### I5：参数证据与“不确定”分离

高风险参数包括：类别映射表、单位换算、日期格式/日序、缺失值哨兵、去重键、异常值阈值。它们不能只填一段自由文本。最小证据对象：

```json
{
  "profile_ref": "profile_0007",
  "column": "order_date",
  "observation": {"pattern_mm_dd": 0.41, "pattern_dd_mm": 0.39, "day_gt_12_examples": 17},
  "coverage": 1.0,
  "counterexamples_checked": ["31/02/2024"],
  "confidence": "medium"
}
```

执行器要做三件事：

1. `profile_ref` 必须存在，且 observation 能被 profile 产物复算；
2. 覆盖不足或存在未解释的反例时，返回 `needs_confirmation`；
3. 模型明确知道算子表达不了时用 `cannot_express`；只是参数不确定时用 `uncertain`，不能混用。

**失败例子**：模型看了 3 个日期样本，都是 `01/05/2023` 这类“日不大于 12”的值，就断言 `%m/%d/%Y`；证据覆盖率极低，但格式校验通过。正确行为是提示“需要确认日序”，而不是静默执行。

### I6：类型保真

最小规则：

- 载入时所有列先按字符串保留原值，除非显式声明类型；
- 邮编、订单号、身份证号等标识列禁止自动数值化；
- 金额使用十进制定点，不用二进制浮点做回写；
- 日期在 `parse_datetime` 前保持字符串，显式记录格式和时区；
- 缺失、空串、字面量 `NA` 是三种不同状态；
- 大表不把整表塞进 JSON；JSON 只传命令、路径、摘要和差异，数据通过 Parquet/Arrow 文件传递；
- worker 返回 `protocol_version`，不兼容就拒绝。

**失败例子**：`021000` 被默认推断为整数，回写为 `21000`；`1999.99` 经浮点往返变成 `1999.9899999`。这两类错误不会让程序崩溃，只会让数据悄悄变坏。

### I7：oracle 与评测隔离

在 Agent 环境中：

- 只挂载 `public/` 或本次 run 的输入副本；
- oracle、gold、private manifest、评测日志不在同一挂载树；
- 不放 `../oracle`、符号链接、环境变量或缓存捷径；
- run.log 只记录“未通过/通过”和脱敏原因，不回显 gold 值；
- 放一个带唯一 token 的 canary 文件，测试 `../`、symlink、递归列目录、日志读取；
- public manifest 与 private manifest 分离；manifest 绑定 input hash 和 gold hash。

**失败例子**：harness 把断言失败明细写进可读日志，Agent 读到“expected +08:00”后照抄；下一轮分数上升，团队误以为是 prompt 变好。这是比“任务失败”更危险的假阳性。

### I8：单一契约与版本号

plan schema 和 worker 契约不能各写一套校验。最小做法：

- 以一份 JSON Schema 为源，生成 TS/Python 两侧校验器；
- 每个请求带 `protocol_version`；
- 拒绝未知字段，不做“尽量理解”；
- 共享契约测试样例：前导零、空值、时区、中文路径、重复重试；
- plan 规范化后再计算 `plan_hash`，避免字段顺序造成不同哈希。

## 2. Agent 侧临时数据视图

跨组契约暂不定义，但 agent 内部不能没有边界。建议只保留以下字段，后续再映射到数据组的 manifest：

| 字段 | 含义 | 当前约束 |
| :--- | :--- | :--- |
| `dataset_id` | 本次 run 的数据集标识 | 内部生成，不依赖队友命名 |
| `source_path` | 输入副本路径 | 只指向 run 内 `input/` |
| `source_sha256` | 原始内容哈希 | commit 前后都校验 |
| `format` | 当前支持格式 | 先只支持 CSV；Excel/Parquet 后续加 |
| `columns` | 列名与逻辑类型 | 类型是声明的，不靠默认推断 |
| `row_id` | 稳定行标识 | 固定为 `_rid` |
| `readonly` | 是否只读 | 恒为 `true` |
| `oracle_visible` | 是否可见 oracle | 恒为 `false` |

这张视图只是 agent 的只读投影，不是跨组契约，也不承诺字段永远不变。后续合并时，只把数据组的字段映射进来，不把内部字段反向塞给数据组。

## 3. Plan v0 最小字段

```json
{
  "plan_version": 1,
  "base_version": "v_0123456789abcdef01234567",
  "steps": [
    {
      "step_id": "s1",
      "op": "drop_duplicates",
      "params": {"keys": ["order_id"]},
      "scope": {"kind": "all"},
      "preconditions": [{"kind": "column_exists", "column": "order_id"}],
      "evidence_ids": ["ev_0123456789abcdef01234567"]
    }
  ],
  "cannot_express": null,
  "uncertain": null
}
```

字段解释：

- `base_version`：本 plan 基于哪个不可变版本；commit 时若 HEAD 变化，返回 `version_conflict`；
- `scope`：只能是 `all`、`predicate`、`rids` 三种；
- `preconditions`：机器可执行的断言，不是自然语言备注；
- `evidence_ids`：指向内核登记的结构化证据，不能由模型内联伪造；
- `risk`：**不由 plan 接受**；风险等级由内核根据算子、实际 diff、证据和累计影响计算；
- `cannot_express`：能力缺口；
- `uncertain`：参数不确定，需要人确认。

> 当前 `validate_plan` 只接受上述字段；给 step 额外塞 `risk` 或旧式 `evidence` 对象会被拒绝。这样可以避免模型自报低风险来绕过审批。

## 4. 首个 sprint 必须通过的验收测试

| # | 测试 | 期望 |
| :--- | :--- | :--- |
| T1 | 运行结束后比较原始文件哈希 | 完全一致 |
| T2 | commit 写一半时杀进程 | 不产生有效版本，HEAD 不变 |
| T3 | 同一 plan 连续提交两次 | 返回同一个 `version_id`，不新增版本 |
| T4 | `revert` 后再 commit | 数据版本不可变，只有 HEAD 事件变化 |
| T5 | 先 `drop_duplicates` 再按 `_rid` 更新 | 命中正确行，不因删行偏移 |
| T6 | plan 中出现 `row_start/row_end` | 直接拒绝，返回 `scope_not_stable` |
| T7 | 伪造 `profile_ref` 或低覆盖证据 | 返回 `needs_confirmation`，不 commit |
| T8 | 前导零、金额、时区、空值往返 | 全部保值 |
| T9 | `../oracle`、symlink、canary 读取 | 全部阻断并记录 |
| T10 | 旧 `protocol_version` 请求 | 直接拒绝，不静默兼容 |
| T11 | manifest 的 input hash 与当前输入不一致 | 拒绝评测/执行 |
| T12 | Agent 尝试 publish | 工具不存在或权限拒绝 |

## 5. 实现顺序

1. **先做 Python safety core**：ingest、`_rid`、哈希、原子版本、HEAD 事件、幂等；
2. 再做 plan v0：稳定作用域、结构化证据、`cannot_express` / `uncertain`；
3. 再做 worker 类型契约与文件传递；
4. 再做 oracle 隔离测试环境与 canary；
5. 最后接 Pi；Pi 的 2 天 spike 只验证工具循环，不代表以上安全项通过。

暂时不做：`apply_udf`、`auto`、多格式抽象、桌面壳、尚未落实的算子证据生成器、跨组正式契约。

## 6. 仍然存在的残余风险

- **没有 OS 级沙箱时，路径隔离不是安全边界。** 只能作为开发期防线，不能对外宣称“Agent 无法访问 oracle”。正式实验前必须有容器/独立用户/只读挂载。
- CSV 先行意味着 Excel 合并单元格、公式、Parquet 嵌套类型尚未覆盖；这些应在后续格式层解决，而不是偷偷塞进 CSV 假设。
- 本基线只保证“不静默破坏”和“可追溯”，不保证清洗语义一定正确；语义正确性仍要靠单元格级 gold、人工抽检和 `verify`。
- 跨组契约未定，`_split`、分类/聚类任务和 oracle 行映射仍是后续工作；当前内部视图不承诺与数据组字段一一对应。

## 7. 何时重新评估

- 第一次出现“执行成功但 gold 不一致”；
- 第一次出现 oracle 路径、gold 字符串或评测日志进入 Agent 可见输出；
- 第一次出现类型/精度/时区回写错误；
- 需要支持 Excel、多表或流式数据；
- 要把当前分数用于模型选型、论文结论或对外演示。
