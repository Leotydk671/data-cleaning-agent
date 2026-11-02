# approval_view v1：给人类看的审批数据契约

> 状态：2026-11-02 实现并接入 CLI。权威实现是 `src/dq_core/approval_view.py`；终端渲染与命令状态机在 `agent/src/approval-render.ts`。
>
> 这份 view 只解决“怎样把内核已经算好的审批信息稳定、清楚地交给人类看”。它不计算风险，不决定能否提交，也不是安全凭证。

## 1. 为什么需要它

`propose_plan` 原本返回 `approval_summary`。那是给机器和审计用的结构，一次真实提案约 10K 字符；终端直接打印会变成一大坨 JSON，人很难判断“到底改了什么、风险在哪里、按什么确认”。

`approval_view` 把同一份提案整理成短卡片所需的数据：

- **Python 内核**负责从 proposal、step 统计和已校验 diff 中搬运事实；
- **Node CLI**负责终端宽度、转义、排版和按键状态机；
- 将来桌面端可以复用同一份 view，但 v1 不包含布局 DSL、组件树、主题或 i18n。

**术语**

- **proposal（提案）**：一次尚未提交的修改计划及其实体预览。它有 `preview_hash`。
- **preview_hash**：把提案、预览后的整张表、diff、步骤统计、风险、影响等一起哈希得到的 64 位十六进制摘要。它绑定“用户看到的预览”和“将要提交的内容”。
- **纯函数**：同样输入永远得到同样输出，不读文件、不写文件、不产生副作用。`build_approval_view()` 是纯函数。
- **降级/回退（fallback）**：view 缺失、版本未知或与返回体不一致时，CLI 不假装看懂了新格式，而是打印原始摘要并回到旧的哈希前缀确认流程。

## 2. 安全不变量

1. **view 不重算风险。** `risk.level` 直接复制 proposal 的 `risk`；`risk.reasons` 和 `warnings` 只从 proposal 的 `flags` 映射。重新跑风险会形成第二真相源。
2. **批准绑定完整 `preview_hash`。** CLI 的 6 位前缀只证明“人类看过这张卡片”。真正调用 `approveAndCommit()` 时传完整 64 位哈希；Python 重新校验提案状态、预览产物、源数据和基础版本。
3. **view 不写进 proposal JSON。** 它可以由 proposal + run_id 重算；写进去会形成重复真相源。
4. **view 没有 `view_hash`。** v1 不保存它，因为不写入审批记录时它不增加真实安全性。
5. **view 没有 `requires_ack`。** 哈希前缀已经要求用户主动确认；只显示却不拦截的 ack 会制造虚假安全感。
6. **Python 不做终端转义。** Python 只截断文本；ANSI/OSC、C0/C1、换行、回车、双向控制符、零宽字符和宽度计算全部在 Node 做。
7. **导出 diff 是宿主动作。** `export_preview_diff` 不在模型工具清单里，必须带完整 `preview_hash`，由 Python 校验后写文件。
8. **模型只拿精简视图。** Python 另生成白名单 `model_view`；Node 在返回给模型前丢弃 `approval_summary`、`approval_view`、`step_summary`、`diff_summary`、`flags` 和 `impact` 详情，只保留 `model_view` 与 `host_action`。审批卡片和逐步 diff 属于宿主侧。

## 3. 字段

```json
{
  "schema_version": 1,
  "proposal_id": "prop_...",
  "preview_hash": "<64 位>",
  "proposal_summary_sha256": "<64 位>",
  "target": {
    "kind": "workspace_dataset",
    "dataset_id": "ds_...",
    "base_version": "v_...",
    "writes_to": "workspace_head"
  },
  "risk": {
    "level": "R3",
    "reasons": [{"code": "...", "message": "...", "step_id": "..."}],
    "reasons_omitted": 0
  },
  "impact": {
    "rows_before": 5,
    "rows_after": 5,
    "columns_before": 6,
    "columns_after": 6,
    "cells_before": 30,
    "changed_cells": 7,
    "removed_rows": 0,
    "added_rows": 0,
    "removed_columns": [],
    "removed_columns_omitted": 0,
    "added_columns": [],
    "added_columns_omitted": 0,
    "changed_cells_by_column": [{"column": "status", "count": 3}],
    "changed_cells_by_column_omitted": 0
  },
  "steps": [{
    "step_id": "normalize_status",
    "column": "status",
    "op": "normalize_text",
    "summary": "去首尾空格 + 转小写",
    "changed_cells": 3,
    "evidence_ids": []
  }],
  "steps_omitted": 0,
  "changes": {
    "shown": [{
      "step_id": "normalize_status",
      "row_id": 2,
      "column": "status",
      "before": {"type": "string", "text": " Active ", "trunc": false},
      "after": {"type": "string", "text": "active", "trunc": false}
    }],
    "omitted": 6
  },
  "warnings": [{"code": "...", "message": "...", "step_id": "..."}],
  "warnings_omitted": 0,
  "diff_ref": {"kind": "run_preview", "run_id": "run_..."}
}
```

### 3.1 两个摘要不要混

- `preview_hash`：审批绑定的安全摘要。后端校验它。
- `proposal_summary_sha256`：view 生成时对 `HostApprovalBroker.summary(proposal)` 计算的摘要，用来证明“用户看到的 view 对应哪份机器摘要”。它不替代 `preview_hash`。
- 审批记录另有 `approval_summary_sha256`，它还可能包含已校验的预览产物哈希。因此不要把后两者当成同一个值。

### 3.2 `changes` 的采样口径

`changes.shown` 是**逐步变更事件**，不是最终 diff 的前 N 条：

- 每个步骤的 `before` 是该步骤执行前的值；
- 同一单元格被多步修改时可能出现多次；
- 各步骤 `changed_cells` 之和 **不等于** 最终 `impact.changed_cells`；
- 采样按 `(row_id, column)` 稳定排序；
- 第一轮尽量让每个有改动的步骤至少出现 1 条；
- 总数最多 7 条，超过部分记入 `changes.omitted`；
- 有改动的步骤超过 7 个时，只展示前 7 个步骤各 1 条。

值使用带类型的对象：

```json
{"type": "null", "text": null, "trunc": false}
{"type": "string", "text": "", "trunc": false}
{"type": "number", "text": "42", "trunc": false}
{"type": "bool", "text": "true", "trunc": false}
{"type": "datetime", "text": "2026-11-02T00:00:00", "trunc": false}
```

这样 `null`、空串和字符串 `"null"` 不会混在一起。Python 最多保留 200 个码点，超出时 `trunc=true`；不做终端转义。

### 3.3 模型视图 `model_view`

审批卡片是给**人**看的；模型只需要知道自己提议了什么、风险多大、用户批没批。把完整卡片塞回模型上下文，既浪费上下文，又会让模型和审批人各自维护一份“事实”。

所以 Python 在同一个纯函数流程里再生成一份白名单视图：

```json
{
  "schema_version": 1,
  "proposal_id": "prop_...",
  "needs_approval": true,
  "risk": {"level": "R3", "reason_codes": ["text_normalization_merges_values"], "reasons_omitted": 0},
  "summary": "R3 · 3 步 · 修改 7/30 个单元格 · 1 个标记",
  "card_sha12": "aefbcef55a37",
  "target": {"dataset_id": "ds_...", "base_version": "v_..."},
  "impact": {"rows_before": 5, "rows_after": 5, "columns_before": 6, "columns_after": 6, "cells_before": 30, "changed_cells": 7, "removed_rows": 0, "added_rows": 0, "removed_column_count": 0, "added_column_count": 0},
  "flag_codes": ["text_normalization_merges_values"],
  "flag_count": 1,
  "flags_omitted": 0,
  "steps_total": 3
}
```

口径：

- `summary` 由内核按计数拼出，不让模型自述，避免“模型复述的审批摘要”变成第二真相源；
- `card_sha12` 是 `proposal_summary_sha256` 的前 12 位；卡片底部也打印同一前缀，供人和模型对账。它只是核对标记，不是批准凭证；
- `reason_codes` / `flag_codes` 只保留稳定代码（`^[a-z][a-z0-9_]{0,63}$`），不含自由文本；
- `flag_count` 是卡片上的标记行总数（含 `warnings_omitted`），`flags_omitted` 是未列进 `flag_codes` 的数量；
- 计数缺失时输出 `null`，风险等级非法时输出 `UNKNOWN`；绝不把未知值伪装成 0 或 R0；
- 不包含 `preview_hash`、完整 diff、逐步变更样本或审批摘要；
- Node 侧用 `agent/src/model-view.ts` **按白名单重建**，不直接透传 Python 对象；未知键被丢弃，字符串统一转义，代码、ID、计数和数组长度都校验；
- 校验发生在展示卡片和提交**之前**：`model_view` 存在但非法，或与顶层 `proposal_id` / `needs_approval` / `risk` / `proposal_summary_sha256` 前缀 / `dataset_id` / `base_version` 任一不一致时，失败关闭，尚未提交；
- `dataset_id` 和 `base_version` 经过统一转义并限制 120 字符，不强制 ASCII；`proposal_id`、代码和 `card_sha12` 仍使用严格字符集；
- `model_view` 整体缺失时允许退化成只有 `proposal_id`、风险等级和一句话摘要的最小观察，并写审计；**不会**把原始返回体重新交给模型。

**模型能不能查卡片细节？** 当前不能。用户问“卡片第二条写了什么”时，模型应说明审批卡片只在宿主侧，并请用户用 `s 1`、`r` 或 `d` 查看，而不是猜。风险代码只是稳定标识；模型不应把代码自行扩写成确定结论，需要解释时请用户按 `r` 查看卡片上的完整说明。以后如果需要，可以加一个只读、限次的 `get_proposal_card` 宿主动作；v1 不做，避免模型反复拉取大卡片。

## 4. CLI 状态机

默认显示短卡片。可输入：

| 输入 | 行为 | 是否消耗重试次数 |
| :--- | :--- | :--- |
| `preview_hash` 前 6 位（大小写不敏感） | 批准 | 不适用 |
| `n` / `reject` / `q` | 明确拒绝 | 否 |
| `d` | 调 Python 导出已校验 diff，打印路径和 `notepad` 提示，不自动打开 | 否 |
| `s 1` | 查看第 1 步详情；`s 2` 看第 2 步，以此类推 | 否 |
| `r` | 查看全部风险说明 | 否 |
| `h` | 查看完整 `preview_hash` | 否 |
| `?` | 帮助 | 否 |
| 空行、`y`、`yes`、`ok`、`好`、`approve` 等未知词 | 提示但绝不批准 | 否 |
| 6 位十六进制但不匹配，或纯十六进制但长度不对 | 提示错误 | 是，最多 3 次 |
| 第 3 次错误 | 自动拒绝 | — |
| EOF / Ctrl-C | 取消审批，数据不变 | — |
| 非 TTY | 只显示卡片，不进入交互批准 | — |

CLI 审计事件包括：

- `approval_view_shown`：记录 `proposal_summary_sha256` 和 schema 版本；
- `approval_view_fallback`：view 缺失、未知版本或与返回体不一致；
- `approval_prefix_ok` / `approval_prefix_mismatch` / `approval_rejected`；
- `diff_exported` / `diff_export_failed`；
- `view_section_shown`；
- 最终仍有 `approval.decision`。

## 5. `d` 导出什么

桥接 kind 是 `host_export_preview_diff`，payload 为：

```json
{"proposal_id": "prop_...", "expected_preview_hash": "<64 位>"}
```

Python 先走与审批相同的 `_validated_preview()`，核对预览产物和完整哈希，然后写：

```text
<workspace>/.state/previews/preview-<proposal_id>-<hash 前 12 位>.diff.txt
```

文件是 UTF-8 无 BOM 文本。头部记录 proposal id 和 preview hash；每条记录用 JSON 引号包住值，避免控制字符改变文件结构。返回 `{ok, path, preview_hash, file_sha256, bytes, lines}`。

CLI **只打印路径**，不启动 pager。Windows 首发的保守做法是提示用户运行 `notepad "<path>"`，避免 `more` 对 UTF-8 和宽字符的不稳定行为。

## 6. 回退规则

以下情况进入 fallback：

- `approval_view` 缺失；
- `schema_version` 不是 1；
- 结构校验失败；
- view 的 `proposal_id` 或 `preview_hash` 与返回体顶层不一致。

fallback 不会偷偷批准：它打印原始摘要，要求输入 `preview_hash` 前 6 位，仍然最多 3 次错误，仍由 Python 校验完整哈希。

## 7. 测试覆盖

Python（`tests/test_approval_view.py`）：

- 风险等级原样复制、原因只来自 flags；
- 没有 `requires_ack`、`confirmation`、`view_hash`；
- 3 步轮询采样、10 步只取前 7、omitted 计数；
- `null` / 空串 / 200–201 码点边界；
- `propose_plan` 返回 view 和 `model_view`，但 proposal 文件不含 view；
- `model_view` 是白名单，体积远小于 `approval_summary` + `approval_view`，且不含完整 diff；
- `proposal_summary_sha256` 与机器摘要一致；
- 导出完整哈希校验、模型不可调用；
- 摘要哈希不一致时 `approval_view_stale`。

Node（`agent/test/approval-render.test.ts` + `agent/test/cli.test.ts`）：

- 80/120 列宽度与 CJK；
- ANSI/OSC/C1/回车/退格/换行/双向控制符/零宽字符；
- 所有字段都转义；
- `y` 不算批准；
- 2 次错误后正确前缀可批准；
- 3 次错误不提交；
- 命令不消耗重试次数；
- `d` 只打印路径；
- 完整 64 位哈希交给后端。