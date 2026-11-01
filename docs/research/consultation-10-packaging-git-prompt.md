# 咨询 10：自包含 Python、Git/GitHub 与 oracle 分支隔离、分发布

日期：2026-10-31。请只基于这份材料回答，不要假设你看过之前的对话。回答请完整，不要在中途省略；如果篇幅长，可以用表格压缩。

## 1. 项目背景

四人课程小组，做“表格数据质量治理智能体”：

- 我负责智能体侧；
- 三位队友负责数据集：准备、清洗、注入噪声，并保留干净答案（oracle）；
- 当前不合并代码，但马上要开始正式开发，需要 Git/GitHub，方便后续合并；
- 最终交付物希望“任意机器可用”，其他人可以直接使用；
- 希望分发时可以选择“带测试数据”或“不带测试数据”，方便评测人员检查，也方便普通用户使用。

智能体侧现状：

- 路线是 Pi（Node/TypeScript agent harness）+ A-lite（每次工具调用启动一个短命 Python 子进程）；
- Python 内核 `dq_core` 已有版本、审批、预览、diff、证据和最小 CLI，66 项测试通过；
- 模型只暴露 6 个领域工具 + `ask_user`；没有 bash、任意文件读写、网络工具；
- Pi 尚未接入，Node/npm 未安装；
- 当前机器：Windows 10 Home China 25H2，非管理员；有 conda；没有 Docker/Podman；WSL 访问被拒；Windows Sandbox 家庭版不可用；
- 已定：Node 现在只用 Python CLI，真正接入 Pi 时用项目内便携 Node；
- 已定威胁模型：当前防“误操作（防呆）”，不防同用户恶意进程。

## 2. 已经讨论过的 oracle 方案

- 当前推荐 S0+：Agent 根目录是 `workspace/`，`public/` 只读、`published/` 只写；test oracle 不在本机；validation oracle 可以放本机 `private/`，但只由宿主评测脚本读取，Agent 只能拿到聚合指标。
- 同机不同用户 + ACL（S1）需要管理员，当前条件不具备；Windows Sandbox（S2）家庭版不可用；独立评测机/服务（S3）成本较高。
- 数据组未来会提供 public/private bundle；`_rid`、`_split`、噪声日志、评测接口等细节还没拍板。

## 3. 新想法：用 Git 分支隔离 oracle

用户的想法是：

- 代码、数据、oracle 都放在同一个 GitHub 仓库；
- oracle 放在单独分支（例如 `oracle` 或 `eval-data`）；
- 主分支 `main` 只放代码和不含 oracle 的数据；
- 分发时，普通用户拿 `main`（不带测试），评测人员拿带 oracle 的分支/包；
- 后续四人合并也方便。

请重点评估这个想法，不要只给“可以/不可以”，要说明失败剧本和替代方案。

## 4. 请回答的问题

### 4.1 Git 分支隔离 oracle 到底能防什么

1. 在公开仓库和私有仓库两种情况下，Git 分支分别能防什么、不能防什么？
2. `git clone` 默认是否会拿到其他分支的对象？`--single-branch`、`--filter=blob:none`、partial clone 能否阻止读取 oracle？请说明边界。
3. 如果 Agent 同用户进程可以执行 `git show oracle:oracle.csv`，分支隔离是否还有意义？在“防呆但不防恶意进程”的模型下应该怎么表述？
4. GitHub 的 branch protection / rulesets 是否能限制“读”某个分支？如果不能，谁能读到私有仓库的所有分支？
5. PR、Actions 日志、fork、Git LFS、submodule、release artifact 分别可能怎么泄漏 oracle？
6. 如果不用分支，推荐什么结构：两个仓库（代码公开、数据私有）、monorepo + 仓库外数据、submodule、还是 release artifact？请比较代价。
7. 如果坚持一个仓库，最小的防误操作措施是什么？请给出目录、分支、`.gitignore`/`.gitattributes`、PR 检查和发布流程建议。

### 4.2 自包含 Python 与 conda 环境

用户的本机有 conda，希望“创建一个以路径定位的环境”，最终交付任意机器可用。请比较：

- `conda create -p ./.conda`（项目内路径环境）
- `python -m venv .venv`
- `conda-pack`
- PyInstaller `--onedir` / `--onefile`
- Nuitka
- Python embeddable package + zipapp / shiv / pex
- uv 管理的环境

对每种说明：

1. 是否真的“自包含”、能否换机器/换路径；
2. 体积、启动时间、构建复杂度；
3. 对 pandas/pyarrow 这类大依赖的支持；
4. Windows 杀毒误报、中文路径、空格路径、VC++ runtime 的风险；
5. 跨平台（Windows/Linux/macOS）是否要分别构建；
6. 与 A-lite（每次工具调用启动 Python 子进程）的启动开销是否冲突；
7. 推荐“开发环境”和“发布环境”分别用什么。

特别请回答：

- conda 环境是不是可重定位的分发物？`conda-pack --dest-prefix` 的局限是什么？
- PyInstaller `--onefile` 在 A-lite 下是否会导致每次调用都解压，启动慢？是否应该用 `--onedir`？
- 如果最终做桌面端（Electron/Tauri），Python 应该怎么打包成 sidecar？
- 有没有必要现在就把 `dq_core` 改成常驻 worker，还是先保持 A-lite？

### 4.3 分发布：带测试 / 不带测试

请设计一个最小分发布方案：

1. 建议哪几个 profile（例如 `runtime`、`eval`、`dev`）？每个包含什么、不包含什么？
2. 构建脚本如何用白名单保证 oracle 不进入 runtime 包？
3. 两个包如何命名、版本化、验收？如何避免用户拿错？
4. `eval` 包应该怎么交付：公开 release、私有 release、手工发送、加密压缩包、还是只在评测机器上构建？
5. 如果评测人员和 Agent 在同一台机器上运行 eval 包，风险是什么？最小缓解是什么？
6. 发布包里是否需要包含 `workspace/` 模板、示例数据、README、许可证、版本 manifest？
7. 如何让“任意机器可用”可验证：需要在哪些干净环境做 smoke test？

### 4.4 四人合并的最小 Git 契约

请给出一个最小契约，至少包括：

- 目录边界：agent 代码、数据、oracle、文档、脚本分别放哪；
- 分支命名和合并流程；
- 数据版本如何标识，代码如何引用数据版本；
- `.gitignore` / `.gitattributes` / Git LFS 的使用边界；
- CI 如何只跑代码测试、不接触 oracle；
- PR 检查清单：哪些文件出现就拒绝合并；
- release tag 和制品命名；
- 出现冲突时，数据组和 agent 侧各自负责什么。

### 4.5 对抗分析

请列出以下方案的失败剧本、早期信号和缓解办法：

1. oracle 放 Git 分支；
2. 用 conda 环境做分发；
3. 用 PyInstaller 单文件做分发；
4. 用两个 release artifact（runtime/eval）做分发；
5. 四人 monorepo 合并。

每个失败剧本要具体，例如“公开仓库的 fork 仍然包含 oracle 分支”“PyInstaller 在干净机器缺 pyarrow DLL”“eval 包被普通用户误下载”。

### 4.6 推荐顺序

当前 3/4/5 三个问题（评测执行与分数可见性、整表清洗 vs 规则泛化、`_rid`/`_split`/public-private 字段/噪声日志）暂时搁置。请给出在搁置这三项的前提下，接下来 1–2 周的最小行动顺序：

1. 先做 Git 仓库和目录边界，还是先做自包含 Python？
2. 先接 Pi，还是先做发布包？
3. 哪些工作可以并行，哪些必须等数据组？
4. 需要用户拍板的事项，按重要性排序。

## 5. 输出要求

1. 先给结论，再给表格和失败剧本；
2. 每个建议说明代价和适用阶段；
3. 不要声称当前已经实现了任何隔离或打包；
4. 不要建议把 oracle 放进公开仓库；
5. 如果某个方案需要管理员、重启、额外机器或付费服务，请明确标出；
6. 指出这份材料里的自相矛盾或遗漏。
