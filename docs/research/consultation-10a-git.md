# 咨询 10a 回复：Git/GitHub、oracle 分支隔离与分发布

> 归档说明：这是 Claude 对 `consultation-10a-git-prompt.md` 的原始回复。回答在 §2.1 Profile 设计表格中途被截断；分发布、四人合并契约、失败剧本和推荐顺序由 `consultation-10a2-git-followup.md` 补全。两份合起来才是完整意见。

## 0. 结论

1. **Git 分支只是分类标签，不是访问控制。** GitHub 没有按分支授权读取的功能。凡是能读仓库的人和进程，都能读所有分支。默认 `git clone` 会把 oracle 分支的对象拉到本机。这直接违反 S0+ 里“test oracle 不在本机”的约定。
2. **不建议用 oracle 分支方案。** 推荐的结构是：**代码仓库**（agent、dq_core、评测 harness、打包脚本，不含任何 oracle）加 **数据私有仓库或库外存储**（数据组持有，test oracle 只在这里）。代码仓库通过 `data.lock.json` 按版本和 sha256 引用 public bundle。
3. **分发拆成 4 个 profile，不是 2 个**：`runtime`（普通用户）、`eval-kit`（评测工具和含噪输入，不含答案）、`oracle-pack`（答案，只由数据组线下交付，永不上 GitHub Release）、`dev`（即仓库本身）。“带测试/不带测试”在材料中有歧义：它可能指测试代码、测试输入或答案。必须先拆开这三者再谈分发。
4. **打包必须基于白名单，并从 `git archive <tag>` 构建。** 不要从开发者的工作目录构建，因为工作目录里可能有未跟踪的 `private/`。
5. **在“防呆、不防恶意”的威胁模型下，这些措施能降低误操作概率，但不提供安全保证。** 一旦 oracle 进入任何 Git 历史或被推送到 GitHub，就应视为永久泄漏。补救方式是让数据组重新生成 test 集（换种子、换划分），而不是删除分支。
6. **当前没有实现任何隔离或打包。** 下文全部是建议。
7. **最现实的泄漏者不是运行时 Agent，而是人和开发期 AI 助手。** 运行时 Agent 没有 bash，碰不到 `.git`。但开发者本人、Claude Code、Copilot 这类带 shell 的助手都可以执行 `git log --all -p`。数据组的 `git add .` 是头号风险。

---

## 1. Git 分支隔离 oracle 到底能防什么（4.1）

### 1.1 公开仓库和私有仓库

| | 公开仓库 | 私有仓库 |
|---|---|---|
| 能防 | 几乎什么都防不了 | 防外部陌生人；防“没切到该分支的人在工作区里直接看到文件” |
| 不能防 | 全世界可读所有分支、PR、tag；fork 会复制；第三方会镜像和爬取 | 所有协作者（含只读）、组织 owner、装了仓库权限的 GitHub App、仓库内任一 workflow 的 `GITHUB_TOKEN`、deploy key、个人 token 都能读所有分支；被移出的成员本地 clone 仍保留 |
| 结论 | **禁止**（输出要求第 4 条） | 只能算“团队内部可见的标签” |

### 1.2 clone 参数的边界

| 方式 | 是否拿到 oracle 对象 | 边界 |
|---|---|---|
| 默认 `git clone` | **会**。所有分支以 `origin/*` 形式保存在本地，对象都在 | `git show origin/oracle:oracle.csv` 可直接读 |
| `--single-branch`（建议加 `--no-tags`） | 初次不拿 | 只是本地 refspec 配置。`git fetch origin oracle` 一条命令就能取回；`git ls-remote` 仍能列出分支名；tag 可能指向 oracle 提交；如果 oracle 曾合进 main 的历史，照样存在 |
| `--filter=blob:none`（partial clone） | **不阻止** | 提交和树对象照样下载，文件名、目录结构、blob 哈希都会泄漏；访问 blob 时会**自动按需从远端拉取** |
| `--filter=tree:0`、`--depth` | 不阻止 | 同上，只是延迟下载 |
| sparse-checkout | 不阻止 | 只影响工作区，不影响对象库 |

总结：这些参数都是**带宽优化**，不是权限控制。只要有仓库读权限加网络，就能读到 oracle。

### 1.3 同用户进程可执行 `git show oracle:...` 时，分支隔离还有没有意义

- **对运行时 Agent：** Agent 只有 6 个领域工具加 `ask_user`，根目录是 `workspace/`。只要 `workspace/` 不在仓库内，且路径解析拒绝 `..` 和符号链接，Agent 本来就碰不到 `.git`，分支隔离对它没有增量价值。前提是工具实现确实做了这些检查，当前尚未验证。
- **对开发者和开发期 AI 助手：** 只要对象在本地，就能读，所以分支隔离几乎无意义。
- **建议表述：** “分支隔离是组织层面的标签，用于降低‘误把 oracle 合进 main 或打进 runtime 包’的概率。它不是访问控制。只要 oracle 对象存在于本机 `.git` 中，任何同用户进程（含开发者使用的 AI 助手）都能读取。按 S0+，test oracle 不应以任何形式（工作区、`.git`、缓存）出现在 agent 开发机上。”

### 1.4 GitHub branch protection / rulesets 能否限制“读”

**不能。** 它们只管推送、合并、删除、强推、必需检查和必需审查，不管读。私有仓库的所有分支对以下人员和进程可读：

- owner 和所有协作者（含 Read 角色）；
- 组织 owner，以及按组织基础权限或团队授权的成员；
- 已安装且有 contents 权限的 GitHub App；
- 仓库内任一 workflow（`GITHUB_TOKEN` 默认可读整个仓库）；
- deploy key、上述人员的 PAT、Codespaces。

另外：**GitHub Free 下，私有仓库不能使用 branch protection 和 rulesets（需要 Pro/Team，属于付费项）**。学生可以通过 GitHub Student Developer Pack 免费获得 Pro。请以 GitHub 当前计划说明为准。

### 1.5 各渠道的泄漏方式

| 渠道 | 泄漏方式 |
|---|---|
| PR | 误开 `oracle → main` 的 PR，网页直接渲染 diff。即使关闭 PR 或删除分支，`refs/pull/N/head` 仍保留对象，清理需要找 GitHub Support |
| Actions | `actions/checkout` 设了 `fetch-depth: 0` 会取全部分支；任一 workflow 可以用 token checkout oracle 分支；`cat`/`head` 或测试失败时打印数据会进日志；`upload-artifact` 上传了整个目录；缓存 |
| fork | 公开仓库 fork 时可以取消勾选“只复制默认分支”；fork 网络共享对象库，已知存在“按 SHA 从 fork 网络访问已删除对象”的情况。私有仓库 fork 在权限撤销后通常会被删除，但本地 clone 不受影响 |
| Git LFS | LFS 对象与仓库同权限；`git lfs fetch --all` 会拉所有分支的对象；删除分支**不会**删除 LFS 对象（需要删除仓库或找 Support）；超出免费额度要付费；release 源码包默认不含 LFS 对象 |
| submodule | `.gitmodules` 暴露私有仓库 URL；`--recursive` clone 或 CI 中有权限的 token 会自动拉取；普通用户没有权限会导致 clone 报错；子模块仓库如果被误设为公开，就整体泄漏 |
| release artifact | 公开仓库的 release 全世界可下载；tag 打在含 oracle 的提交上时，**自动生成的 Source code zip/tar 包含整棵树，且无法移除**；`gh release upload dist/*` 这类通配上传会把 eval/oracle 包一起传上去；release notes 里可能贴了分数明细 |

### 1.6 不用分支时的结构比较

| 方案 | 隔离效果 | 代价 | 适用阶段 | 评价 |
|---|---|---|---|---|
| A. 单仓库 + oracle 分支 | 弱（见上） | 低 | 不推荐 | 违反 S0+ |
| B. **两个仓库**：代码仓库（私有，结课后可转公开）+ `dq-data-private`（私有，仅数据组） | 中：agent 侧账号不加入数据仓库，本机就不会有 test oracle | 多维护一个仓库；需要约定版本引用 | **现在** | **推荐** |
| C. monorepo（代码）+ 数据完全在库外（release asset、网盘、数据组本机），通过 lock 文件引用 | 中到强：Git 历史永不含数据 | 需要下载脚本和哈希校验；数据不能用 `git log` 追溯（靠 manifest 和 changelog 替代） | 现在 | 推荐，可与 B 组合：B 存 oracle，C 方式分发 public bundle |
| D. submodule 指向私有数据仓库 | 中，但容易被 `--recursive` 误拉 | 学习成本高，普通用户 clone 体验差，CI 需要额外 token | 不推荐 | 收益不大于 B+C |
| E. release artifact 分发数据 | 取决于 release 在哪个仓库、是否公开 | 需要构建流程；源码包陷阱 | public bundle 可用 | **oracle 永不走 release** |

推荐组合是 B + C：

- 代码仓库只放代码、合成样例和 `data/data.lock.json`；
- public bundle（含噪输入，无答案）作为数据仓库或代码仓库的 release asset，由 lock 文件按版本加 sha256 引用；
- test oracle 只放在数据私有仓库或数据组本机；
- validation oracle 按 S0+，可以拷到 agent 机的 `private/`，该目录位于仓库外，只由宿主评测脚本读取。

成本方面：GitHub Free 的私有仓库无限制，协作者也无限制，不需要付费。branch protection 例外，见 1.4。

### 1.7 如果坚持一个仓库：最小防呆措施

前提声明：以下措施只能降低误操作概率。所有有仓库权限的人仍可读 oracle。agent 侧本机若 fetch 了 oracle，就不再满足 S0+。

| 项 | 建议 |
|---|---|
| 可见性 | 私有，并书面约定“永不转公开”。如果结课需要公开，就新建一个干净仓库，只推 main 的新历史 |
| oracle 分支 | 用 `git checkout --orphan oracle-data` 建无共同祖先的孤儿分支，**永不合并**；命名醒目，如 `ORACLE-DO-NOT-MERGE` |
| 规则（需 Pro/Team 或学生 Pro） | main 禁止直推、要求 PR 和 CI 通过；oracle 分支只允许数据组推送 |
| agent 侧 clone | `git clone --single-branch --branch main --no-tags`，并检查 `git config remote.origin.fetch` 只含 main |
| 目录 | 工作树中**永远没有** `private/`、`oracle/` 目录；`workspace/` 放在仓库外 |
| `.gitignore` | 见 3.4（作用有限：`git add -f` 可以绕过） |
| CI 泄漏检查 | 见 3.5、3.6；额外检查 `git rev-list --max-parents=0 HEAD` 只有 1 个根提交，出现第二个根说明 oracle 被合进来了 |
| workflow | 禁止 `fetch-depth: 0`；禁止 checkout 非触发 ref；设置 `permissions: contents: read` |
| 发布 | tag 只能打在 main 上；从 `git archive` 构建；release 只上传白名单文件名 |
| 事故处理 | 一旦 oracle 进入 main 或被推到公开位置，**重新生成 test 集**，再考虑 `git filter-repo` 和联系 Support 清理 |

---

## 2. 分发布：带测试 / 不带测试（4.2）

### 2.1 Profile 设计

| Profile | 对象 | 包含 | 不包含

