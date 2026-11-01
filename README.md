# 数据质量智能体 / Data Cleaning Agent

> An LLM-powered data cleaning agent that converts natural language instructions into executable cleaning steps and generates traceable cleaning reports.

四人课程项目：构建一个自主完成表格数据质量分析与预处理、并支持一个分类或聚类任务的智能体。

## 当前状态

- 架构：Pi + A-lite，已确定基础闭环。
- 实现：Python 安全内核 `src/dq_core/` 已落地；`review`/`guarded` 闭环、最小 `dq` CLI 和 66 项测试通过；项目内 `.conda` 开发环境已创建并在该环境复跑 66 项测试；Pi 尚未接入，Node/npm 未安装。
- 文档：设计稿与实现状态分开记录；准确边界见 `docs/architecture/05-p0-implementation-status.md`。
- 数据：由三位队友准备 `public/` 带噪输入与隔离的 `oracle/` 评测底稿；test oracle 留在数据组机器，validation 可按折中方案放本机 `private/`。
- 工程：开发环境脚本 `scripts/bootstrap-dev.ps1` 使用项目内 `.conda`；Git 已初始化（`main`），远端为 `data-cleaning-agent`；首次导入后进入正常 PR 流程；发布尚未实现。

## 先读

- `docs/README.md`：文档索引与写作规则
- `docs/architecture/01-basic-architecture.md`：整体架构、组件分工、工具边界、审批闭环、数据契约与名词表
- `docs/architecture/05-p0-implementation-status.md`：现在到底实现了什么、哪些风险仍未封住
- `docs/architecture/06-node-and-runtime-layout.md`：Node 放项目内还是项目外、npm 缓存怎么收进项目、桌面端打包影响
- `docs/evaluation/01-oracle-isolation.md`：oracle 为什么当前不放本机、S0–S3 升级路径、与数据组的最小契约
- `docs/data-contract/01-dataset-bundle.md`：给数据组的最小打包规范：public/private、`_rid`、`_split`、噪声日志
- `docs/data-contract/data-team-kit/README.md`：可直接交给数据组 Agent 执行的共享仓库手册，含模板和独立校验器
- `docs/architecture/07-repository-and-release-layout.md`：代码/数据仓库、四个发布 profile、自包含 Python 与 CI

## 重要边界

- `oracle/` 只给独立评测使用；test oracle 当前不放在本机，本机 `private/` 当前为空，最多放 validation oracle。目录约定和工具白名单防误操作，不防同用户恶意进程。
- 模型只能调用 6 个 dq 领域工具和 `ask_user`；13 个算子只能出现在 plan 内。
- `revert`、审批和 `publish` 是宿主/人类专用，不在模型工具清单中。
- Agent 可以生成候选版本，`publish` 永远由人类执行。
- CLI 审批防误操作、陈旧预览、计划/预览不一致和内核 bug；不防同用户恶意进程，也不是“防篡改”或“Agent 无法自批”的证明。

## CLI（第一阶段）

入口是 `python -m dq_core.cli`；安装项目后会得到 `dq` 命令。默认工作区是 `.dq`。

```powershell
python -m dq_core.cli --workspace .dq init --csv data\raw.csv
python -m dq_core.cli --workspace .dq status
python -m dq_core.cli --workspace .dq propose --script .\script.json --mode guarded
python -m dq_core.cli --workspace .dq diff prop_...
python -m dq_core.cli --workspace .dq approve prop_...
python -m dq_core.cli --workspace .dq commit prop_...
python -m dq_core.cli --workspace .dq verify
```

- `approve` 只接受交互式终端，必须输入预览哈希前 6 位；确认后在当前进程内完成审批并提交，不把 token 写到磁盘或日志。
- `commit` 只提交不需要审批的提案；需要审批时明确报 `approval_required`。
- 脚本只允许 `inspect`、`profile`、`detect`、`propose_plan`、`verify`；`commit_plan` 和 `ask_user` 必须由宿主处理。
- `ask_user` 的回答只是字符串，永远不会生成审批 token。
- 本轮没有 CLI 级回退；`revert` 仍只存在于 `HostControl`。

完整命令、脚本 JSON 形状、错误码和威胁模型见 `docs/operations/cli.md`。

## 验证

```powershell
.\.conda\python.exe -m compileall -q src tests
.\.conda\python.exe -m pytest -q
```

pytest 的临时目录固定为 `.tmp/pytest`；`.tmp/.gitkeep` 保证干净 checkout 里父目录存在，其余内容仍被 `.gitignore` 排除；因此不需要改系统 `TEMP`。
最近结果：**66 passed**；只有一个 pyarrow `DatetimeTZBlock` 弃用警告。
