# 真实模型配置：88API / xteristic + Pi

状态：2026-11-02。**`xteristic` 自 16:25 起所有已列模型返回 502（复查仍失败；无效 key 返回 401，说明密钥本身有效，故障在上游通道）；`api88/claude-opus-5-5` 已完成纯文本、工具调用和 6 工具流式请求验证，可作为临时退路；方案 A 已在 `a2-run-04` 用 `api88/claude-opus-5-5` 完成一次真人审批。**

不要把下面三件事混为一谈：

- 配置能被 Pi 解析：只能说明 provider 名、模型名和协议字段没有拼错；
- 真实网络调用成功：说明鉴权、地址和响应格式至少有一条链路能通；
- 方案 A 验收成功：还必须证明模型只调用 `propose_plan`、真人输入预览哈希、宿主直接提交、模型收到 `committed: true`，且没有模型侧提交工具。

## 1. 这一层解决什么

Pi 本身是一个“模型 + 工具调用 + 会话”的外壳。它不知道第三方中转站的地址，也不知道某个模型 id 是否可用。

- `models.json` 负责告诉 Pi：去哪儿、用哪种协议、模型叫什么；
- `auth.json` 只负责放密钥；
- 具体用哪个 provider/model，由 CLI 的 `--model <provider>/<model-id>` 选择。

两者必须分开：

| 文件 | 是否进入 Git | 放什么 | 为什么 |
| :--- | :--- | :--- | :--- |
| `agent/.pi-agent/models.json` | 是 | provider 地址、协议、模型元数据 | 团队共享同一套模型定义 |
| `agent/.pi-agent/auth.json` | 否，已被 `.gitignore` 忽略 | API key | 密钥不能进入仓库历史 |

`.gitignore` 的规则是：

```text
agent/.pi-agent/*
!agent/.pi-agent/models.json
```

因此 `auth.json` 可以安全地留在本机，但**绝对不要**执行 `git add -f`，也不要把它的内容贴到聊天、文档或日志里。

## 2. 当前 provider

| provider | 协议 | baseUrl | 当前状态 |
| :--- | :--- | :--- | :--- |
| `xteristic` | `anthropic-messages` | `https://api.xteristic.com` | 上午一次真实调用成功；16:25 起 5 个模型全部 502，暂不可用 |
| `api88` | `anthropic-messages` | `https://88api.ai` | 已用真实密钥验证：纯文本 200、工具调用 200、6 工具流式 200 |
| `mock` | `openai-completions` | `http://127.0.0.1:8765/v1` | 本地假模型，只用于离线测试 |

几个字段的含义：

- `api`：协议类型。`anthropic-messages` 表示按 Anthropic Messages API 发送请求，而不是 OpenAI 的 chat/completions。
- `baseUrl`：**只填域名，不填 `/v1`**。Pi 使用的 Anthropic SDK 会自动在末尾拼接 `/v1/messages`；填成 `https://88api.ai/v1` 会变成 `/v1/v1/messages`。
- `id`：真正发给上游的模型名；`name` 只是 Pi 里显示的名字。
- `reasoning`：第三方兼容端点对 `thinking` 参数的支持并不稳定；先关掉，先保证普通工具调用能跑通。
- `maxTokens`：当前是保守值；如果回答被截断，再按上游实际能力调整。
- `contextWindow`：只是元数据，不会改变上游真实上限。

例如 `api88` 的配置形状如下；`xteristic` 使用同样的协议字段，只是地址和模型列表不同：

```json
{
  "api88": {
    "name": "88API (Anthropic-compatible)",
    "baseUrl": "https://88api.ai",
    "api": "anthropic-messages",
    "models": [
      {
        "id": "claude-opus-5-5",
        "name": "Claude Opus 5.5 via 88API",
        "reasoning": false,
        "input": ["text"],
        "contextWindow": 200000,
        "maxTokens": 8192
      }
    ]
  }
}
```

## 3. 填密钥

打开**本机**的 `agent/.pi-agent/auth.json`，按 provider 名分别放置：

```json
{
  "api88": {
    "type": "api_key",
    "key": "把你的 88API key 放在这里"
  },
  "xteristic": {
    "type": "api_key",
    "key": "把你的 xteristic key 放在这里"
  }
}
```

注意：

- 顶层键必须和 `models.json` 里的 provider 名完全一致；
- `type` 必须是 `api_key`；
- 不要提交、截图、贴到 issue 或发给外部模型；
- 不要把 key 写进 `models.json`，也不要用命令行参数传 key；命令行会进入 shell 历史。

## 4. 先验证“配置能被解析”

这一步不需要联网，也不需要 key。在仓库根目录运行：

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
Set-Location "$root\agent"
node --input-type=module -e "import { ModelRuntime } from '@earendil-works/pi-coding-agent'; const rt = await ModelRuntime.create({ modelsPath: './.pi-agent/models.json', authPath: './.pi-agent/auth.json', refreshOnCreate: false }); const m = rt.getModel('xteristic','claude-opus-5-5'); console.log(JSON.stringify({found: !!m, provider: m?.provider, id: m?.id, api: m?.api, baseUrl: m?.baseUrl}, null, 2));"
```

期望看到 `found: true`，并且 `api` 是 `anthropic-messages`。如果 `found` 是 `false`，先检查 provider 名和模型 id 的拼写；不要急着怀疑网络。

## 5. 再验证“密钥能被找到”

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
Set-Location "$root\agent"
node --input-type=module -e "import { ModelRuntime } from '@earendil-works/pi-coding-agent'; const rt = await ModelRuntime.create({ modelsPath: './.pi-agent/models.json', authPath: './.pi-agent/auth.json', refreshOnCreate: false }); const m = rt.getModel('xteristic','claude-opus-5-5'); const auth = await rt.getAuth(m, {}); console.log(JSON.stringify({hasAuth: !!auth, source: auth?.source}, null, 2));"
```

如果这里报错或 `hasAuth` 为 `false`，先修 `auth.json`，不要进入下一步。

## 6. 跑方案 A 的完整智能体链路

准备一个工作区：

```powershell
& .\.conda\python.exe -m dq_core.cli `
  --workspace workspace\a2-run-04 `
  init --csv tests\fixtures\a2-small.csv
```

再启动交互式 CLI。**必须在真实终端里运行**；没有 TTY 会以 `tty_required` 退出。如果 `xteristic` 仍返回 502，把 `--model` 换成 `api88/claude-opus-5-5`；前提是 `auth.json` 已配置 `api88` 的密钥。

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP

node "$root\agent\src\cli.ts" `
  --workspace "$root\workspace\a2-run-04" `
  --model "xteristic/claude-opus-5-5" `
  --mode review `
  --task "检查 customer_name、email、status 三列的空白和大小写不一致，先报告证据，再提出最小计划；不要动其他列，不要删除或新增行。"
```

运行时要观察：

| 观察项 | 期望 | 失败意味着什么 |
| :--- | :--- | :--- |
| 模型可见工具 | 6 个：`inspect`、`profile`、`detect`、`propose_plan`、`verify`、`ask_user` | 暴露了 `commit_plan` 或内置工具，必须停下修 |
| 模型是否先看数据 | 至少调用 `inspect` 或 `profile` | 模型或协议不兼容，先查请求格式 |
| 是否引用真实证据 | 数字来自工具结果 | 模型在编造，必须记录 |
| 是否只提最小计划 | 只改三列 | 模型越权，需要收紧提示词或工具描述 |
| 是否停在审批 | 打印 `preview_hash` 等人输入 | 审批链路被绕过，必须停下修 |
| 审批后谁提交 | **宿主**打印“已提交”，模型没有再调用提交工具 | 方案 A 被破坏 |
| 模型拿到的回执 | `host_action.committed === true` 且有 `commit.version` | 模型可能重复提议或误判为失败 |
| 事件日志 | 生成 `.state/agent-cli/<run_id>.jsonl` | 审计链路缺失 |

## 7. 已知边界

- 88API 已验证纯文本、单工具和 6 工具流式请求，但尚未跑完整 dq 智能体链路；第三方兼容端点的错误码和限流行为仍可能与官方不同。
- xteristic 上午的成功只证明旧流程的一次调用；2026-11-02 16:25 起其已列模型全部返回 502，当前不可用；这不代表方案 A 已经通过真人审批验收。
- 即使模型能调用工具，也不代表清洗质量合格；质量评估需要单独的实验设计。
- `preview_hash` 不是外部签名，审批不能防同用户恶意进程；见 `docs/operations/cli.md` 的威胁模型。
- 不要把“配置解析成功”写成“模型已接通”，也不要把一次成功写成“稳定可用”。