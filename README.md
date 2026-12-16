# 数据质量智能体 / Data Cleaning Agent

> An LLM-powered data cleaning agent that converts natural language instructions into executable cleaning steps and generates traceable cleaning reports.

四人课程项目：构建一个自主完成表格数据质量分析与预处理、并支持一个分类或聚类任务的智能体。

## 第 10 组课程项目材料

课程项目的[实验数据、复现步骤和运行记录](./course-submission/README.md)可从本仓库查阅。

## 当前状态

- 架构：Pi + A-lite，已确定基础闭环。
- 实现：Python 安全内核 `src/dq_core/`、Pi 宿主桥、Node 智能体 CLI、短卡片审批和最小 replay 已落地；Python **257 passed / 1 skipped**、Node **85 passed**。项目内 `.conda` 和 `.tools/node` 均可自包含运行。
- 检测：`detect` 提供 MAD 统计离群候选（只给候选和检测器边界，不给领域阈值）；覆盖候选格的 `set_cell` / `fill_constant` 必须引用宿主记录的结构化 `user_decision`，否则内核拒绝。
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
- 模型只能调用 5 个 dq 领域工具（`inspect`、`profile`、`detect`、`propose_plan`、`verify`）+ 宿主工具 `ask_user`，共 6 个；17 个算子只能出现在 plan 内。
- `revert`、审批和 `publish` 是宿主/人类专用，不在模型工具清单中。
- Agent 可以生成候选版本，`publish` 永远由人类执行。
- CLI 审批防误操作、陈旧预览、计划/预览不一致和内核 bug；不防同用户恶意进程，也不是“防篡改”或“Agent 无法自批”的证明。
- MAD 候选不是异常，`flag_lower` / `flag_upper` 是检测器边界而不是领域边界；`clip_values` 必须等用户给出明确领域范围。

## CLI

有两个入口：Python 管理 CLI `python -m dq_core.cli`（安装后为 `dq`）和 Node/Pi 智能体 CLI `agent/src/cli.ts`。默认工作区都是 `.dq`。

```powershell
python -m dq_core.cli --workspace .dq init --csv data\raw.csv
python -m dq_core.cli --workspace .dq status
python -m dq_core.cli --workspace .dq propose --script .\script.json --mode guarded
python -m dq_core.cli --workspace .dq diff prop_...
python -m dq_core.cli --workspace .dq approve prop_...
python -m dq_core.cli --workspace .dq commit prop_...
python -m dq_core.cli --workspace .dq verify
python -m dq_core.cli --workspace .dq patch
python -m dq_core.cli --workspace .dq export --output .\out\cleaned.csv
```

- Python 管理 CLI 的 `approve` 只接受交互式终端，必须输入预览哈希前 6 位；确认后在当前进程内完成审批并提交，不把 token 写到磁盘或日志。
- 智能体 CLI 显示内核生成的短卡片；输入卡片上的哈希前 6 位批准，输错最多重试 3 次。`d` 导出已校验 diff，`s/r/h/?` 查看细节。Node 前端不计算风险，只做排版和转义。
- `commit` 只提交不需要审批的提案；需要审批时明确报 `approval_required`。
- 脚本只允许 `inspect`、`profile`、`detect`、`propose_plan`、`verify`；`commit_plan` 和 `ask_user` 必须由宿主处理。
- `ask_user` 的回答是结构化结果（含来源和 `approval: false`），永远不会生成审批 token。选项可携带结构化决定（领域边界或确认修改）；只有用户实际选中带该字段的选项时，宿主才记录 `user_decision` 证据，自由文本、`skip` 和空行回退都不记录。
- `agent/src/replay.ts` 可以不调模型重放工具轨迹；遇到 `approval.commit`/`host.revert` 停止，并把没有真正核对的步骤标成 `unverified`。
- 智能体 CLI 的 `/revert <version>` 只处理人类命令；模型仍没有回滚工具。`/export <path>` 也只在人类命令里，走宿主质量闸门；当前是 transport export，不是干净证明。
- 每个 commit 版本在 `store/versions/<version>/patch.parquet` 保存宿主生成的逐格补丁；`dq patch` 会重算逻辑哈希并与 manifest 核对。

完整命令、脚本 JSON 形状、错误码和威胁模型见 `docs/operations/cli.md`；审批卡片契约见 `agent/protocol/approval-view-v1.md`。

运行智能体 CLI（在项目根目录）：

```powershell
$root = (Get-Location).Path
$env:PATH = "$root\.tools\node;" + $env:PATH
$env:TEMP = "$root\.tools\tmp"; $env:TMP = $env:TEMP
node "$root\agent\src\cli.ts" --workspace "$root\workspace\my-run" --model "provider/model-id" --mode review
```

## 数据质量报告

在装有报告依赖的项目 Python 环境中运行。若首次安装，可执行 `python -m pip install -e ".[report]"`。

```powershell
python scripts/quality_report.py --csv tests/fixtures/a2-small.csv --out-dir .tmp/quality-report-orders
python scripts/quality_report.py --workspace workspace/a2-run-04 --out-dir .tmp/quality-report-comparison
```

CSV 入口生成单次体检。工作区入口默认比较导入版本和当前 HEAD，可用 `--before`、`--after` 固定版本，使用 `--numeric` 显式指定跨版本一致的数值列。输出包括可离线打开的 `report.html`、`metrics.json` 和独立 PNG 图表。历史 CLI 日志用 `--audit` 接入。需要留存比较结果时，通过 `--save-candidate` 将候选版另存为 CSV 附件。

## 五行订单演示

在仓库根目录启动，本地浏览器会打开试用页面。保留启动窗口即可，默认地址为 [127.0.0.1:8765](http://127.0.0.1:8765)。

```powershell
.\.conda\python.exe scripts\demo-orders.py --open
```

本地固定流程会先展示一个包含姓名改动的提案。拒绝后，用卡片上的审批码批准只处理邮箱的修订提案。预览、提交和验证都由现有 Python 内核执行。完成后可以下载结果 CSV 和报告，服务器也会在 `.tmp/order-demo/` 保存每次试用的工作区和结果。页面上的「重新开始」会载入一份新的原表。

## 验证

日常改动后可先跑演示回归。它使用本地固定响应的模拟模型和临时工作区，无需 API 密钥、交互输入或手动逐项检查。覆盖五行订单样例的拒绝、改提案、批准和结果核对，也检查澄清、差异导出、CSV 导出、回滚以及审批卡和报告。每次都会在 `.tmp/demo-check-*` 保存两份日志，任一组失败时命令返回非零。

```powershell
.\.conda\python.exe scripts\check-demo.py
```

真实模型临场表现由单独的交互试用观察。

```powershell
.\.conda\python.exe -m compileall -q src tests
.\.conda\python.exe -m pytest -q
```

pytest 的临时目录固定为 `.tmp/pytest`；`.tmp/.gitkeep` 保证干净 checkout 里父目录存在，其余内容仍被 `.gitignore` 排除；因此不需要改系统 `TEMP`。
最近结果：Python **257 passed / 1 skipped**；Node **85 passed**。默认 `.tmp/pytest` 若被旧环境占用，可加 `--basetemp=.tmp/pytest-main`。Node 测试需先把项目内 `.tools\node` 加入 `PATH`。
