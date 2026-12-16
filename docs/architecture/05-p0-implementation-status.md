# P0 安全内核实现状态

> 状态：已实现部分的验收记录，2026-11-03。
>
> 范围：覆盖 Python 安全内核、Pi 宿主桥和最薄智能体 CLI。四人协作契约、数据组合并、分类/聚类任务和真实 LLM 效果评测仍未完成。
>
> 用途：把“文档里说要这样”与“代码现在真的这样”分开。任何对外汇报都必须以本文的“已实现/未实现”边界为准。

## 0. 一句话结论

Python 安全内核、Pi 宿主桥和最薄智能体 CLI 已经可以完成“探查 → 提案 → 影子预览 → 短卡片人工审批 → 宿主直接提交版本 → 验证 → 人工回滚”的闭环，并且把模型权限、证据伪造、路径逃逸、半成品预览、并发提交、类型损失和文本注入等出口做成了代码检查。

但这不等于“完整 Agent 已安全上线”：`a2-run-04` 的日志记录使用 `xteristic/claude-opus-5-5`，已完成一次方案 A 真人审批；2026-11-03 下午用户本人又在真实 TTY 跑了 3 次（`.tmp/a2-20261103/run-01..03`），但三次追问不同、其中一次遇到 529 重试、一次没做日期转换，只能算“链路通过 + 行为观察”，**不是可比的 A2**。修复后需要用固定任务和固定追问脚本重跑。`verify` 现在在模型 schema 和 Python 内核两侧都要求至少一条断言；空调用会被拒绝，管理 CLI 的空断言只做事件链校验并返回 `content_verified: false`。没有 OS 级沙箱，`auto` 未开放，部分算子的证据生成器还没有做。

## 1. 现在实际能跑什么

当前有 Python 核心、管理面 `dq` CLI、Pi 宿主和最薄智能体 CLI；还没有桌面端，也还没有真实 LLM 效果数据：

1. `Workspace.create()` 读取 CSV，复制输入、计算哈希、建立 base 版本并写 `INIT` 事件；
2. `AgentSession` 以逐提案审批档（`review`）或风险分级档（`guarded`）模式探查和提出计划（档位定义见 [`concepts/02-canonical-terms.md`](../concepts/02-canonical-terms.md) 第 1 节）；
3. `propose_plan()` 在 run 的影子目录执行预览，生成真实 diff、风险、影响和 `preview_hash`；
4. `HostControl` 生成审批摘要、批准、批准并提交，或把 HEAD 移回祖先版本；
5. 宿主在审批后调用 `HostControl.approve_and_commit()`；内核重新执行计划、核对预览哈希、在进程内部生成并消费审批 token，再原子写入不可变版本；模型没有提交工具；
6. `verify()` 对当前版本或指定版本做结构化断言；
7. `dq init/status/propose/diff/approve/commit/verify` 走 worker JSON 请求路径；`approve` 只接受 TTY 并要求输入预览哈希前缀；
8. `agent/src/cli.ts` 把 Pi、5 个领域工具 + `ask_user`、`host_approve_commit`、`host_export_preview_diff`、`host_status` 和 `host_revert` 接成人类对话壳；模型只调用 `propose_plan`，审批后由宿主直接提交；Python 生成 `approval_view`（宿主）和 `model_view`（模型），Node 只负责短卡片渲染和命令状态机；模型只收到白名单精简视图，Node 在提交前按白名单重建并校验，看不到完整审批摘要和逐步 diff；前缀输错最多重试 3 次，批准时仍把完整哈希和 view 摘要哈希交给 Python 校验；`/revert` 只处理人类命令；
9. 当前测试基线为 Python **268 passed / 1 skipped**、Node **89 passed**（pilot 01 整改后；P2 报告口径已加入）；`a2-run-04` 日志记录使用 `xteristic/claude-opus-5-5`，已完成一次方案 A 真人审批；该 provider 此前出现过 502，当前可用性以运行日志为准；A2 三次真人运行的结论与已知问题见 [`../worklog/2026-11-03.md`](../worklog/2026-11-03.md)；
10. `ask_user` 已升级为结构化澄清请求：问题带 `kind/reason/checked/options/default/blocking`，宿主校验并写 `question.*` 事件，`decisions.md` 由日志派生；回答仍不生成审批 token。详见 [`08-clarification-requests.md`](08-clarification-requests.md)。
11. 已有最小 replay：`agent/src/replay.ts` 从 JSONL 重放工具轨迹，按 `tool_call_id` 配对、核对参数哈希和结果、从 `question.*` 重建 `ask_user` 回答、遇到 `approval.commit`/`host.revert` 停止；报告区分 `verified` 和 `unverified`。详见 [`09-replay-and-evidence.md`](09-replay-and-evidence.md)。
12. `detect` 已接入 MAD 统计离群候选：默认 `k = 3.5`，只产生候选和检测器边界；覆盖候选格的 `set_cell` / `fill_constant` 必须引用宿主记录的用户结构化决定，否则拒绝。细节见 [`11-operator-contract-v2.md`](11-operator-contract-v2.md) §3.7.1 和 `tests/test_outliers.py`。

模型能看到的领域工具是：

| 工具 | 作用 | 是否改正式数据 |
| :--- | :--- | :--- |
| `inspect` | 查看少量样本和列视图 | 否 |
| `profile` | 统计缺失、重复、日期、类别、哨兵等，并登记证据 | 否 |
| `detect` | 用确定性规则报告常见质量问题 | 否 |
| `propose_plan` | 校验计划、在影子目录预览，并按宿主策略请求提交 | 否；只写 run 内预览文件；提交由宿主执行 |
| `verify` | 对版本做断言 | 否 |

另有宿主语义澄清工具 `ask_user`。`contracts.assert_model_tool_inventory()` 和 Pi 侧的 `assertToolInventory()` 都要求工具集合精确等于 5 个领域工具 + `ask_user`，共 6 个；`commit_plan` 不在其中。CLI 的 `ask_user` 回答是结构化结果（含 `source` 与 `approval: false`），永远不会生成审批 token；自由文本必须再输入 `confirm` 才记录。提交、`revert`、审批和 `publish` 不是模型工具。

## 2. 已经封住的出口

| 出口 | 已实现的做法 | 主要代码 | 对应测试 |
| :--- | :--- | :--- | :--- |
| 档位名被误解、文档与代码漂移 | `review` 恒审批、`guarded` 低风险自动提交，由锁定测试固定；术语表登记直觉陷阱 | `session.py`、`docs/concepts/02-canonical-terms.md` | `test_mode_semantics.py`（5 条） |
| 模型调用 shell、任意文件、网络、提交或 `revert` | 模型工具清单固定为 5 个领域工具 + `ask_user`；`handle_request` 拒绝 `commit_plan` 和清单外工具；提交只在 `HostControl`，回滚只在 `HostControl` | `contracts.py`、`worker.py`、`host.py` | `test_bridge_commit_plan_is_not_a_model_tool`、`test_revert_is_host_only_and_ancestor_only`、`test_t9_paths_and_tool_inventory_are_closed` |
| 模型携带审批 token 自我批准 | 模型请求 schema 不接受 `approval_token`；token 只走宿主 commit 路径 | `worker.py`、`host.py`、`session.py` | `test_model_request_cannot_carry_an_approval_token` |
| 人批准的是模型写的说明，不是实际影响 | `propose_plan` 在影子目录执行并计算 diff；审批绑定 preview、提案、基础版本、输入、策略、引擎和 operator set | `session.py` | `test_review_requires_kernel_generated_approval`、`test_approval_expiry_and_single_use` |
| 半成品 preview 被展示或批准 | preview 先写临时目录，最后写带三文件 SHA-256 的 `complete.json` 并原子 rename；`HostControl` 读取一次字节、重算文件哈希，再重算数据表和 diff 的语义哈希 | `session.py`、`host.py` | `test_host_control_refuses_an_incomplete_preview`、`test_host_control_refuses_a_preview_with_a_missing_artifact`、`test_host_control_rejects_tampered_preview_artifact` |
| 人看到 A、执行 B | 提案保存 `preview_data_sha256` 和 `preview_diff_sha256`，`_proposal` 重算 `preview_hash`；宿主从同一份字节校验 data/diff/summary，审批记录绑定摘要哈希和文件哈希 | `session.py`、`host.py` | `test_host_control_rejects_a_rehashed_but_wrong_summary`、`test_host_control_rejects_rehashed_data_with_different_content`、`test_proposal_diff_summary_tampering_is_rejected` |
| 篡改提案、证据或复用旧证据 | 提案重新校验 plan、哈希、基础 manifest、输入、策略和版本；证据 ID 由内容哈希生成并在读取时重算；证据绑定 base 版本和输入哈希 | `session.py`、`ops.py` | `test_profile_evidence_rebinds_to_current_head`、`test_t7_evidence_cannot_be_fabricated_or_reused` |
| 用 `../` 或伪 ID 穿越目录 | 版本、提案、证据 ID 先正则校验，再用 `safe_join` 和 `ensure_inside_plain` 检查解析路径及符号链接/reparse point | `util.py`、`session.py`、`workspace.py` | `test_t9_paths_and_tool_inventory_are_closed`、`test_tampered_evidence_and_proposal_are_rejected` |
| 并发提交覆盖 HEAD | commit 使用 `expected_head` 做 compare-and-swap；版本写入和宿主 revert 共用 `commit.lock` | `workspace.py`、`session.py`、`host.py` | `test_concurrent_commits_serialize_and_one_wins` |
| 事件日志被悄悄改乱 | 事件带 `seq`、`prev_hash`、`event_hash`，读取时校验顺序、链和语义；COMMIT/HEAD_MOVED 只能合法移动 HEAD | `workspace.py` | `test_event_log_tampering_is_detected`、`test_revert_is_host_only_and_ancestor_only` |
| 小删改拆分绕过阈值 | 累计 changed cells、removed rows、removed columns 从已提交提案的 applied impact 推导；新提案再累加 | `session.py` | `test_cumulative_small_changes_trigger_approval` |
| 无证据地写入字面值或做语义改写 | `set_cell`、`fill_constant` 生成 `literal_write_requires_approval`；`map_categories`、`standardize_missing` 生成语义改写标记；`normalize_text` 合并不同原值时也生成标记；`guarded` 下都必须人工批准 | `ops.py`、`session.py` | `test_literal_writes_require_approval_in_guarded_mode`、`test_guarded_category_mapping_always_requires_approval`、`test_guarded_missing_standardization_always_requires_approval`、`test_guarded_text_normalization_that_merges_values_requires_approval` |
| 类型转换只覆盖半列，造成混合类型 | 类型类算子必须 `scope=all`；`cast_type`、`parse_datetime`、`convert_unit` 覆盖整列；写入值必须符合逻辑类型 | `ops.py`、`contracts.py` | `test_type_changing_operation_cannot_cover_only_part_of_a_column`、`test_t8_type_precision_null_and_empty_survive` |
| 前导零标识符被数值化 | 整数/小数转换遇到 `0\d+` 直接拒绝；检测工具会报 `leading_zero_identifier` | `ops.py`、`session.py` | `test_detect_reports_leading_zero_identifier`、`test_t8_type_precision_null_and_empty_survive` |
| 日期日/月顺序静默改错 | 内核推导日/月互换格式；locale 依赖、两位年份和未知指令直接拒绝；紧凑日期格式、歧义和混合格式触发审批；证据区分 ambiguous、primary-only、alternative-only、unparsed 和 coverage | `dates.py`、`session.py`、`ops.py` | `test_date_ambiguity_is_kernel_derived_and_flagged`、`test_mixed_date_orders_are_flagged`、`test_iso_dates_are_not_marked_as_day_month_ambiguous`、`test_unsupported_date_format_is_rejected_before_execution`、`test_compact_date_format_is_flagged_for_approval` |
| 表头或错误信息篡改终端/审批界面 | 表头拒绝控制字符、双向控制符和超长名称；样本与 diff 用 `safe_text`；`DQError.to_dict()` 统一清理错误详情 | `table.py`、`util.py`、`errors.py` | `test_control_characters_in_header_are_rejected`、`test_control_characters_are_escaped_for_humans`、`test_error_details_are_escaped_for_humans` |
| 脚本夹带宿主工具、提交或审批 token | `propose --script` 只接受 `inspect/profile/detect/propose_plan/verify`；`commit_plan`、`ask_user` 和未知字段直接拒绝；脚本 `base` 必须等于当前 HEAD | `cli.py` | `test_cli_script_rejects_host_tools_and_inline_tokens`、`test_cli_script_rejects_commit_plan`、`test_cli_script_rejects_stale_base` |
| 非交互或误点批准 | `approve` 只接受 TTY，必须输入预览哈希前 6 位；没有 `--yes`；错误前缀不产生审批 | `cli.py` | `test_cli_approve_requires_a_tty`、`test_cli_approve_rejects_wrong_hash_prefix`、`test_cli_approve_rejects_a_piped_stdin` |
| `ask_user` 回答被当成审批 | `AskUserBroker` 只返回 `{"answer": ..., "approval": False}`；前缀由宿主写死；worker 对误路由的 `ask_user` 报 `host_tool_misrouted` | `ask_user.py`、`worker.py` | `test_ask_user_answer_is_not_approval`、`test_worker_rejects_misrouted_ask_user` |
| 算子已声明但永远缺证据 | `propose_plan` 在预览前检查证据生成器；`convert_unit` 直接报 `evidence_generator_missing`，`status` 列出它 | `session.py`、`cli.py`、`contracts.py` | `test_convert_unit_fails_before_execution`、`test_status_lists_ops_without_evidence_generator` |

## 3. 验证方法

所有临时文件都放在项目内的 `.tmp/`，不要写到系统 `Temp`：

```powershell
$env:TEMP = (Join-Path (Get-Location) '.tmp')
$env:TMP = $env:TEMP
python -m compileall -q src tests
python -m pytest -q
```

最近一次结果：**268 passed / 1 skipped**（1 条全量 Adult 对拍在缺少数据组包时跳过；覆盖 P1a/P1b、patch、MAD、KNN、列合同/残差审计/引擎回填等）。Node 侧另有 **88 passed**，由 `agent` 目录的 `npm test` 运行。pilot 01 的失败证据与整改见 [`../evaluation/05-shadow-remediation.md`](../evaluation/05-shadow-remediation.md)。

## 4. 仍然没有封住的风险

这些不是“以后优化”，而是当前不能对外宣称已经解决的问题：

| 风险 | 现状 | 为什么仍然危险 | 下一步门槛 |
| :--- | :--- | :--- | :--- |
| 没有 OS 级隔离 | Python 与宿主仍可能同用户运行 | 路径检查只能防误操作，不能防同用户恶意进程读取 `oracle/`、改事件日志或伪造凭据 | 正式实验前使用容器、独立用户、只读挂载或把 oracle 移出本机；当前推荐后者，详见 `evaluation/01-oracle-isolation.md`。否则不得宣称“Agent 物理上看不到 oracle” |
| 预览哈希不是外部签名 | 同用户进程可以同时改 preview、`complete.json` 和提案；当前校验能防意外损坏、崩溃和“文件写完后被换掉”，不能防有权限的恶意重算 | 不能对外宣称“审批内容绝对不可篡改” | 正式评测需要独立用户/容器或外部锚定 |
| 方案 A 只验收了一次 | 2026-11-02 在 `a2-run-04` 用 `api88/claude-opus-5-5` 完成一次真人审批：工具序列为 `inspect/detect/profile/propose_plan/verify/detect`，无 `commit_plan`；`propose_plan` 阻塞到用户输入哈希前缀，宿主提交 `v_d829...` | 5 行合成数据只能证明链路和审批边界，不能证明复杂数据上的清洗质量、稳定性和审批负担 | 用带噪数据集重复 3 次，记录工具错误、审批次数、提案质量、延迟和逐列差异；必要时补声明式断言 |
| `auto` 未开放 | `Policy` 只接受 `review`/`guarded` | 全自动会放大未校准阈值和证据缺口，不能把设计目标当已实现 | 等隔离、证据和阈值实验完成后再开，并单独做红队评测 |
| 阈值未实验校准 | `max_auto_changed_cells=200`、`max_cumulative_changed_cells=2000` 是绝对单元格数；影响信息现在同时给出 `changed_cells / cells_before` 比例，但比例不参与判定 | 绝对阈值会随表规模变化；小表可能过松、大表可能过严；某些语义错误改 1 格也很严重 | 用带噪数据集测误改率、漏检率、人工审批负担；按实验重设 |
| 字面值写入仍无独立证据 | `set_cell`/`fill_constant` 现在强制审批，但没有逐格证据生成器 | 审批能看到 diff，但判断“这个值对不对”仍依赖人；模型可能提出看似合理的错误值 | 后续增加来源证据或把这类操作限制为人工显式指定 |
| `convert_unit` 实际不可用 | 需要 `unit_analysis` 证据，`profile` 尚未生成；`propose_plan` 现在提前报 `evidence_generator_missing`，`status` 会列出它 | fail-closed，不会静默放行，但该能力等于不可用 | 增加单位/量纲证据生成器，并验证精度、offset、输出 scale |
| `handle_outliers` 未实现 | 标为 unsupported | 不会误执行，但也无法处理异常值 | 先定义统计方法、阈值证据和可逆替换策略 |
| 事件哈希链不是签名 | 能发现意外篡改和顺序错误 | 同用户恶意进程可以重算整条链；它不是密码学身份认证 | 与 OS 隔离、只追加存储或外部审计结合 |
| 只有 CSV 输入 | `Workspace.create` 目前只接 CSV | Excel 合并单元格、公式、Parquet 嵌套类型尚未覆盖 | 多格式层单独设计，不能偷偷套用 CSV 假设 |
| 没有桌面端或断点恢复 | 现有 Python 管理 CLI 和 Node 智能体 CLI 都是纯文本，审批当场完成，事件日志可读但 Pi 会话本身在内存中 | 没有图形审批、跨进程待审批队列或会话恢复；CLI 的 TTY 检查只防误用，不是安全边界 | 后续桌面端复用同一审批视图；跨进程审批需要宿主密钥或 OS 隔离 |

## 5. 可以怎么对外说，不可以怎么对外说

可以说：

- 模型侧的 Python worker 工具清单、审批 token 入口和 `revert` 权限已经收紧；
- 提案、预览、证据和版本有内容哈希或事件链校验；
- 预览文件有逐文件 SHA-256，宿主会重算 data/diff/summary 的内容哈希；
- 类型、日期、路径、表头和错误详情有 fail-closed 测试；
- `guarded` 下无证据的字面值写入、语义改写和日期不确定会要求人工审批；
- `dq approve` 和智能体 CLI 都只接受 TTY，必须输入预览哈希前缀；批准后由宿主直接调用 `approveAndCommit`，token 在 Python 进程内部生成并消费，不写到磁盘或日志，也不进入模型上下文；
- `ask_user` 的回答不会生成审批 token。

不可以说：

- “Agent 已经绝对无法读取 oracle”：没有 OS 隔离时这句话不成立；
- “Pi 已经做到安全隔离”：Pi 已接入，但没有 OS 级隔离；
- “全自动模式已经可用”：`auto` 被代码拒绝；
- “200/2000 阈值已经验证安全”：没有实验数据；
- “同用户恶意进程无法篡改预览或审批”：没有 OS 隔离和外部锚定时不成立；
- “所有 17 个算子都可用”：`handle_outliers` 未实现，`convert_unit` 缺证据生成器。
- “CLI 已经能防同用户恶意进程”：不能；CLI 只防误操作、陈旧预览、计划/预览不一致和内核 bug。

## 6. 术语速查

| 术语 | 本文中的意思 |
| :--- | :--- |
| P0 | 进入后续集成前必须封住的安全出口，不是功能优先级 |
| fail-closed | 检查失败就停止或转人工，不能“先继续、后面再补” |
| preview（预览） | 在影子目录执行计划得到的候选表、diff 和影响统计，不改正式 HEAD |
| HEAD | 当前被视作最新候选版本的指针；`revert` 只移动 HEAD，不重写旧版本 |
| CAS（compare-and-swap） | 提交前确认 HEAD 仍等于计划的基础版本，变了就拒绝，防止覆盖别人 |
| 哈希链 | 每条事件包含前一条事件的哈希，改一条会导致后续链不一致 |
| 宿主（host） | 可信的本地控制层，负责展示摘要、收集人类决定、传递审批 token 和执行回滚 |
| 模型工具 | 模型可以主动调用的函数；当前只有 5 个数据领域工具和 `ask_user`，共 6 个；提交不是模型工具 |
| 证据（evidence） | 内核登记、带 base 版本和输入哈希的结构化判断依据，不是模型自由撰写的说明 |
