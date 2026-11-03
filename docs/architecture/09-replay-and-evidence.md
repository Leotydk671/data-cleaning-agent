# 回放与证据标注

> 状态：2026-11-03 已实现最小回放器和审批卡证据标注。回放报告现在区分 `verified` 与 `unverified`：没有真正比较的步骤不会被写成“成功”。本文只描述当前代码事实；未实现的部分明确标为边界。

## 1. 为什么需要回放

真实模型的一次运行会留下三样东西：

- 模型说过什么（`assistant.message`）；
- 模型调用了什么工具、参数是什么（`tool.start` / `tool.call`）；
- 工具实际返回了什么、有没有失败（`tool.end` / `tool.result`）。

如果没有回放，排查问题只能重新调用模型：慢、贵、不可重复，而且下一次模型可能走完全不同的路线。回放把“模型决策”和“工具执行”拆开：模型决策留在记录里，工具执行可以离线重跑。

回放的目标不是“证明模型当时想得对”，而是回答一个更窄的问题：**在同样的工作区起点上，记录里的工具调用能不能复现出同样的工具结果和同一个提案？**

## 2. 回放不是什么

- **不调用模型**：没有 API key、没有 Pi、没有提示词。
- **不读取 stdin**：`ask_user` 的答案来自记录中的 `question.*` 事件，不会停在终端等人输入。
- **不审批、不提交**：`propose_plan` 只重放到“预览已生成”；遇到记录里的 `approval.commit` 就停止。
- **不是评测**：回放成功只说明工具轨迹可复现，不说明清洗结果语义正确。
- **不是 oracle**：回放不读取 `test` 标签，也不计算准确率。

最后一条尤其重要：回放器没有任何“正确答案”入口，它只比较记录和重跑结果。

## 3. 审计日志里的关键事件

CLI 的审计日志位于：

```text
<workspace>/.state/agent-cli/<run_id>.jsonl
```

一行一个 JSON 对象，按 `sequence` 递增。回放器只依赖下面这些事件；其他事件（模型文本、UI 操作）会被忽略。

| 事件 | 关键字段 | 回放用途 |
| :--- | :--- | :--- |
| `session.start` | `workspace`、`mode`、`model`、`head`、`prompt_sha256`、`tool_contract_sha256` | 核对工作区起点；`head` 是本轮开始时的 HEAD；两个哈希用于确认本轮用的提示词和模型可见工具契约没有漂移 |
| `tool.start` | `tool`、`tool_call_id`、`args`、`args_sha256`、`args_truncated` | 重放的工具和参数 |
| `tool.call` | `tool_call_id`、`args_sha256` | 参数哈希的第二次核对（新日志才有） |
| `tool.end` | `tool_call_id`、`isError`、`result` | 记录的成功/失败和模型侧观察 |
| `tool.result` | `tool_call_id`、`ok`、`result_sha256` | 后端结果的哈希（新日志才有） |
| `tool.result`（失败） | `tool_call_id`、`ok: false`、`error_code` | 回放时要求错误码一致；旧日志没有 `error_code` 则标为未验证 |
| `question.asked` | `question_id`、`tool_call_id`、`kind`、`options`、`default` | 结构化澄清请求 |
| `question.answered` | `question_id`、`choice_index`、`choice_label`、`answer` | 用户选择 |
| `question.defaulted` | `question_id`、`default` | 非阻塞问题的保守回退 |
| `question.free_text` | `question_id`、`text` | 用户自由输入 |
| `approval.commit` | `proposalId`、`decision` | 回放的停止点 |
| `approval_view_shown` | `proposalId`、`previewHash` | 新日志记录人实际看到的完整预览哈希；回放用它核对 `preview_hash` |
| `host.revert` | `target` | 回放的停止点（回放不能替人回滚） |

### 3.1 参数为什么要存哈希

`tool.start.args` 是给人看的 JSON 字符串，默认最多 40,000 字符。超过上限会追加：

```text
... [ clipped ]
```

同时记录 `args_sha256 = sha256(JSON.stringify(原始参数))` 和 `args_truncated`。回放时：

- 没截断：解析 `args`，重新计算哈希，与 `args_sha256` 比较；不一致就失败。
- 截断：默认直接失败（`replay_args_truncated`），因为“半个参数”不能安全执行。
- 显式传 `--allow-truncated-args`：去掉截断标记后尝试解析；仍然解析不了就失败。这个开关只对“截断点恰好落在完整 JSON 后面”的少数情况有用，不是绕过检查。

### 3.2 `tool_call_id` 为什么必须补

旧日志只有工具名，没有调用 id。两个同名工具并发时，`tool.start` 和 `tool.end` 只能靠顺序猜，可能配错。新日志给 `tool.start` / `tool.end` 都写入 Pi 提供的 `tool_call_id`，回放按 id 精确配对。

旧日志仍可回放：回放器按“工具名 + 出现顺序”配对，并在报告里标为 legacy。这个兼容路径只用于历史记录；新记录应始终带 id。

## 4. 回放算法

### 4.1 起点检查

1. 读取 JSONL，要求 `sequence` 严格递增。
2. 找到 `session.start`。如果它记录了 `head`，要求当前工作区 HEAD 与它一致，否则 `replay_workspace_head_mismatch`。
3. 旧日志没有 `head` 时不强行检查，只在报告里写 warning；此时“工作区是不是同一起点”由调用者负责。

### 4.2 配对

1. 先按 `tool_call_id` 精确配对 `tool.start` 和 `tool.end`。
2. 没有 id 的旧记录按工具名和顺序配对。
3. 任何未配对的 start/end 都失败；回放不接受“缺一半”的轨迹。
4. `tool.call` / `tool.result` 同样先按 id、再按工具名匹配。旧日志没有这些事件时，回放只用 `tool.start` / `tool.end`。

### 4.3 重放每个工具

- `inspect` / `profile` / `detect` / `verify`：直接调用 `dq_core` 的同一个工具。
- `ask_user`：不执行终端交互，从 `question.*` 重建当时的答案：
  - `question.answered` → `source: "user"`；
  - `question.defaulted` → `source: "default"`，答案用 `DEFAULT_LABEL`；
  - `question.free_text` → `source: "free_text"`。
- `propose_plan`：调用 Python 生成提案，但**不调用** `approveAndCommit`。

### 4.4 比较什么

回放不是“跑一遍看看”，而是逐项比较：

- **参数**：解析后的参数哈希必须等于记录里的 `args_sha256`。
- **结果**：对非 `propose_plan` 工具，重放结果与 `tool.end.result.structuredContent` 深度比较；如果新日志有 `tool.result.result_sha256`，再比较一次哈希。
- **提问**：重建的 `AskUserResult` 必须与记录一致。
- **提案**：`proposal_id` 必须完全一致；如果记录里有 `approval_view_shown.previewHash` 或 `approval.decision.previewHash`，还必须比较完整 `preview_hash`。再比较风险等级、`needs_approval`、`dataset_id`、`base_version`，以及记录和重放都存在的 `impact` 字段。`model_view` 的展示文案和字段集合可能随版本变化，因此不做整对象比较。

每一步在报告里还有 `verified` 和 `unverified_reasons`。当前会把下面这些情况标为未验证，而不是假装成功：

- 旧式 `ask_user` 只使用记录里的旧观察，没有重新执行提问（`legacy_ask_user`）；
- 参数是从截断记录里勉强解析出来的（`args_truncated`）；
- 记录里有失败但旧日志没有 `error_code`，只能确认“也失败了”；新日志会记录并比较 `error_code`；
- `propose_plan` 的记录里找不到可核对的完整 `preview_hash`（`proposal_preview_hash_missing`）。

如果记录里的结果既不可解析、又没有 `tool.result.result_sha256`，回放直接报 `replay_result_unverifiable`，不再返回成功。只要存在未验证步骤，CLI 默认退出码为 3；必须显式加 `--allow-unverified` 才按可接受结果处理。

`proposal_id` 是 `prop_ + preview_hash[:24]`，由预览内容决定。它一致，说明重放得到的预览与记录是同一份，这是回放最核心的断言。

### 4.5 停止点

遇到第一个 `approval.commit` 或 `host.revert` 就停止，不再重放它后面的工具调用。原因：

- `approval.commit` 代表记录里的人类已经批准过一次提交。回放如果自动提交，就等于伪造了一次人类批准。
- `host.revert` 是宿主的人类命令。回放替人回滚同样越界。
- 提交后 HEAD 会变化，后续工具调用依赖新 HEAD；不回放提交就无法忠实重放后续轨迹。

因此，一个含提交的运行只能回放到“第一个提交之前”。报告会明确写：

```text
停止: 记录中的 approval.commit（序号 24）；未审批、未提交。
```

### 4.6 结束检查

回放前后各读一次 `workspaceStatus()`。只要 HEAD 变了就失败（`replay_mutated_head`）。读工具可能写证据文件、提案可能写预览目录，但这些都不应该改变 HEAD。

## 5. 证据标注

审批卡片现在给每个步骤一个证据状态。它只负责**解释**，不改变原有的 fail-closed 检查。

| 状态 | 默认卡片标记 | 含义 |
| :--- | :--- | :--- |
| `required_present` | 已附 | 该算子要求证据，计划已引用并通过内核校验；**不代表证据内容支持这个结论** |
| `required_missing` | 缺失! | 该算子要求证据，但计划没引用；正常流程应在提交前拒绝 |
| `not_required` | 无需 | 确定性变换，不要求外部证据，例如 `normalize_text`、`cast_type` |
| `no_independent_evidence` | 人工 | 人工指定值，例如 `set_cell`、`fill_constant`；没有可引用的分析证据，必须由人判断 |
| `unknown` | ? | 旧版卡片没有这个字段；只用于兼容显示 |

状态来自 `dq_core/contracts.py` 的 `OPS[op].evidence_kinds`，不是模型自报。真正的拒绝仍由 `run_plan` 和 `_evidence()` 完成：

- 声明了 `evidence_kinds` 但缺证据 → `evidence_required`；
- 引用不存在的证据 id → `evidence_not_found`；
- 证据内容与 id 不匹配 → `evidence_corrupt`。

卡片显示“已附”不等于证据一定支持这个操作；它只表示“计划引用了证据，且引用通过了内核校验”。证据内容是否足以支撑语义判断，仍由人和 `flags` / 风险说明负责。

### 5.1 文案可配置

卡片标记和 `s <n>` 里的解释都可以覆盖，不需要改代码：

- 默认读取 `<agent-dir>/approval-labels.json`（通常是 `agent/.pi-agent/approval-labels.json`）；文件不存在时使用内置文案。
- 也可以用 `--labels <path>` 显式指定；此时文件不存在或格式不对会直接启动失败。
- 格式见 `agent/approval-labels.example.json`。允许只覆盖部分状态，其余沿用默认值。
- 未知状态键、空 `marker` / `description` 会被拒绝，避免拼写错误静默回退。
- `description` 支持 `{kinds}` 和 `{ids}` 占位符；空列表会显示 `未知类型` / `<none>`。

这只是展示层配置：状态码、证据校验和审批流程都不受影响。`session.start.approval_labels` 记录本轮使用的是默认文案还是哪个配置文件，便于回放时解释卡片差异。

## 6. 当前边界

- 只支持 CLI 审计日志；桌面端还没有独立轨迹格式。
- 旧日志的 `ask_user` 没有结构化问题字段，回放使用记录里的旧观察，不重新执行提问。
- 含提交的运行只回放到第一个提交；提交后的工具调用不在回放范围内。
- 回放比较的是工具轨迹，不是清洗质量；它不会告诉你“这个计划在语义上是不是对的”。
- 回放器不读取 oracle，也不产生准确率。

## 7. 相关文件

- `agent/src/replay.ts`：读取、配对、重放、比较。
- `agent/src/replay-cli.ts`：命令行入口。
- `agent/src/audit-format.ts`：参数截断、哈希和显示格式。
- `src/dq_core/approval_view.py`：证据状态分类。
- `agent/src/approval-render.ts`：卡片上的证据标记和逐步解释。
- `tests/fixtures/dev-smoke.csv`：开发冒烟夹具，不是 benchmark。
