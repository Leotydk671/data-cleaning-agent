# 咨询 08：下一步做什么、注意什么

日期：2026-10-31。请只回答这一份材料里的问题，不要假设你看过之前的对话。

## 1. 项目是什么

我们在做一个“数据质量智能体”，用于数据挖掘实验。四人小组：数据组负责准备、清洗、注入噪声并保留 oracle；我负责智能体侧。当前不合并，也不制定四人协作契约。

目标不是通用编程助手，而是一个领域化的数据清洗 Agent：

- 能自主端到端完成探查、提议、预览、提交、验证；
- 也能和用户配合，按指令完成任务；
- 用多级自主性控制“向用户要许可”的强度；
- 必须与具体数据集和数据集形式尽量无关。

已定路线是 **Pi + A-lite**：

- Pi 是长驻的 Node/TypeScript agent harness，负责模型循环、工具注册、TUI；
- A-lite 是每次工具调用临时拉起一个短命 Python 子进程，干完退出；
- Python 包 `dq_core` 是唯一可信执行内核；Pi 只做适配和展示，不做安全判定。

## 2. 已经实现的东西

代码在 `data-quality-agent/src/dq_core/`，测试在 `tests/`。当前 `48 passed`。

已实现：

- `Workspace.create()`：读取 CSV，复制输入，建立 base 版本，写事件；
- `AgentSession`：`review` / `guarded` 两种模式；`auto` 被代码拒绝；
- 模型可见的 6 个领域工具：`inspect`、`profile`、`detect`、`propose_plan`、`commit_plan`、`verify`；
- 宿主侧语义澄清工具名 `ask_user`（尚未实现宿主逻辑）；`revert`、审批、`publish` 不在模型工具清单；
- `propose_plan()` 在影子目录执行计划，生成真实 diff、风险、影响和预览；
- 预览三件套 `data.parquet`、`diff.parquet`、`summary.json` 有逐文件 SHA-256，`complete.json` 原子完成标记；
- `HostControl` 一次性读取预览字节，重算文件哈希、数据表哈希、diff 内容哈希，并核对 summary 与提案完全一致；
- 审批 token 只走宿主；审批绑定 preview、提案、base、input、policy、engine、opset；
- `commit_plan()` 重算计划、核对预览哈希、检查审批 token，再原子写版本；支持 CAS、祖先回滚、事件哈希链；
- 语义类改写（`map_categories`、`standardize_missing`、会合并原值的 `normalize_text`）在 `guarded` 下强制人工审批；
- 日期格式 `%x`、`%c`、`%y`、未知指令直接拒绝；紧凑格式和日/月歧义转人工；
- worker 的 JSON 请求 schema 拒绝未知字段、未知工具、内联审批 token。

未实现或不能宣称：

- Pi 未接入；Node/npm 未安装；
- 没有正式 CLI/桌面端，没有人类审批界面，没有 `ask_user` 流程；
- 没有 OS 级隔离，不能宣称“Agent 无法读取 oracle”；
- `auto` 未开放；
- `convert_unit` 缺 `unit_analysis` 证据生成器，实际不可用；
- `handle_outliers` 未实现；
- 只有 CSV 输入；
- 预览哈希不是外部签名，同用户主动进程可以同时改文件与哈希；
- 影响阈值 `200` / `2000` 未用真实数据校准。

## 3. 环境与限制

- Windows + PowerShell；
- 当前没有 Node/npm，也没有 winget、choco、scoop；
- 可以通过本地代理 `127.0.0.1:7891` 访问外网；LLM API 已验证可用；
- 只能写项目目录 `data-quality-agent/`，不应改 `research-kit` 或其他目录；
- 用户不希望工程目录被临时调试文件污染；
- 用户要求：遇到不确定先问，不自行主张；发现设计与实现不一致，要指出并讨论。

## 4. 候选下一步（你可以选一个，也可以提出更好的）

- **A. 先做 Python 端最小 CLI 宿主**：`dq init/status/diff/approve/commit`，用脚本或 mock 模型驱动；不接 Pi，先把人类审批闭环跑通。
- **B. 先装便携 Node，接 Pi，做工具白名单负向测试**：用 mock provider 抓真实请求，断言只暴露 6 个领域工具 + `ask_user`；伪造 `bash/read/write/web` 调用，断言拒绝且无副作用。
- **C. 先做 Pi 扩展/适配层骨架**：定义 dq 扩展、工具 schema、审批 broker 接口和 PythonBridge，用假 provider 做契约测试；暂不跑真实 Pi。
- **D. 先补内核缺口**：例如 `convert_unit` 证据、`handle_outliers`、阈值校准；但这会继续推迟“可从人类使用”的闭环。

## 5. 请你决定

请严格按下面格式回答，不要写成多阶段大计划：

1. **只选一个下一步**：具体交付物是什么，预计改动哪些文件/目录；
2. **为什么是它**：为什么现在做它，而不是其他三个；
3. **验收标准**：哪些命令、哪些负向测试必须通过，怎样算完成；
4. **主要坑**：按严重度列 5–10 条，每条说明触发条件和后果；
5. **需要用户拍板的事**：只列真正需要人决定的，不要泛泛而谈；
6. **不一致检查**：这份材料里有没有自相矛盾或明显缺口？如果有，直接指出。

特别请你判断：

- 在没有 Node 的情况下，应该先装便携 Node，还是先做 Python CLI？
- `ask_user` 目前只是“允许的工具名”，工具清单断言只强制 6 个领域工具、不强制 `ask_user`；这是否是缺口？
- 预览哈希不是信任根，这会不会使“先做 CLI 审批”变成虚假安全感？如果是，CLI 阶段应该明确限制什么？
