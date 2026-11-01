# 外部 Claude 咨询

## 用途

`tools/ask_claude.ps1` 封装一次性 Claude 咨询。它适合评审方案、指出论证漏洞、给出第二意见；不适合让它读写仓库或执行代码。

## 前置条件

- Python 可用。
- 本地代理 `http://127.0.0.1:7891` 可连接。
- token 位于 `data-quality-agent/.secrets/ask-token`，该目录已被 `.gitignore` 排除。
- `ask.py` 位于 `C:\Users\JMaoS\Desktop\学习\a1个人\useful_tools\ask-cli\ask.py`。

## 用法

```powershell
.\tools\ask_claude.ps1 -PromptFile .\docs\research\consultation-01-prompt.md
```

短问题可以直接走管道：

```powershell
"这个方案最大的风险是什么？" | .\tools\ask_claude.ps1 -Brief
```

指定角色：

```powershell
"审查这段论证" | .\tools\ask_claude.ps1 `
  -System "你是严格的方法学审稿人" -Brief
```

长审阅默认使用 `claude-opus-5-5` 和 16000 输出额度。实测 Sonnet 在长审阅上容易只返回 thinking 而没有正文；短问题可以显式改成 `-Model claude-sonnet-5-5 -MaxTokens 2048`。

## 输出契约

- 成功：stdout 只有模型回答，退出码为 `0`。
- 失败：stdout 为空，错误写入 stderr，退出码非 `0`。
- 退出码 `2` 表示上游或网络失败，最多再试一次。
- 退出码 `3` 表示 token 不可用，不重试。
- 退出码 `4` 表示上游拒绝或模型无正文，不重试，先检查 stderr。

## 安全要求

- 不要把 token 写入脚本、文档、prompt 或提交历史。
- 用完外部咨询后，不要把模型意见直接当成事实；关键结论要回到代码、数据或实验验证。
- 默认 `--no-memory`，避免二手意见反复写入后自我强化。

## 故障排查

| 现象 | 含义 | 处理 |
| :--- | :--- | :--- |
| `WinError 10061`（目标计算机积极拒绝） | 本地代理端口没有监听 | 先启动代理；确认 `127.0.0.1:7891` 在监听，再重试 |
| `WinError 10013`（访问套接字权限不允许） | 沙箱禁止直连外网 | 不要用 `--no-proxy`；必须走本地代理 |
| 退出码 `2` | 网络或上游失败 | 最多重试一次；仍失败就如实报告，不要编造答案 |
| 退出码 `3` | token 不可用 | 检查 `.secrets/ask-token`；不要重试 |
| 退出码 `4` | 上游拒绝或模型无正文 | 看 stderr；必要时换模型或缩短问题 |
| 回答在表格或段落中途结束 | 可能触发了输出上限 | 增大 `--max-tokens`，或把问题拆成独立的、更短的问题；检查文件末尾是否完整 |

本次 oracle 补问就是 `WinError 10061`：代理未启动，`88api.ai` 直连也不通，所以没有得到新回答。不要把截断的旧回答补写成新结论。
