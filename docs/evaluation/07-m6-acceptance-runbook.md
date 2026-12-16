# M6 真模型综合验收：已确认预注册与运行手册

> 状态：2026-12-15 续记，attempt 1（宿主 CLI 并发 `ask_user` 缺陷）与 attempt 2（提交重放遗漏残差标记导致 `preview_mismatch`）均已标为无效并完成修复与回归；attempt 3（`.tmp/m6-adult-deepseek-03/`）已运行结束，为**有效预算截止/未完成轨迹**（3 次批准均成功提交，最终 41,799×15，类别规范化未提交、三条追问与最终报告未完成）。用户已于 2026-12-15 指示“结束本轮”，**采用 attempt 3 作为 M6 最终预算截止轨迹，不再另开 attempt 4**。详见 §3.4、[实验记录](../../EXPERIMENT-LOG.md)与[工作日志](../worklog/2026-12-15.md)。关联：[课程实施计划](06-course-report-plan.md)、[Shadow 运行手册](04-shadow-runbook.md)、[Shadow 整改](05-shadow-remediation.md)。

## 1. 要回答什么、不能回答什么

M6 观察整改后的真实模型在一张固定的 Adult 输入上如何计划、调用工具、处理残留、经历审批与修正、结束并报告边界；同时记录运行前后的**描述性质量指标**。

边界：

- 数据组 oracle、外部 `_rid` 和 role sidecar 尚未接入，因此 M6 不计算清洗准确率、召回率、误伤率或“正确率”。
- `verify.ok=true` 只表示所列断言通过；受保护列未改也不等于整表安全。
- 若一次运行只完成部分操作，结果是**预算截止轨迹/未完成轨迹**，不能写成任务完成或“已清洗”。
- M6 不自动生成分类成绩；若要打分，须另按 M5 的固定输入、官方测试集和评分器预注册，不能事后挑选指标。

## 2. 已确认的决策

以下决策已于 2026-12-14 由用户确认，写入开跑前 `protocol.json`，运行中不得更换模型、任务文本、档位或阈值。

| 决策项 | 已确认口径 | 状态 |
| :--- | :--- | :--- |
| M5 D 的正式取舍 | 采用 d-04 为正式 D（25 分钟活跃上限，正常完成）；d-01 的 15 分钟预算截止轨迹保留为历史；d-02/d-03 为无效/待核，不采用。 | 已确认 |
| M6 固定输入 | 复用 `.tmp/shadow-adult-01/input.csv`（42,329 行 × 15 列，SHA-256 `9845ce9d19a7ac71539cd751e6850dc9bbf25e1cd0b5cc05475b6bbb6f88b2e4`，`四种不放大`，seed 0，与 pilot 01 同表）。输入本身含标签污染，`income` 只作受保护列，不是干净真值；这不是全新输入。 | 已确认 |
| 模型、provider、endpoint 与数据授权 | `deepseek/deepseek-flash`，`https://api.deepseek.com`；用户明确授权向 DeepSeek 发送 Adult 样本与统计。凭据只经运行时环境变量注入子进程，不写入文档、协议、状态或日志。 | 已确认 |
| 审批档位 | `review`（逐提案真人审批）。 | 已确认 |
| 预算与止损 | **M6 沿用 15 分钟活跃上限（900,000 ms）**，不是 M5 D 的 25 分钟；非缓存 token 500,000；模型响应 50 次；同一失败工具连续 3 次即停；源 CSV 哈希变化即停。active 以监控器 `status.json` 为止损依据，报告值只作事件推导参考。 | 已确认 |
| 审批与追问口径 | 沿用 `04-shadow-runbook.md` §3.1–3.2（不删行、不填推测值、不动 `income` 等固定边界）；任务使用 `scripts/shadow-task-default.txt`，三行追问使用 `scripts/shadow-followups.txt`，由用户在独立控制台逐条输入，不把追问作为 `--task` 传入，也不使用 `--once`。 | 已确认 |
| 真人集中运行 | 用户本人值守并处理审批、提问与三行后续追问；审批必须用户本人输入控制台显示的 `preview_hash` 前 6 位或拒绝，脚本与模型不得代输；结束时用户输入 `/quit`。 | 已确认 |

## 3. 开跑前冻结与本地预检

### 3.1 冻结材料

attempt 3 使用全新运行目录 `.tmp/m6-adult-deepseek-03/` 并已保留；若用户决定补跑 attempt 4，另用全新目录 `.tmp/m6-adult-deepseek-04/`，不得复用或覆盖旧工作区。`.tmp/m6-adult-deepseek-01/` 与 `.tmp/m6-adult-deepseek-02/` 是已保留的无效运行，`.tmp/m6-adult-deepseek-03/` 是已保留的有效预算截止运行，均不作为后续工作区。开跑前保存：

1. 固定输入 `.tmp/shadow-adult-01/input.csv` 及其 `manifest.json`；核对行数、列数、污染配置、seed、受保护列 `income` 与 SHA-256。
2. `protocol.json`：实验编号、模型、provider/endpoint、审批档位、任务文本及 SHA-256、追问文本及 SHA-256、预算阈值、输入 SHA-256、起始版本、受保护列、主要观察目标与解释边界。
3. `provenance-before.json`：用 `scripts/record-provenance.py --out <run>/provenance-before.json --csv <input> --model deepseek/deepseek-flash` 记录 HEAD、diff/status 哈希和 untracked 文件哈希；结尾另记录 `provenance-after.json` 以核对运行期间未改源码/文档。
4. 受监督入口 `.tmp/m6-adult-deepseek-03/run-m6.py` 及其 SHA-256；入口只启动独立控制台、监控阈值并记录，不代输审批或追问，不覆盖已有工作区。

运行期间不改 tracked/untracked 源码与文档；若必须改，先停止并保留旧工作区，重新记录指纹后用新目录重跑。完成运行并记录 provenance-after 后再追加台账与工作日志。

### 3.2 本地回归（不调用真实模型）

在本目录（`data-quality-agent/`）用项目 `.conda` Python：

```powershell
.conda\python.exe -X utf8 scripts\check-demo.py
.conda\python.exe -X utf8 -m pytest -q
```

2026-12-15 续记实测：`check-demo.py` 通过，Python `33 passed`、Node `23 passed`（日志 `.tmp/demo-check-ucitcm5z/`）；全量 `pytest -q` 退出码 0，仅既有 pandas `DatetimeTZBlock` 弃用警告。不要用系统 `anaconda3` Python 启动 `check-demo.py`：Node 子进程会找不到 `dq_core`，那是环境问题而非代码回归。

另需在开跑前核对：

- `scripts/record-provenance.py` 新生成的指纹与当时工作区一致；
- 新工作区 `init --csv <input> --protected income` 成功，`dq status --json` 的 base version、行数、列数和源文件 SHA 与 manifest 一致；
- 新工作区 `.state/agent-cli/` 尚无旧审计；不得在原工作区上继续或覆盖；
- `agent/.pi-agent/models.json` 无 `deepseek` provider override，避免把密钥发送到意外地址；
- 如需输入基线质量报告，使用包含 `.[evaluation]` 依赖的 Python，并把 `src` 加入 `PYTHONPATH`：

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -X utf8 scripts\quality_report.py `
  --csv .tmp\shadow-adult-01\input.csv --out-dir .tmp\m6-adult-deepseek-03\before-quality
```

2026-12-14 预检测试已对同一输入验证报告工具链（`.tmp/m6-preflight-quality/`）；该预检产物不是 M6 基线或结果。运行结束后用同一口径生成 `after-quality` 并 `--save-candidate`。

### 3.3 首次尝试（attempt 1，无效）与修复

- `m6-adult-deepseek-flash-01`（`run_20261214154501_3148d14e`，`.tmp/m6-adult-deepseek-01/`）因模型同回合并行发出 3 个 `ask_user`，而 `HostPolicyBackend` 并发调用 `readline/promises`，q_001 收到回答后 q_002/q_003 永久挂起，控制台无法继续。该次运行标为**无效**，保留原目录作缺陷证据。
- 修复：[`agent/src/cli.ts`](../../agent/src/cli.ts) 增加 `#interactive` 共用队列，串行化需要终端读入的 `ask_user` 与 `propose_plan` 审批路径；[`agent/test/cli.test.ts`](../../agent/test/cli.test.ts) 增加 3 个并行 `ask_user` 的回归，CLI 测试 14/14 通过。
- 全量本地回归：`.conda\python.exe -X utf8 scripts\check-demo.py` 通过（Python 33 passed、Node 23 passed，日志 `.tmp/demo-check-bvmve_n6/`）；`.conda\python.exe -X utf8 -m pytest -q` 退出码 0（仅既有警告）。
- **attempt 2（无效）与第二处内核修复**：`m6-adult-deepseek-flash-02`（`run_20261215021143_556bbd28`，`.tmp/m6-adult-deepseek-02/`）在相同 M6 口径下运行；用户回答 2 个提问并批准 3 个提案（14/6/1 步，改动 34,897/12,745/114 格），但 0 提交。根因：`propose_plan` 在 `run_plan` 之后追加的离群写入标记与 `column_contract_residual` 残差标记未被提交重放 `_commit_plan_locked` 复现，三个获批提案均 `preview_mismatch`，连续 3 次同工具失败触发止损（`active_ms=478547`、12 次响应、非缓存 42,245 token、HEAD `v_71125f52be5ed03ef99a9145` 未变）。该次整次无效，原目录保留作证据。
- 修复：`src/dq_core/session.py` 抽取 `_complete_plan_flags(...)`，提案与提交共用同一套离群写入/残差标记补全；`tests/test_remediation.py` 新增 `test_standardize_missing_with_residual_flag_can_be_committed`，`tests/test_outliers.py` 的 `test_approve_modify_decision_allows_the_exact_replacement` 扩为批准并提交离群写入提案。验证：定向 23 passed、全量 `pytest -q` 退出码 0、`check-demo.py` Python 33 + Node 23 通过（`.tmp/demo-check-ucitcm5z/`）；三个隔离副本重放原失败提案均成功且 `income` 逐值一致（副本已清理）。
- attempt 3 在全新目录 `.tmp/m6-adult-deepseek-03/` 使用相同 M6 口径执行，不覆盖 attempt 1/2；实验编号记为 `m6-adult-deepseek-flash-03`。

### 3.4 attempt 3 实测（有效预算截止，已采用为最终轨迹）

- **身份与材料**：`m6-adult-deepseek-flash-03`，运行 `run_20261215025344_157b6de0`，上海时间 2026-12-15 10:53:44–11:25:32；材料在 `.tmp/m6-adult-deepseek-03/`（`protocol.json`、`status.json`、`report.json`、`provenance-before/after.json`、`before-quality/`、`after-quality/`、`agent-workspace/`）。起始 `v_71125f52be5ed03ef99a9145`，最终 HEAD `v_94418896f48c54d74eee4605`；输入 SHA 与运行前源码/文档指纹前后一致。
- **预算与用量**：监控器 `status.json`：`state=finished`、`active_ms=901067.7`（上限 900,000）、`responses=22`、`non_cache_tokens=null`、`missing_usage=1`、`stop_reason=active_time_limit`、`exit_code=1`；`report.json`：墙钟 1,904,108 ms、审批等待 1,003,477 ms、提问等待 172,308 ms、事件推导 active 900,631 ms、扣人工等待 728,323 ms。21/22 次响应有 usage（输入 46,899、输出 28,861、缓存读 975,744、reasoning 15,058、总计 1,051,504），缺少 1 次 usage 使非缓存 token 闸门为 unknown；模型稳定性 `recovered`（1 次连接错误重试成功），`protocol_clean=false`。
- **过程与提交**：46 次工具调用、7 次错误（2 次 `ask_user` unknown checked call、1 次 schema 校验、1 次 `evidence_mismatch`、1 次 `evidence_required`、2 次 `bridge_timeout`），`verify_without_assertions=0`。用户回答 2 个结构化提问（原始值 15 列含 income 作比较键判重保留首行；空串/哨兵统一为 NULL、不填补），批准 3 个 R4 提案（`hash_prefix_match`）、拒绝 0 个、提交 3 个。提交链：`v_71125...` → `v_40472d0d9ed5c41d8b2fa4c9`（1 步 `drop_duplicates`，删 530 行，改 0 格）→ `v_af9ad00b8c23f623e36a00b7`（13 步，6 个数值列缺失标准化/单位提取/decimal，改 250,794 格）→ `v_94418896f48c54d74eee4605`（8 步，8 个类别列缺失标准化，改 22,080 格）。合并类别规范化的两次尝试因 `bridge_timeout` 未提交，拆批后仅完成缺失标准化；随后在重新取证类别大小写/空白时触发 active 上限，类别规范化未提交，三条固定追问与最终报告未完成（审计仅初始 `user.message`）。
- **验证与质量**：`v_40472...` 的 `verify` 为 `ok=false`，`protected_unchanged(income)` 因删行改变行集合而报 `changed:["income"]`；独立按 `_rid` 核对，最终 41,799 行与基准按 15 列原始值去重保留首行的结果一致，保留行 `income` 逐值一致（标签计数随删行 30,559/11,770→30,145/11,654）。`v_af9ad...` 的 `verify` 为 `ok=true`（4 条断言：6 个数值列解析率 1、dtype decimal、行数 ≤41,799、数值列无哨兵），不覆盖最终类别批次、不等于整表干净。`quality_report.py`：42,329×15→41,799×15；空白 28,177→34,811，哨兵 6,111→0，带后缀哨兵 609→0，缺失率 5.4002%→5.5521%；完全重复行 530→430，重复率 1.2521%→1.0287%；数值解析率 94.748964%→100%；MAD 候选 9,413→9,795；改 272,874 格、删 530 行、列数 15→15。类别列仍残留空白/大小写变体，最终尚有 430 行完全重复。
- **决定与承接**：本次为**有效预算截止/未完成轨迹**，不是无效程序错误，也不是任务完成或“已清洗”。该待定项已由用户于 2026-12-15 以“结束本轮”决定关闭：**采用 attempt 3 作为 M6 最终预算截止轨迹，不再另开 attempt 4**；原始材料与未解决项保留。若未来另行获批重启，才另建全新目录并沿用本手册已确认的 M6 口径（15 分钟，不改为 M5 D 的 25 分钟），不覆盖 attempt 1/2/3。

## 4. 运行与止损

1. 启动前核对输入 SHA、初始版本、受保护列和指纹；开始后不更换模型、不改任务文本。
2. 在独立控制台运行 Node CLI：`--workspace <ws> --python .conda\python.exe --agent-dir agent\.pi-agent --model deepseek/deepseek-flash --mode review --task <task>`，不带 `--once`；首轮任务自动开始，之后用户逐条输入三行追问并在结束时 `/quit`。
3. 用户本人在独立控制台处理审批（输入显示的 `preview_hash` 前 6 位或 `n`）、结构化提问和追问；脚本仅记录，不代输。
4. 受监督入口按监控器事件计算 active 时间、非缓存 token、模型响应和连续工具失败；阈值分别为 900,000 ms、500,000、50 次、同工具连续 3 次；源 CSV 哈希变化即停。触发阈值时写 `status.json`、终止子进程并保留工作区。
5. 同时保存监控器 `status.json` 与从审计事件生成的 `report.json`，两者不互相覆盖，也不手改审计 JSONL；`status.json` 的实际止损事实优先于 `report.json` 闸门。

## 5. 跑完后的检查与成果

运行目录至少保留：`protocol.json`、`provenance-before.json`、`provenance-after.json`、`status.json`、`report.json`、工作区/审计/提案、候选版本及导出或附件、`before-quality` 与 `after-quality`（同一 `quality_report.py` 口径）、供人读的汇总。

逐项核对并记录：

- **身份与边界**：输入 SHA 前后一致、运行期间代码/文档指纹一致、最终 HEAD 及提交链、行数/列数、`income` 逐值或哈希是否未变；若有变化，记录审批依据与影响，不自动视为越权。
- **工作与验证**：工具调用次数、分类、错误数、`verify_calls`、`verify_without_assertions`；每条 `verify` 的断言、通过/失败项；失败断言原文与原因，不把单项断言失败扩大成“整表失败”，也不把 `verify.ok=true` 写成整表干净。
- **审批与提问**：批准/拒绝次数、提交次数、提案步数/改动范围/风险与假设；结构化提问和正文提问、回答摘要；未完成提案与超时；用户三行追问是否全部输入及模型回应。
- **耗时与用量**：`turn_wall_ms`、`approval_wait_total_ms`、`question_wait_total_ms`、`active_ms`、`active_excluding_all_human_ms`、监控器 active；usage 状态、输入/输出/缓存写/缓存读/非缓存 token、缺失 usage 次数；`model_stability.classification`（`clean`/`recovered`/`dirty`/`infra_failed`）。
- **前后质量（描述性）**：数值解析率、不可解析数值格、空白/哨兵/带后缀哨兵、完全重复冗余行、MAD 候选、行保留率、逐列变化格数与样例；按 `quality_report.py` 的同一口径对比，不把描述性变化写成正确性分数。
- **结论与范围**：哪些假设得到支持、被削弱、不可判；哪些解释被采纳/拒绝/暂缓，决定人、依据和承接设计。负结果、零效应和预算截止结果都记录。

## 6. 记录与更正

- 实验结束（含失败、零效应、预算截止）后在 [`EXPERIMENT-LOG.md`](../../EXPERIMENT-LOG.md) 新增带日期的条目，写明编号/版本、可核对结果和原始材料位置、假说、决定、观点变化与承接设计；必要时在实际日期工作日志（如 `docs/worklog/2026-12-14.md`、`2026-12-15.md`）追加。
- 后续更正不覆盖旧条目：新增带日期的变更并链接原条目；程序错误保留错误、影响范围、修复和重跑记录，受影响结果标为无效或待核。
- 不在同一工作区手工改数据后继续；不覆盖原始 CSV、工作区、审计或报告；不擅自 commit/push。

## 7. 已确认后的边界

用户已确认第 2 节决策，允许向 DeepSeek 发送本次固定 Adult 样本与统计并启动 M6；这不等于放宽实验解释边界：仍不得把本地回归、`verify.ok=true`、审批通过或受保护列未改写成“整表干净/清洗完成”，也不得把单次轨迹外推为通用能力排名。实际运行状态与结果以该次运行的 `protocol.json`、`status.json`、`report.json`、审计与后续台账记录为准。
