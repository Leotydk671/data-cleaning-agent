# dq.bridge.v0 协议

> 状态：2026-11-01 定稿，2026-11-02 按方案 A 修订（模型只能提议，不能提交），并加入只读的宿主动作 `host_export_preview_diff`。已由 Python 与 TypeScript 两侧的实现与测试共同验证。
> 权威实现：`src/dq_core/bridge.py`（Python 侧）、`agent/src/python-bridge.ts`（TypeScript 侧）。

## 这个协议解决什么问题

智能体的“大脑”和“安全层”用了两种语言：

- **Node/Pi 宿主**：跑对话循环、调用模型、收发工具调用。它不懂数据，也不该懂。
- **Python `dq_core`**：真正执行数据操作、算预览、管版本、做审批。

协议就是这两者之间唯一的一根管子。它定义：宿主怎么喊、Python 怎么答、出错怎么报、以后怎么改。

**术语**

- **信封（envelope）**：把真正的内容（payload）包在外面的一层固定字段。可以理解为寄快递：信封上的收件人、运单号是固定的，箱子里装什么由业务决定。
- **请求（request）/ 响应（response）**：一次“问”和一次“答”。
- **A-lite 桥接**：不常驻 Python 服务，每次工具调用临时起一个 Python 进程，办完就退出。

## 三个角色

| 角色 | 是谁 | 负责 |
| :--- | :--- | :--- |
| 宿主 host | `agent/src/host.ts` + `python-bridge.ts` | 起进程、传 JSON、校验回包、把错误变成工具失败 |
| 桥 bridge | `dq_core/bridge.py` | 解析信封、选路径、把结果或错误包回去 |
| 核心 core | `dq_core/session.py` 等 | 真正的数据操作与安全规则 |

桥不做业务判断。它只做三件事：校验信封、分派、包装结果。

## 进程模型

一次调用 = 一个进程。

1. 宿主 `spawn` 一个 Python 进程，参数固定：

   ```
   python -m dq_core.bridge --workspace <工作区绝对路径> --mode review|guarded [--allow-host-actions]
   ```

   > 模式名提醒：`review` 是最严档，`guarded` 是较松档；权威定义见 [`../../docs/concepts/02-canonical-terms.md`](../../docs/concepts/02-canonical-terms.md) 第 1 节。

2. 宿主把**一个** JSON 对象写进它的 stdin，然后关闭 stdin。
3. Python 处理完，把**一个** JSON 对象写进 stdout，然后退出。
4. 宿主读取 stdout、等待进程退出。

**硬性约定**

| 约定 | 含义 | 违反时 |
| :--- | :--- | :--- |
| stdin 恰好一个 JSON 对象 | 不是 JSON 数组，不是 NDJSON | `invalid_json` |
| stdout 恰好一行 JSON | 多一行就说明有别的东西在打印 | 宿主报 `bridge_bad_output` |
| stdout 必须是 UTF-8 | 中文列名、中文值必须原样通过 | 乱码即视为坏包 |
| 退出码 0 | “桥跑完了”，不代表成功 | — |
| 退出码 1 | “桥自己崩了”，stdout 里仍会有错误信封 | 宿主优先读 stdout |
| 退出码其它 | 异常终止（被信号杀掉等） | 宿主报 `bridge_bad_output` |

**关键一点：成功与否看信封里的 `ok`，不看退出码。** 因为业务失败（比如列名不存在）是正常结果的一部分，不该用“进程崩溃”来表达。

## 请求信封

```json
{
  "bridge_version": "dq.bridge.v0",
  "request_id": "req_a1b2c3_1",
  "kind": "tool",
  "run_id": "run_20261101123456_9f3ac1",
  "timeout_ms": 120000,
  "payload": { }
}
```

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `bridge_version` | string | 是 | 必须严格等于 `dq.bridge.v0`；不匹配直接拒绝 |
| `request_id` | string | 是 | 本次调用编号，1–128 字符；响应必须原样带回 |
| `kind` | string | 是 | `tool`、`host_approve_commit`、`host_export_preview_diff`、`host_revert` 或 `host_status`；后四者都要求 `--allow-host-actions` |
| `run_id` | string | 是 | 形如 `run_<字母数字下划线短横>`，≤64 字符的 id 部分 |
| `timeout_ms` | int | 否 | 宿主给这次调用留的毫秒数。**桥目前不自己计时**，到点由宿主杀进程；带上它是给将来留的 |
| `trace_id` | string | 否 | 预留：将来把一次对话里所有调用串起来 |
| `payload` | object | 是 | 真正的业务内容，形状由 `kind` 决定 |

**为什么 `run_id` 必填且必须稳定**：提案（proposal）是按 run 目录存放的：

```
<workspace>/runs/<run_id>/proposals/<proposal_id>.json
```

宿主提交路径（`kind = host_approve_commit`）只在自己这个 run 目录里找提案。宿主如果每次调用换一个 `run_id`，上一步生成的提案在下一步就找不到了。所以 `run_id` 由 `PythonBridge` 在构造时生成一次，整场对话复用。

## 响应信封

成功：

```json
{ "bridge_version": "dq.bridge.v0", "request_id": "req_a1b2c3_1", "ok": true, "result": { } }
```

失败：

```json
{
  "bridge_version": "dq.bridge.v0",
  "request_id": "req_a1b2c3_1",
  "ok": false,
  "error": { "code": "missing_column", "message": "inspect requested an unknown column", "details": {} }
}
```

| 字段 | 说明 |
| :--- | :--- |
| `bridge_version` | 回包版本，宿主校验必须与请求一致 |
| `request_id` | 原样带回；对不上说明串包了，宿主必须拒绝 |
| `ok` | 布尔值，唯一权威的成功标志 |
| `result` | 仅 `ok=true` 时存在 |
| `error` | 仅 `ok=false` 时存在，固定三字段：`code`、`message`、`details` |

`request_id` 为 `null` 只出现在一种情况：请求本身就没解析成功（比如 stdin 不是 JSON），此时无从得知编号。

## kind = tool

`payload` 是 `dq.worker.v1` 的信封：

```json
{
  "protocol_version": "dq.worker.v1",
  "request_id": "req_a1b2c3_1",
  "tool": "inspect",
  "args": { "columns": null, "limit": 5 }
}
```

- `tool` 必须是 5 个模型可见领域工具之一：`inspect`、`profile`、`detect`、`propose_plan`、`verify`。其它一律 `unknown_tool`。
- **worker 能力集 ≠ 模型可见工具集。** worker 内部仍有提交能力，但 `commit_plan` 不再作为模型工具暴露；模型侧传入会被 `unknown_tool` 拒绝。提交只能由宿主通过 `kind = host_approve_commit` 完成，审批凭据不进入模型上下文。
- `ask_user` 不属于这里：它是宿主语义，由宿主自己处理，送进来会被 `host_tool_misrouted` 拒绝。
- 内层 `request_id` **必须等于**外层，否则 `request_id_mismatch`。这是为了让两侧日志能直接对齐。

`result` 是 worker 的回包（`{ok, request_id, protocol_version, result}`）。TypeScript 侧会再拆一层，只把最里面的 `result` 交给模型，同时校验外层字段，避免“看起来像成功”的包混过去。

## kind = host_approve_commit

这是**宿主动作**，不是模型工具。只有带了 `--allow-host-actions` 的进程才会执行；否则 `host_action_not_allowed`。

`payload`：

| 字段 | 必填 | 说明 |
| :--- | :--- | :--- |
| `proposal_id` | 是 | `prop_` 开头 |
| `approver` | 否 | 默认 `user` |
| `expected_preview_hash` | 否 | 如果用户看的是某个预览，就把它带上；预览变了会被拒（`preview_changed`） |
| `expected_proposal_summary_sha256` | 否 | 用户在 `approval_view` 上看到的机器摘要哈希；不一致时报 `approval_view_stale` |

`result`：`{ proposal_id, version, already_committed, risk, impact }`。

**审批 token 绝不跨界。** 流程是：宿主喊一声“同意”，Python 进程内部生成 token、立刻用来提交、提交完立刻作废，整个过程不返回 token、不落盘、不经过 Node。这样模型即使拿到了全部工具参数，也没有任何途径伪造一次批准。

## kind = host_export_preview_diff

这是**只读宿主动作**，不是模型工具。它把已经通过 `_validated_preview()` 校验的 diff 导出成人类可读文件；不改变 HEAD，不改变版本。

`payload`：

| 字段 | 必填 | 说明 |
| :--- | :--- | :--- |
| `proposal_id` | 是 | 本次 run 里的提案 |
| `expected_preview_hash` | 是 | 完整 64 位小写十六进制哈希；不接受 6 位前缀 |

`result`：`{ ok, path, preview_hash, file_sha256, bytes, lines }`。

文件路径是 `<workspace>/.state/previews/preview-<proposal_id>-<hash 前 12 位>.diff.txt`，UTF-8 无 BOM。先写临时文件再 `os.replace`，同一哈希重复导出结果稳定。值用 JSON 引号包住，避免换行和控制字符改变文件结构。CLI 只打印路径，不启动 pager。

## kind = host_status

这是**只读宿主动作**，不是模型工具。`payload` 必须为空对象；返回 `{ workspace, dataset_id, head, versions, event_count }`。它不会创建新的 run 目录，也不会改 HEAD。

## kind = host_revert

这是**宿主动作**，不是模型工具。只有 `--allow-host-actions` 的进程才会执行；不接受任意路径，只接受版本 id。

`payload`：

| 字段 | 必填 | 说明 |
| :--- | :--- | :--- |
| `target_version` | 是 | 必须是一个存在的祖先版本；不能回滚到未来分支 |
| `reason` | 否 | 默认 `user requested`，最多 500 字符，写入事件日志 |
| `actor` | 否 | 默认 `user`；`agent` 会被 `HostControl.revert` 以 `host_required` 拒绝 |

`result`：`{ ok: true, event, version }`。它只追加一条 `HEAD_MOVED` 事件；不可变数据版本不重写、不删除。

这些宿主路径都使用 unknown-field 校验：多传字段（例如 `force`）会直接报 `unknown_field`，不会静默忽略。

## 错误码分层

| 前缀 | 来源 | 例子 | 谁的问题 |
| :--- | :--- | :--- | :--- |
| `bridge_*` | TypeScript 侧传输层 | `bridge_timeout`、`bridge_bad_output`、`bridge_bad_json`、`bridge_spawn_failed`、`bridge_aborted`、`bridge_config` | 环境/进程问题 |
| 其它 | Python 侧（`DQError`） | `missing_column`、`approval_required`、`unknown_field`、`proposal_not_found` | 业务/规则问题 |

宿主拿到错误后**必须区分**这两类：

- `bridge_*` 通常意味着“重试可能有用”或“环境坏了”，不该原样喂给模型当业务反馈。
- 领域错误码是给模型看的，模型据此决定下一步怎么做。

## 三条稳定性约束

| 约束 | 为什么 | 违反了会怎样 |
| :--- | :--- | :--- |
| `run_id` 整场对话不变 | 提案按 run 目录存 | 下一步找不到上一步的提案 |
| `--mode` 整场对话不变 | 提案记录了创建时的策略版本 | 提交时 `policy_changed` |
| 一次进程一个请求 | 没有跨调用的内存状态 | — |

第三条不是限制，而是设计：**跨调用状态全部在磁盘上，且由 `run_id` 索引**。这带来两个好处：进程崩了不会丢状态；将来换成常驻进程也不改变语义。

## 版本演进规则

版本号形如 `dq.bridge.v<major>`，目前是 `v0`。

- **只加可选字段** → 仍是 `v0`。接收方必须忽略不认识的字段？**不。** 本协议反过来：请求信封是“未知字段即报错”（`unknown_field`）。

  这条看起来不友好，但对安全层是对的：如果宿主手滑多传了 `approval_token`，我们宁可报错，也不要静默忽略——静默忽略会让人误以为生效了。

  所以“加字段”必须两侧同时发版，且属于**预发布阶段**才允许的操作。
- **删字段、改字段含义、改成功判定** → 升 `major`，即 `dq.bridge.v1`，两侧都要改。
- 回包里的 `bridge_version` 是校验项，不是提示项：不匹配就拒绝。

## 还没做、但接口留好了

| 能力 | 现状 | 将来怎么加 |
| :--- | :--- | :--- |
| 进度流 | 单次阻塞，一次性返回 | 同一根管子上改为 NDJSON：第一行仍是最终信封，中间行是 `{"type":"progress"}`。宿主侧只需在 `#invoke` 里多一个 `onProgress` 回调，公开方法签名不变 |
| 取消 | `CallOptions.signal`（AbortSignal）已支持，会杀掉整个进程树 | 已经可用 |
| 常驻进程 | 不支持 | 因为状态都在磁盘上，换常驻只影响 `#invoke` 的启动方式 |

**为什么现在不做进度流**：一次调用约 1 秒（Python 冷启动 + 读盘），做进度条收益很小，却会让“恰好一行 JSON”这条最简单的校验失效。等真出现分钟级的操作（比如超大文件的全量预览）再谈。

## 完整示例

请求（`inspect` 前两行）：

```json
{
  "bridge_version": "dq.bridge.v0",
  "request_id": "req_4f2a1c_1",
  "kind": "tool",
  "run_id": "run_20261101120000_1a2b3c4d",
  "timeout_ms": 120000,
  "payload": {
    "protocol_version": "dq.worker.v1",
    "request_id": "req_4f2a1c_1",
    "tool": "inspect",
    "args": { "columns": null, "limit": 2 }
  }
}
```

响应：

```json
{
  "bridge_version": "dq.bridge.v0",
  "request_id": "req_4f2a1c_1",
  "ok": true,
  "result": {
    "protocol_version": "dq.worker.v1",
    "request_id": "req_4f2a1c_1",
    "ok": true,
    "result": {
      "version": "v_0b9c...",
      "sample": [{ "_rid": "1", "id": "A", "note": "x" }],
      "untrusted_content": true
    }
  }
}
```

## 验证覆盖

| 侧 | 文件 | 条数 | 覆盖 |
| :--- | :--- | :--- | :--- |
| Python | `tests/test_bridge.py` | 25 | 信封校验、UTF-8、审批流、token 不外泄、策略变更被拒、跨进程 run 连续性、宿主状态/回滚、受控 diff 导出 |
| TypeScript | `agent/test/python-bridge.test.ts` | 11 | 冷启动调用、中文往返、领域错误透传、宿主状态/回滚、超时杀进程、启动失败、配置校验 |
| TypeScript | `agent/test/tools.test.ts` | 7 | 工具 schema、错误码透传、`ask_user` 留在宿主、TS 与 Python 算子表一致 |
| TypeScript | `agent/test/e2e.test.ts` | 1 | 假模型驱动一轮，模型上下文里是 `dq_core` 的真实行 |
| TypeScript | `agent/test/approval-render.test.ts` | 5 | view 解析、转义、80/120 列、重试状态机 |
| TypeScript | `agent/test/cli.test.ts` | 7 | 非 TTY、拒绝/3 次错哈希、批准提交、回滚、diff 导出 |