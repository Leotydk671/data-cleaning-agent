# Pi 能力探针

> 状态：2026-11-02 复核。Pi 1.4.0 + Node v22.23.4，Windows 10，无管理员权限。
> 目的：证明 Pi 可以被约束成“只暴露 5 个领域工具 + ask_user”的宿主，并录下真实消息形状，供协议 v0 使用。

## 结论

四条全部通过：

| 验收项 | 结果 | 证据 |
| :--- | :--- | :--- |
| 无界面启动并完成一次会话 | 通过 | `--mode json --no-session` 跑完两回合，退出码 0 |
| 内置工具真正关闭 | 通过 | 活动工具集里没有 bash/read/write/edit；`getToolDefinition("bash")` 返回 undefined |
| 运行时工具集可枚举且恰为 5+1 | 通过 | `getActiveToolNames()` 与 `getCallableToolNames()` 都恰好是 6 个 |
| 自定义工具可注册并回传 | 通过 | `tool_execution_start/end` 记录了 `inspect` 的参数与返回文本 |

补充证据：假模型的请求日志显示，Pi 发给模型的 `tools` 数组恰好是这 6 个名字，没有任何内置工具，也没有 `commit_plan`。

## 环境

| 项 | 值 |
| :--- | :--- |
| Node | v22.23.4（官方 win-x64 zip） |
| Node zip SHA256 | `cbc74b5e0982c9dbb41525fd8fb5dcd32fbee237863f7829072f4639a1ce5f20` |
| npm | 10.9.9（随 Node 自带） |
| Pi | `@earendil-works/pi-coding-agent@1.4.0`（精确版本，无 `^`） |
| 安装位置 | `.tools/node/`、`agent/node_modules/`，均被 `.gitignore` 排除 |

旧包名 `@mariozechner/pi-coding-agent@0.73.1` 已被 npm 标记 deprecated，不要再使用。

## 复现步骤

```powershell
$root = (Get-Location).Path   # 在 data-quality-agent 根目录执行
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
$env:PI_CODING_AGENT_DIR = "$root\agent\.pi-agent"

# 1) 静态探针：只建会话，不发模型请求
Set-Location "$root\agent"
node .\probe\probe.mjs

# 2) 动态探针：本地假模型 + 真实工具循环
Start-Process node -ArgumentList ".\probe\mock-server.mjs" -WindowStyle Hidden
node .\node_modules\@earendil-works\pi-coding-agent\dist\cli.js `
  --mode json --no-builtin-tools -e .\probe\dq-tools.ts `
  --model mock/mock-1 --no-session "probe: inspect the data" `
  1> .\probe\fixtures\events.jsonl
```

## 文件

| 文件 | 作用 |
| :--- | :--- |
| `probe.mjs` | 静态探针：创建会话、断言工具集、写 `fixtures/probe-session.json` |
| `dq-tools.ts` | 用 `pi.registerTool()` 注册 6 个占位工具，供 CLI 以扩展方式加载 |
| `mock-server.mjs` | 本地 OpenAI 兼容假模型：第一回合返回 `inspect` 工具调用，第二回合返回结束文本 |
| `fixtures/probe-session.json` | 静态探针的结构化结果 |
| `fixtures/events.jsonl` | 一次真实两回合会话的完整事件流（26 条） |
| `fixtures/mock-requests.jsonl` | 假模型收到的请求摘要，用来证明下发的工具清单 |
| `../.pi-agent/models.json` | 指向本地假模型的 provider 配置 |

## 已确认的接口

- `createAgentSession({ noTools: "all", tools: [...], customTools: [...] })` 可以把工具集压到精确白名单。
- `session.getActiveToolNames()`、`getCallableToolNames()`、`getAllTools()`、`getToolDefinition(name)` 可用于启动断言。
- CLI 对应开关：`--no-builtin-tools`、`--tools`、`--exclude-tools`、`--mode json`。
- 事件流包含 `session`、`turn_start`、`message_*`、`tool_execution_*`、`turn_end`、`agent_end`，足够做回放与审计。

## 仍未解决

- **系统提示词仍是 Pi 的默认编码助手提示**（“read files, execute commands, edit code”）。接入时必须换成 dq 领域提示，否则模型会被误导去尝试不存在的文件工具。这是下一步要改的第一件事。
- 只验证了正常注册路径；还没做对抗测试：如果扩展误注册一个叫 `bash` 的工具，启动断言能否拦住。按设计会拦住（集合不等于 6 个就拒绝启动），但需要一条测试固定它。
- 假模型只覆盖“一次工具调用 + 结束”，还没有多轮、并行工具调用、错误返回和取消。
- 协议 v0 尚未起草；本次事件流是它的输入。

## 对协议的影响

Pi 的事件形状已经可以直接录制，但它们偏“UI 事件”（`message_update` 带增量），不适合原样当传输协议。建议协议只取：会话元数据、完整消息、工具调用与结果、结束原因；增量渲染留在 Pi 内部。
## 对抗测试（2026-11-01）

结论：**Pi 不会拦截与内置工具同名的自定义工具。** 在 `customTools` 里注册 6 个正常工具，再加一个叫 `bash` 的工具后，`getCallableToolNames()` 返回 7 个名字，`bash` 可被模型调用，`getToolDefinition("bash")` 也存在。

这意味着：安全不能依赖 Pi 的命名冲突处理，必须在宿主启动时做集合断言（必须恰好 6 个名字），不符就拒绝启动。证据在 `fixtures/probe-adversarial.json`；2026-11-02 重灌后，该文件里的 `commit_plan` 已移除。