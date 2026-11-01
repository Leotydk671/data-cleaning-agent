# 咨询 10 综合判断：Git、oracle 与自包含 Python

> 状态：2026-10-31。Claude 的 Git 与 Python 意见已归档；3/4/5 三项仍暂缓（见 `operations/open-decisions.md`）。  
> 结论先说：**不要用 Git 分支隔离 oracle。用“代码仓库 + 私有数据仓库/库外存储 + `data.lock.json`”组织；分发拆成 `runtime`、`eval-kit`、`oracle-pack`、`dev` 四个 profile；开发用 conda 路径环境，发布用 PyInstaller `--onedir`，不要用 `--onefile`。**

## 1. 结论

1. **Git 分支不是访问控制。** 公开仓库的所有分支、PR、tag 都可读；私有仓库的所有协作者、GitHub App、token 都能读所有分支。默认 `git clone` 会把其他分支的对象拉到本机。oracle 一旦进入 Git 历史，就视为永久泄漏，补救方式是重做 test 集，而不是删分支。
2. **推荐两个仓库加库外数据**：代码仓库（agent、`dq_core`、评测 harness、打包脚本、合成样例、`data.lock.json`）和私有数据仓库（public bundle、oracle、噪声日志、评测脚本）。test oracle 只在数据组。
3. **“带测试/不带测试”有三种东西，必须拆开**：`T-code`（测试代码）、`T-input`（测试输入/public bundle）、`T-oracle`（答案）。混在一起会导致“带测试”到底带什么的歧义。
4. **分发用四个 profile**：`runtime`、`eval-kit`、`oracle-pack`、`dev`。普通用户拿 `runtime`；评测人员拿 `eval-kit` + 加密的 `oracle-pack`；开发者用 `dev`。
5. **conda `-p` 只能当开发环境，不能当分发物。** conda 环境不可重定位；`conda-pack` 需要 `conda-unpack`，同 OS/架构，仍有路径限制。发布用 PyInstaller `--onedir`，按平台构建，zip 分发。
6. **不要用 PyInstaller `--onefile`。** 它每次启动都解压到临时目录，和 A-lite“每次工具调用起一个 Python 进程”直接冲突。
7. **当前先做 Git 骨架和发布边界，不先接 Pi。** Pi 接入后工具面会变化，但仓库和发布边界可以现在定。
8. **完整 agent 的“自包含”比 `dq` CLI 大得多。** `dq` CLI 可以自包含 Python；完整 Pi agent 还需要 Node/Pi、LLM 配置和可能的桌面壳。不要把“CLI 自包含”说成“整个 agent 自包含”。

## 2. 为什么 oracle 分支不行

| 场景 | 分支能防什么 | 不能防什么 |
| :--- | :--- | :--- |
| 公开仓库 | 几乎什么都防不了 | 全世界可读所有分支、PR、tag；fork 会复制；第三方镜像 |
| 私有仓库 | 防外部陌生人；防没切到该分支的人在工作区直接看到 | 所有协作者（含只读）、组织 owner、GitHub App、workflow token、deploy key、个人 token 都能读所有分支 |
| 默认 clone | 只 checkout 默认分支 | `.git` 对象库里有其他分支；`git show origin/oracle:...` 可直接读 |
| `--single-branch` | 初次不拉其他分支 | `git fetch origin oracle` 一条命令就能取回；`git ls-remote` 仍列分支名 |
| `--filter=blob:none` | 减少带宽 | 提交和树对象仍下载；访问 blob 时自动按需拉取 |
| sparse-checkout | 只影响工作区 | 不影响对象库 |
| GitHub 权限 | 能限制推送、合并、删除 | 不能按分支限制“读”；branch protection/rulesets 不是读权限 |

**失败剧本**：

- 开发者在 agent 机上 `git clone` 了仓库，`.git` 里有 oracle；之后任何带 shell 的 AI 助手都能 `git log --all -p`。
- PR 误开 `oracle → main`，网页直接渲染 diff；关闭 PR 后 `refs/pull/N/head` 仍保留对象。
- Actions 设置 `fetch-depth: 0`，checkout 了 oracle 分支；日志或 artifact 带出数据。
- 公开仓库 fork 复制所有分支；Git LFS 对象删除分支也不删除；release 的源码 zip 包含整棵树。

**正确表述**：分支隔离是组织标签，用于降低“误合并、误打包”的概率；不是访问控制。按 S0+，test oracle 不应以任何形式（工作区、`.git`、缓存）出现在 agent 开发机上。

## 3. 推荐的仓库结构

```text
dq-agent/                         # 代码仓库，先私有，结课可转公开
├─ agent/                         # Pi/TypeScript（后续）
├─ src/dq_core/                   # Python 内核
├─ tests/                         # T-code + 合成 fixture
├─ docs/                          # 架构、评测、数据契约
├─ scripts/                       # bootstrap、build_release、scan
├─ workspace/.gitkeep             # 只放空模板，不放真实数据
├─ data.lock.json                 # 只引用 public bundle 的版本和 hash
├─ .gitignore
├─ .gitattributes                 # export-ignore 测试/文档/脚本
└─ .github/workflows/ci.yml       # 只跑 T-code + 合成样例
```

```text
dq-data-private/                  # 私有数据仓库，只数据组可达
├─ public/<data-version>/         # 带噪输入 + manifest（可发布）
├─ private/<data-version>/        # oracle、噪声日志、canary、eval.py
└─ releases/                      # 加密 oracle-pack
```

`data.lock.json` 建议字段：

| 字段 | 含义 |
| :--- | :--- |
| `dataset_id` | 数据集标识 |
| `data_version` | 例如 `2026.11a` |
| `public_bundle_sha256` | public bundle 内容哈希 |
| `public_files` | public 文件白名单 |
| `eval_contract_version` | 评测接口版本 |
| `source` | 私有数据仓库的 release 标识或内部下载方式；不要写 oracle 路径 |

不要把 oracle 路径、噪声日志路径、评测脚本源码写进代码仓库。

## 4. 四个 profile

| profile | 包含 | 不含 | 谁可以拿 | 命名/版本 | 最小验收 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `runtime` | agent 代码、依赖锁、配置模板、LICENSE、manifest | T-code、T-input、T-oracle | 普通用户/部署方 | `dq-runtime-vX.Y.Z-<platform>.zip` | 干净机器能启动，`--version` 与 tag 一致，合成样例跑通 |
| `eval-kit` | 评分器、T-code、`workspace/` 模板、`data.lock.json`、public T-input | T-oracle | 评测人员、agent 开发者 | `dq-evalkit-vX.Y.Z+data-YYYY.MMx.zip` | 用 dummy oracle 产出合法分数格式；扫描确认无 oracle |
| `oracle-pack` | 仅 T-oracle、schema、sha256 manifest | 任何代码 | 数据组、指定评测人员 | `dq-oracle-data-YYYY.MMx.tar.age` | 解密后 hash 一致，schema 通过，同版本 eval-kit 能加载 |
| `dev` | 代码仓库 tag（含 T-code + 合成 fixture） | T-oracle、真实 T-input | 4 名开发者 | Git tag `vX.Y.Z` | CI 全绿，`git archive` 白名单检查通过 |

### 4.1 交付方式

- `runtime`：公开或私有 release；确定开源后再公开。
- `eval-kit`：私有 release；不要公开，因为可能含评分器和 public 测试输入。
- `oracle-pack`：**永不上 GitHub Release**；用 age/gpg 按人加密，或只在评测机构建/拉取。
- `dev`：代码仓库 tag，不单独打包。

### 4.2 同机评测的风险

如果评测人员和 Agent 在同一台机器上运行 eval-kit + oracle-pack：

- Agent 进程可以读同一用户可读的 oracle 文件；
- 日志、缓存、`workspace/` 残留可能带出答案；
- 评分脚本的临时文件可能留在磁盘。

最小缓解（仍是防呆，不防恶意）：

1. 评分阶段才解密 oracle，放在 agent 工作目录之外；
2. Agent 结束后再评分；
3. 评分后删除 oracle 明文；
4. 条件允许时用独立 OS 用户或容器，且不挂载 oracle。

## 5. 自包含 Python

### 5.1 方案比较

| 方案 | 自包含 | 换机器/换路径 | 体积 | 适合 |
| :--- | :--- | :--- | :--- | :--- |
| `conda create -p ./.conda` | 是，自带解释器/DLL | **都不行**，路径写死 | 0.5–1.5 GB | 开发环境 |
| `python -m venv .venv` | 否，依赖基础解释器 | 都不行 | 约 200–300 MB | 开发环境 |
| `conda-pack` | 是 | 目标机执行 `conda-unpack`；同 OS/架构 | 200–500 MB | 临时分发/内部测试 |
| PyInstaller `--onedir` | 是 | 可以，目录放任意位置 | 150–300 MB | **发布首选** |
| PyInstaller `--onefile` | 是 | 可以 | 60–120 MB | 不推荐，A-lite 每次解压 |
| Nuitka standalone | 是 | 可以 | 相近或更大 | 需要 C 编译器，构建慢 |
| embeddable Python + site-packages | 是 | 可以（`._pth` 相对路径） | 200–300 MB | Windows 备选 |
| shiv/pex | 否，目标机要有 Python | 换路径可以 | 60–100 MB | 有 Python 的环境 |
| uv 环境 | 否，依赖基础解释器 | 都不行 | 小 | 开发/CI |

### 5.2 推荐

- **开发环境**：`conda create -p ./.conda python=3.12`，依赖用 conda/pip 锁文件固定。它只在本机/同路径使用，不当作分发物。
- **发布环境**：干净 venv 或 uv 环境 + 带 hash 的锁文件 + 固定 PyInstaller 版本；`--onedir` 打成 zip。
- **构建机**：不要从 conda base 构建，避免 MKL/`Library\bin` DLL 混乱。
- **平台**：Windows/Linux/macOS 分别构建；不能交叉编译。

### 5.3 pyarrow/numpy 的阻断风险

当前环境已验证：

- `pyarrow 14.0.2` + `numpy 1.26.4` 可以导入，66 项测试通过；
- `pyarrow 14.0.0` 有 CVE-2023-47248，14.0.2 已避开；
- 新环境如果 `pip install -e .` 自由解析，可能装 numpy 2.x，和 pyarrow 14 的 ABI 不兼容。

建议先做最小改动：

- 在 `pyproject.toml` 加 `numpy<2`，继续用 pyarrow 14.0.2；
- 或者升级 pyarrow 到 ≥16，去掉 numpy<2 约束，但必须重跑全部测试，确认 parquet/datetime 行为不变。

这是一个待拍板项，不现在改。

### 5.4 A-lite 启动开销

- 先用 `hyperfine` 或 `Measure-Command` 测一次工具调用的墙钟时间；
- 懒加载 pandas/pyarrow 收益最大；
- 预编译 pyc 只省首次编译；
- 预热进程只改善首次冷启动；
- 热启动 p50 超过约 1 秒，或启动开销超过任务耗时 30%，再考虑常驻 worker。

常驻 worker 会破坏 A-lite 的“调用之间状态隔离、每次重新设置 cwd/env、超时直接 kill”等假设。最小替代是“每会话一个 worker + JSON lines + 父进程绑定 + 定期回收 + 保留一次性模式回退”。

### 5.5 桌面端

- Electron：onedir 目录放进 `extraResources`，不要放进 asar；
- Tauri：onedir 放进 `resources`，用完整路径 spawn；`externalBin` 只适合单文件；
- 启动：按需启动，应用退出时连带杀掉子进程（Windows 用 Job Object）；
- 路径：安装目录只读，可写数据放用户数据目录；参数用数组传，不拼 shell；
- 更新：sidecar 和壳整包更新，启动时用 `--version` 握手；
- 签名：理想情况下壳、sidecar 和 DLL 都签名；没有证书时只能提供 SHA256 和说明。

## 6. 1/2/6 可以定案

| 项 | 建议定案 |
| :--- | :--- |
| 1. test oracle 是否离机 | **是**。不进代码仓库、不进 agent 本机；只放私有数据仓库或加密 oracle-pack。 |
| 2. validation 放哪 | **本机 `private/`（仓库外），只给宿主评测**；或使用合成验证集。Agent 只能拿到聚合指标。 |
| 6. Node | **现在 D（只用 Python CLI）；接 Pi 时 A（项目内 `.tools/node`）**；npm 缓存和 TEMP 重定向进 `.tools/`。 |

## 7. 3/4/5 暂缓

已记录在 `operations/open-decisions.md`：

- D3：评测执行与分数可见性；
- D4：整表清洗 vs 规则泛化；
- D5：`_rid`、重复行、public/private 字段、噪声日志。

在对应触发条件出现前，不把这三项写成既成事实。

## 8. 需要拍板

| 顺序 | 事项 | 推荐 |
| :--- | :--- | :--- |
| 1 | 数据存放：私有数据仓库 vs 库外存储 | 私有数据仓库 + 库外 public bundle |
| 2 | oracle 持有人和加密工具 | 数据组 + age 或 gpg |
| 3 | 是否允许同机评测 | 不允许；谁提供评测机需确认 |
| 4 | runtime 是否公开、许可证 | 先私有；结课再决定 |
| 5 | 版本号规则和 `data.lock` 审批人 | 数据组审批数据版本，agent 侧审批代码版本 |
| 6 | 第一个发布是否只 Windows x64 | 是，先做 Windows x64 |
| 7 | pyarrow 14.0.2 + numpy<2 vs 升级 ≥16 | 先 pin numpy<2；升级单独评估 |
| 8 | 未签名 + SHA256 是否接受 | 课程项目可接受，文档写清 |
| 9 | A-lite p50 阈值 | 建议 ≤1 秒 |
| 10 | 桌面端是否做、Electron/Tauri | 先不做，CLI 优先 |

## 9. 我的判断与和 Claude 的差异

- 同意 Claude 的核心判断：分支不是访问控制；两仓库 + 库外数据；四 profile；PyInstaller onedir；conda 只作开发环境。
- 补充本机实测：当前 `pyarrow 14.0.2` + `numpy 1.26.4` 正常；新环境要 pin，不能自由解析。
- 补充路径风险：当前项目路径含中文，发布构建建议在短英文路径 `C:\dq\build` 做；最终包必须在“中文 + 空格”路径测试。
- 补充交付边界：`dq` CLI 自包含不等于完整 agent 自包含；完整 agent 还需要 Node/Pi 和 LLM 配置。第一阶段先交付 CLI runtime，完整 agent 包后续再做。
- 与 Claude 一致：`runtime` 不含测试代码；`eval-kit` / `dev` 可以含 T-code 和合成样例；`oracle-pack` 只含答案。

## 10. 下一步

1. 先建代码仓库骨架、`.gitignore`、`.gitattributes`、CI 和 PR 拒绝规则；不先接 Pi。
2. 写 `scripts/bootstrap-dev.ps1`：创建 `./.conda` 开发环境，pin `numpy<2`；只作开发。
3. 写 `scripts/build_release.ps1` 草案：从 `git archive` 取白名单，PyInstaller `--onedir`，产出 runtime/eval-kit。
4. 数据组建私有数据仓库，发布首个 public bundle，代码仓库提交 `data.lock.json`。
5. 演练一次 oracle-pack 加密分发和干净机器 smoke test。
6. 等用户拍板仓库结构后，再 `git init` / 创建 GitHub 仓库。
