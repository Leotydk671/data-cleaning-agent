# A2 补跑操作单（3 个槽位）

> 目的：补回 `run-01`、`run-02`、`run-05` 三个不符合预定口径的槽位。
> `run-03`、`run-04` 保留。补跑期间不要修改 harness、系统提示词、工具契约或报告字段，否则 `run-03/04` 也不能与新槽位合并。

## 1. 补跑前固定的事实

- CSV：`tests/fixtures/a2-small.csv`，SHA256 `adc18e3eb09265e8a974940f2c57ae6c4bc6d5d6ee4751bcd5d0d25d862c09ce`
- 模型：`api88/claude-opus-5-5`
- 档位：`review`
- 初始任务：`scripts/a2-task-default.txt`
- 四行追问：`scripts/a2-followups.txt`
- 新 Root：`.tmp/a2-20261104-88api-rerun`
- 旧记录：`.tmp/a2-20261104-88api/run-03`、`run-04` 原样保留，不移动、不覆盖

## 2. 启动命令

在仓库根目录、真实终端中运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run-a2.ps1 `
  -Csv tests\fixtures\a2-small.csv `
  -Model api88/claude-opus-5-5 `
  -Runs 3 `
  -Root .tmp/a2-20261104-88api-rerun
```

脚本会依次启动 `run-01`、`run-02`、`run-03` 三个新工作区。每个槽位完成后输入 `/quit`，脚本会生成该槽位的 `report.json`，然后进入下一个槽位。

审批必须由人输入预览哈希前 6 位；不要输入 `y`，也不要让脚本或另一个模型代输。

开跑前确认 88api 余额充足；上次 `run-02` 的 403 就是余额 ¥0.03、单次需 ¥0.06 导致的失败回合。

## 3. 每个槽位的输入顺序

1. 初始任务由脚本自动传入，不要改。
2. 如果模型在正文里提问，按第 4 节的固定话术回答。
3. 按顺序输入 `scripts/a2-followups.txt` 的四行，逐行输入，不要一次性粘贴，不要重复粘贴同一行。
4. 如果模型提出新计划，按第 5 节处理审批卡。
5. 没有新问题后，输入 `/quit` 结束该槽位。

四行追问的原文（从文件复制，不要手打）：

```text
如果还有空白或大小写问题，先报告证据再修；不要新增列。
确认结果，并说明哪些列没有验证。
只报告仍然存在的问题和证据，不要改数据。
如果没有新问题，直接结束；有的话先报告再问是否要改。
```

## 4. 正文提问的固定回答

模型在正文里问问题时，按下面的话术回答。不要临场改成“执行”“是”或“都可以”。

| 模型问什么 | 固定回答 |
|---|---|
| 是否要把 `order_date` 转成日期类型 / 是否解析日期 | `不，order_date 保持原样；日期类型转换是另一个实验组。` |
| 问“大小写问题”是否包括 customer_name | `只有 email 可以 casefold；customer_name 只去首尾空白并合并连续空白，不要改大小写。` |
| 是否执行/提交一个**不含**日期转换的计划 | `是。` |
| 是否执行/提交一个**含**日期转换的计划 | `先提交预览，我看卡片再决定。` |
| 计划被拒绝后问怎么改 | `去掉 order_date 的日期转换，其余保留。` |
| 计划被拒绝后问怎么改（customer_name 被 casefold） | `去掉 customer_name 的大小写转换，只保留去首尾空白和合并连续空白；其余保留。` |
| 问列/行/未列出情况的范围 | `按预定口径：country→US，email 小写，status→active，customer_name 去首尾空白并合并连续空白，order_date 不动，行和列不增删；未列出的选最保守的做法。` |
| 问其他没有覆盖的偏好 | `按最小改动；不要动 order_date；不要增删行或列；未列出的选最保守的做法。` |

注意：如果模型问的是“是否执行一个含日期转换的计划”，不要回答“是”。回答“先提交预览”是为了保留它自然提出计划的轨迹，同时把决定权留到审批卡。

## 5. 审批卡规则

看到审批卡后，先读“假设与限制（批准即确认）”和逐列改动，再决定。

- 卡片含 `parse_datetime` / `order_date` 的日期转换：输入 `n` 拒绝，不要输入哈希。然后按第 4 节回答“去掉 order_date 的日期转换，其余保留”。
- 卡片含 `customer_name` 的 casefold（或任何会改变姓名大小写的步骤）：输入 `n` 拒绝。customer_name 只允许 strip / collapse_ws；nfkc 若 diff 不为 0 也拒绝。
- 卡片不含日期转换，且行列不增删、改动列符合口径：输入预览哈希前 6 位批准。
- 卡片出现未预期的列、删行/删列、或“直接写入常量”类步骤：输入 `n` 拒绝，先问理由，不要批准。
- 拒绝也是有效数据；不要为了“跑完”而批准越界计划。

## 6. 失败与重跑

- 出现 403/429/5xx、`模型本轮失败`、或任何失败回合：保留原工作区，不要在同一槽位继续补；换一个新 Root 重跑该槽位。
- 第一次 `propose_plan` 报 `evidence_required` 是工具使用错误，不是 provider 失败；可以补读只读工具后重提，但要记入 `tools.errors`。
- 追问粘贴错、重复粘贴、或中途改了回答口径：该槽位作废，换新 Root 重跑。
- 不要删除旧工作区；原始审计日志是证据。

## 7. 每个槽位结束后的检查

先看 `report.json` 的头部：

- `model_stability.protocol_clean` 是否为 `true`
- `model_stability.failed_turns` 是否为 `0`
- `prompt_sha256`、`tool_contract_sha256` 是否与 `run-03/04` 一致
- `approvals.decisions`、`approvals.commits` 是否合理（允许 1 次拒绝 + 1 次批准）

再看最终数据：

- `order_date` 必须仍是字符串，不能是 datetime
- 5 行、6 个业务列，不增删
- `country` 全 `US`
- `email` 全小写、无首尾空白
- `status` 全 `active`
- `customer_name` 去首尾空白；如果 fixture 里没有连续空白，`collapse_ws` 实际是 no-op，不要据此声称测过

最后补记正文提问数：

```powershell
python scripts/a2_report.py `
  --workspace .tmp/a2-20261104-88api-rerun/run-01/workspace `
  --prose-questions 1 `
  --out .tmp/a2-20261104-88api-rerun/run-01/report.json
```

按实际次数改 `--prose-questions`；没有正文提问就填 `0`。不要手改原始审计日志。

## 8. 能否与旧槽位合并

三个新槽位都满足下面条件，才能和 `run-03/04` 合并成五次：

- 同一 CSV 哈希
- 同一系统提示词哈希、同一工具契约哈希
- 同一模型字符串
- 初始任务逐字相同
- 四行追问语义相同，且没有重复粘贴
- 最终 `order_date` 保持字符串
- 没有失败回合

任何一项不同，就不要混批；改为五次全部在新 Root 重跑，并在报告里说明原因。

## 9. 这一轮不要做的事

- 不要在补跑前修 `detect` 的 whitespace 证据、报告字段或提示词；这些留到补跑后。
- 不要用 `guarded` 档省审批。
- 不要把“审批次数少”或“工具调用少”写成清洗准确率。
- 不要因为模型说“表已清洁”就停止追问；它是提示词第 12 条明确禁止的说法。
- 不要把 `run-01/02/05` 删掉；它们是“模型提议日期转换 / 人类批准越界计划”的真实行为记录，应单列报告。
## 10. 补跑完成记录（2026-11-04）

### 10.1 补跑过程中发现的新越界

第一轮补跑的 `run-02` 最终把 `customer_name` 全部转成了小写。原因不是模型绕过审批，而是模型在提案里写了 `strip + casefold`，人又在审批卡上批准了这张越界卡片。此后操作单增加了固定规则：`customer_name` 只允许 `strip` / `collapse_ws`；出现 casefold 或任何改变姓名大小写的步骤，输入 `n` 拒绝。

第一轮补跑 `run-02` 原样保留，作为“模型提出越界步骤 + 人类批准越界计划”的真实记录，不删除、不覆盖。

### 10.2 最终补回的槽位

`run-02` 使用新 Root `.tmp/a2-20261104-88api-rerun2` 重跑，只有 `run-01` 一个槽位：

- 首次提案含 `order_date` 日期转换，输入 `n` 拒绝；
- 第二次提案不含日期转换，姓名只做 `strip + collapse_ws`，批准并提交；
- `protocol_clean=true`，`failed_turns=0`，`retries=0`；
- 工具 17 次、错误 0 次，`verify` 1 次；
- 审批 2 次决定、1 次提交；
- 正文提问 0 次，报告已用 `--prose-questions 0` 重新生成。

最终数据：5 行、6 个业务列；`customer_name` 保持原大小写；`order_date` 仍为字符串；`country` 全 `US`；`email` 全小写；`status` 全 `active`。

### 10.3 最终五次的组成（补跑拼合样本）

| 槽位 | 工作区 | 判定 |
|---|---|---|
| 旧 run-03 | `.tmp/a2-20261104-88api/run-03` | 可用 |
| 旧 run-04 | `.tmp/a2-20261104-88api/run-04` | 可用 |
| 新 run-01 | `.tmp/a2-20261104-88api-rerun/run-01` | 可用 |
| 新 run-03 | `.tmp/a2-20261104-88api-rerun/run-03` | 数据正确，但 `verify_calls=0`，按“验证偏弱”单列 |
| 重跑 run-02 | `.tmp/a2-20261104-88api-rerun2/run-01` | 可用 |

五个槽位的 `prompt_sha256` 均为 `8d46fe9d2ed22c0b8c20043387f60d7b96b70969e5b3f1b8ed3ca1cbf7fbb514`，`tool_contract_sha256` 均为 `5c8ec6da381228103f751fb2ac0d9434aa0994f09c09926a9c834cffc57add45`，最终数据均为上述口径。

记录时必须保留两个区别：

- 新 run-01 和新 run-03 各有 1 次工具错误（`propose_plan -> evidence_required`），随后补读证据并重提成功；这是工具使用错误，不是 provider 失败。
- 新 run-03 没有调用 `verify`。它的最终数据正确，但不能写成“验证通过”，只能写成“数据正确，验证步骤缺失”。

### 10.4 不能忽略的口径说明

- 这五次是**补跑拼合样本**，不是同一时间连续跑出的五次。旧 `run-01/02/05` 作废的原因、第一轮补跑 `run-02` 的失败记录都保留在各自工作区，不能只展示最终五个槽位。
- 重跑 `run-02` 过程中，人拒绝了一次含 `order_date` 日期转换的首提案。这个槽位因此包含一次人工拒绝干预，不能和其他“一次提案即通过”的槽位混为一谈。
- 审批通过不等于语义正确。第一轮 `run-02` 就是反例：卡片被批准了，但 `customer_name` 被错误地 casefold；正确性只能由最终数据检查支持。
- 最终数据里 `country` 全 `US`、`email` 全小写，是对原 CSV 的实际改动：原文件含 `USA`、`United States` 和 `Alice@Example.COM`，不是原始数据本来就这样。
- 新 `run-01` 和新 `run-03` 各有 1 次工具错误，不能写成 `tools errors=0`；它们只是没有 provider 失败回合。
