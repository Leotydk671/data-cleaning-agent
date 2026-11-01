# 咨询 08 综合：Claude 定的下一步、核实结果和实现边界

日期：2026-10-31。范围：只讨论智能体侧；Pi 尚未接入，四人协作契约仍未开始。

## 1. Claude 的决定

Claude 选择 **A：先做 Python 端最小 CLI 宿主**，不先装 Node，也不先做 Pi 扩展骨架。

理由：

- 装便携 Node 有一个未决问题：只能写项目目录，放进去会污染，放外面违反当前写入限制；
- CLI 的审批 broker、渲染、退出码和机器可读输出以后会被 PythonBridge 复用；
- Pi 未接入前，“Pi 暴露 bash” 的风险还不存在，白名单测试属于接 Pi 当天的门槛；
- 没有真实 Pi 可对照时，契约测试只能针对想象中的 API，容易返工；
- 语义类改写已经强制人工审批，但审批界面不存在，所以这些能力目前根本无法端到端提交；再补内核算子只会增加“提交不了”的能力。

Claude 的验收要求：

- 正向：`init`（中文和空格路径）→ `propose` → 未审批 `commit` 拒绝 → `diff` 全量显示 → 交互式 `approve` → `commit` 成功 → `verify` 和事件链通过；
- 负向：篡改预览、跨预览 token、token 重放、CAS 冲突、脚本夹带宿主工具/token、非 TTY 审批、`auto`、`ask_user` 不能产生审批、token 不出现在 stdout/日志/事件、测试不污染项目目录。

## 2. 核实出的不一致

Claude 指出 7 处，逐条核对结果：

| 编号 | 结论 | 代码事实 | 处理 |
| :--- | :--- | :--- | :--- |
| 1 | 真 | `assert_model_tool_inventory()` 原来只强制 6 个领域工具，`ask_user` 缺失不报错；worker 也把 `ask_user` 判为 `unknown_tool` | 改成精确等于 6 + `ask_user`；worker 改报 `host_tool_misrouted`；新增最小 `AskUserBroker` |
| 2 | 真 | `dq_core` 无法阻止 Pi 向模型注册 bash/read/write | 写进文档：工具暴露就是安全边界，白名单必须在 Pi 侧强制执行 |
| 3 | 真 | 之前只有测试直接调用 `HostControl`，没有真正宿主进程 | CLI 成为第一个宿主；但仍不能宣称“Pi 已接入” |
| 4 | 不是矛盾，是当前状态 | 语义类改写需要审批，但审批界面不存在 | CLI 完成后即可提交；自主性档位的本意就是高风险要人批 |
| 5 | 真 | `Policy.max_auto_changed_cells=200`、`max_cumulative_changed_cells=2000` 比较的是绝对单元格数 | 本轮不改判定；影响信息新增 `cells_before` 和 `changed_cells_ratio`，只展示，不参与判定 |
| 6 | 真 | `convert_unit` 在 opset 中 `supported=True`，但 `profile` 不生成 `unit_analysis`，到 `run_plan` 才报泛化的 `evidence_required` | `propose_plan` 提前报 `evidence_generator_missing`；`status` 列出它；不改 opset 版本 |
| 7 | 真 | oracle 位置未解决，也没有 OS 隔离 | 仍待数据组和用户拍板；接真实 LLM 前必须定 |

## 3. 本轮实现

- `src/dq_core/cli.py`：`init/status/propose/diff/approve/commit/verify`，支持 `--json`；
- `src/dq_core/ask_user.py`：宿主侧最小 `ask_user` 处理器，返回 `{"answer": ..., "approval": False}`，不接触审批 broker；
- `src/dq_core/host.py`：`ValidatedPreview` 和 `diff_view()`，diff 与审批使用同一次读取并校验的字节；
- `src/dq_core/contracts.py`：工具清单精确断言、`GENERATED_EVIDENCE_KINDS`、`declared_without_evidence_generator()`；
- `src/dq_core/worker.py`：`ask_user` 误路由专用错误；
- `src/dq_core/session.py`：`persist_run=False` 的只读 verify 会话；缺证据生成器提前失败；影响比例字段；
- `src/dq_core/table.py`：diff 摘要增加 `cells_before` / `cells_after`；
- `pyproject.toml`：`dq` 入口点；
- `tests/test_cli.py`：18 项 CLI/ask_user 测试；
- `docs/operations/cli.md`：命令、脚本格式、审批模型、威胁模型和错误码。

## 4. 与 Claude 方案的一处有意差异

Claude 建议 `approve` 和 `commit` 分成两个命令。实现时把 `approve` 做成 **确认后在当前进程内审批并提交**，没有把 token 写到磁盘或环境变量。

原因：CLI 进程结束后 token 无处存放；明文落盘会比“批准后立即提交”更危险。库层面仍保留 `HostControl.approve()` 与 `session.commit_plan(token)` 的分离，已有 token 重放、过期和跨预览测试；CLI 只是不把 token 暴露给用户或日志。

`commit` 仍然存在，用于不需要审批的提案；需要审批时明确报 `approval_required`。

## 5. 仍然不能宣称

- Pi 已接入或 Pi 工具面已锁住；
- CLI 能防同用户恶意进程；
- Agent 无法读取 oracle；
- `auto` 可用；
- `convert_unit`、`handle_outliers` 可用；
- 200/2000 阈值已经实验校准；
- 桌面端或跨进程待审批队列已经存在。

## 6. 下一步

1. 用户拍板便携 Node 的位置（项目内 `.tools/` 还是允许项目外）；
2. 装 Node 后先做 Pi 工具白名单负向测试：抓真实请求，断言恰好 6 个领域工具 + `ask_user`；伪造 bash/read/write/web tool call，断言拒绝且无副作用；在数据目录放 `.pi/`、extensions、`AGENTS.md`、skills，断言不加载；
3. 再做 Pi 审批 UI 和结构化 `ask_user`；
4. 最后做 OS 隔离、阈值实验和 `auto` 红队评测；
5. oracle 位置必须在真实 LLM 跑实验前定下来。
