# `dq` CLI：怎么跑、怎么审批、边界是什么

状态：2026-10-31 已实现最小文本 CLI；Pi 和桌面端尚未接入。

## 1. 入口

开发期直接运行模块：

```powershell
python -m dq_core.cli --workspace .dq status
```

安装项目后会得到 `dq` 命令：

```powershell
pip install -e .
dq --workspace .dq status
```

默认工作区是 `.dq`。命令同时支持人类可读输出和 `--json`。

## 2. 命令

| 命令 | 作用 | 是否改 HEAD |
| :--- | :--- | :--- |
| `init --csv <path>` | 从 CSV 建立工作区、base 版本和 `INIT` 事件 | 否 |
| `status` | 显示 HEAD、版本、事件数、提案和缺少证据生成器的算子 | 否 |
| `propose --script <file> --mode guarded` | 按脚本执行只读工具和 `propose_plan`，生成预览 | 否 |
| `diff <proposal_id>` | 展示经过宿主重新校验的预览、风险、影响和变更清单 | 否 |
| `approve <proposal_id>` | 人类确认预览哈希前缀后，审批并提交 | 是 |
| `commit <proposal_id>` | 提交不需要审批的提案 | 是 |
| `verify [--version v_...] [--assertions file]` | 读断言并校验事件链 | 否 |

本轮没有 CLI 级 `revert`、`publish` 或 `auto`。

> `--mode` 的两个值字面直觉与行为相反：`review` 是最严的逐提案审批档，`guarded` 是较松的风险分级档。权威定义见 [`concepts/02-canonical-terms.md`](../concepts/02-canonical-terms.md) 第 1 节；不要按字面猜。

## 3. 脚本格式

脚本是给测试和 mock 模型用的固定工具调用序列。它必须走 worker 的 JSON 路径，不能直接调用 Python 函数。

```json
{
  "format": 1,
  "base": "v_0123456789ab",
  "requests": [
    {"tool": "inspect", "args": {"columns": null, "limit": 5}},
    {"tool": "propose_plan", "args": {"plan": {"plan_version": 1, "base_version": "v_0123456789ab", "steps": [], "cannot_express": null, "uncertain": null}}}
  ]
}
```

规则：

- `format` 必须是 `1`；
- `base` 必须等于当前 HEAD，否则报 `stale_script`；
- 只允许 `inspect`、`profile`、`detect`、`propose_plan`、`verify`；
- `commit_plan`、`ask_user`、`bash`、`read`、`write` 和审批字段全部拒绝；
- 未知顶层字段和未知请求字段全部拒绝。

## 4. 审批模型

`approve` 的流程是：

1. 宿主从预览字节重算哈希和摘要；
2. 在终端显示风险、影响、完整变更清单和 `preview_hash`；
3. 要求输入哈希前 6 位；
4. 在当前进程内审批并提交，token 不写入磁盘、stdout 或事件日志。

`approve` 只接受交互式 TTY；没有 `--yes`、环境变量开关或管道输入绕过。非 TTY 报 `tty_required`，哈希不匹配报 `confirmation_mismatch`。

如果提案不需要审批，`approve` 报 `approval_not_needed`，应改用 `commit`。如果提案需要审批，`commit` 报 `approval_required`，不会自动批准。

## 5. 威胁模型

CLI 审批能保证：

- 人看到的预览字节就是被提交的字节；
- 审批后预览被换掉会被拒绝；
- 陈旧脚本不会基于旧 HEAD 执行；
- 模型脚本不能夹带宿主工具或审批 token；
- `ask_user` 的回答不会变成审批。

CLI 审批不能保证：

- 防同用户恶意进程：对方可以同时改预览、提案和哈希；
- 防读取 `oracle/`：没有 OS 隔离；
- 防模型社会工程：模型仍可能用 `ask_user` 诱导用户输入“yes”，但这个回答不产生审批；真正的批准必须走独立的 `approve` 命令并输入哈希前缀。

因此文档和汇报中不要使用“防篡改”“Agent 无法自批”“CLI 已经安全隔离”这类表述。

## 6. 常见错误

| 错误码 | 含义 | 处理 |
| :--- | :--- | :--- |
| `stale_script` | 脚本 base 与当前 HEAD 不一致 | 重新生成脚本 |
| `host_tool_not_allowed` | 脚本里出现 `ask_user` | 宿主处理，不写进模型脚本 |
| `script_tool_not_allowed` | 脚本里出现 `commit_plan` | 用 `approve` 或 `commit` |
| `tty_required` | 审批不在终端里运行 | 在交互式终端重跑 |
| `confirmation_mismatch` | 预览哈希前缀输错 | 重新 `diff` 后再 `approve` |
| `approval_required` | 对需要审批的提案直接 `commit` | 改用 `approve` |
| `preview_incomplete` | 预览缺文件、哈希不符或内容被换 | 重新生成提案 |
| `evidence_generator_missing` | 算子缺证据生成器，例如 `convert_unit` | 当前不可用，不要重试 |
