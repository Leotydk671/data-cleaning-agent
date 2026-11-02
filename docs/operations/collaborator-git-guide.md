# 协作者 Git 与 PR 操作手册（防误操作版）

> **版本**：2026-11-01。本手册面向 `data-quality-agent` 代码仓库；仓库当前私有，结课后转公开。

> **读者**：本仓库的合作者（代码审阅、少量开发）。
> **目的**：把日常操作变成固定流程，避免误改 `main`、误删分支、误提交数据或密钥。
> **用法**：把本文直接发给合作者；如果对方打算让自己的 AI 助手执行，连同第 9 节的“给 AI Agent 的启动提示词”一起发。本手册不授予任何权限，实际权限以 GitHub 设置和负责人当次确认为准。
>
> 本文是操作规则，不替代 `docs/operations/team-workflow.md`（协作背景）和 `docs/development/00-project-handbook.md`（项目总览）。三者冲突时，以仓库负责人当次确认的规则为准。

---

## 读前：术语速查

| 词 | 人话解释 |
| :--- | :--- |
| 仓库（repository） | 带完整版本历史的项目文件夹。`.git/` 保存历史，不要手动改、移动或删除。 |
| 远程（remote）/ `origin` | GitHub 上的那份仓库。`origin` 是默认给它起的名字。 |
| `origin/main` | 本地记录的“远程 `main` 最后一次同步到的位置”，不会自动实时刷新。 |
| `main` | 主线分支。本项目把 `main` 当作可交付、可发布的状态，只通过 PR 更新。 |
| 分支（branch） | 从某个提交分出来的独立工作线。自己的改动放在自己的分支，不直接动 `main`。 |
| 提交（commit） | 本地的一次带说明的快照。提交后还可以继续修改并产生新提交。 |
| 暂存区（staging area / index） | `git add` 把文件放进“下一次提交包含什么”的清单。 |
| 工作区（working tree） | 当前磁盘上的文件。没有提交的改动都在这里。 |
| `push` | 把本地提交上传到远程分支。 |
| `fetch` / `pull` | `fetch` 只下载远程信息；`pull` 通常是下载后再合并到当前分支。 |
| `--ff-only` | 只允许“快进”合并；两边分叉时直接失败。用它避免无意生成合并提交。 |
| PR（Pull Request） | 在 GitHub 上请求“把我这个分支合进 `main`”，同时提供 diff、讨论和检查结果。 |
| diff | 两个版本之间的具体增删行。审阅时真正要看的东西。 |
| 审阅 / Approve / Request changes | 审阅是读 diff 并给意见；Approve 是批准；Request changes 是明确要求先改。 |
| CI | Continuous Integration，自动检查。本项目用 GitHub Actions 在 Windows 和 Ubuntu 上跑 Python 测试、Node 测试与仓库策略检查。 |
| 合并（merge） | 把 PR 的改动并入 `main`。本项目只由负责人执行。 |
| 冲突（conflict） | Git 无法自动判断两处改动该保留哪个。必须人工处理，不能猜。 |
| force push | 用本地历史强行覆盖远程历史，可能让别人的提交消失。禁止。 |
| `rebase` | 改写提交在历史中的位置。共享分支上会改变别人的历史，禁止。 |
| `reset --hard` | 把工作区和分支指针强行退到某个提交；未提交改动会丢。禁止。 |
| detached HEAD | 当前不在任何分支上，而是在某个提交上。此时提交容易丢；先 `git switch -` 回到原分支。 |
| SHA | 提交的唯一编号，例如 `9ecd6da`。用它精确定位版本，不要凭“最新那个”猜。 |
| 分支保护 / Ruleset | GitHub 对 `main` 设的门禁：必须走 PR、有人批准、CI 通过，并禁止强推和删除。 |
| oracle | 评测答案（如注入噪声前的干净数据）。绝不进代码仓库、Agent 工作区或公开日志。 |
| fixture | 测试用的小型、合成、可公开样本。只有 `tests/fixtures/` 下的 CSV 允许进仓库。 |

> **术语边界**：本手册的 review 指 GitHub 的“审阅 PR”，不是智能体自主性档位 `review`。两者同名但无关，后者见 `docs/concepts/02-canonical-terms.md`。

---

## 0. 先记住六条

1. **`main` 是只读主线**：任何人都不直接 push 到 `main`，所有改动走“分支 + PR”。
2. **只有负责人合并 PR**：合作者负责审阅、批准或要求修改；不要点 `Merge pull request`。
3. **不碰历史**：不 `force push`、不 `rebase` 共享分支、不 `reset --hard`、不 `git clean -fdx`。
4. **不提交数据和密钥**：`*.csv`、`workspace/`、`private/`、`.env`、`.secrets/`、真实 oracle 一律不进仓库。
5. **不确定就停**：遇到冲突、权限错误、push 被拒、看不懂的 diff，先发 `git status` 问负责人，不要猜。
6. **批准前必须看两样**：`Files changed` 里的实际 diff，以及 CI 是否全绿；不能只看标题就点 Approve。

---

## 1. 角色与权限

| 角色 | 能做什么 | 不要做什么 |
| :--- | :--- | :--- |
| 仓库负责人 | 合并 PR、改仓库设置、处理历史问题 | 不替合作者写审阅意见 |
| 合作者（Collaborator） | 拉代码、建自己的分支、push 自己的分支、开 PR、审阅别人的 PR、批准或要求修改 | 不直接 push `main`；不合并 PR；不删别人的分支；不改仓库设置 |
| CI（GitHub Actions） | 在 Windows 和 Ubuntu 上跑测试 | CI 绿不等于代码一定对，仍要人看 diff |

两条硬规则：

- **作者不能批准自己的 PR**。所以负责人写的 PR 必须由合作者批准。
- **批准后如果作者又 push 了新提交，旧批准可能自动失效**（仓库启用了 stale approval dismissal）。需要重新审阅、重新批准。

### 1.1 第一次进入仓库

1. 不要下载 ZIP 后修改再发文件。ZIP 没有版本历史，无法审阅、无法回溯，也无法合并。
2. 在 GitHub 仓库首页点击绿色的 **Code**，复制 clone 地址。已经配置 SSH 的人可用 `git@...` 地址；没有配置的人用 `https://...` 地址，按 Git Credential Manager 的提示在浏览器登录即可。
3. 在准备放项目的上一级目录执行：

```powershell
git clone <clone 地址>
Set-Location data-quality-agent
git status --short --branch
git remote -v
```

正常情况下，`git status` 会显示类似 `## main...origin/main`。如果它下面没有别的文件行，说明工作区干净。`git remote -v` 应显示 `origin` 指向正确仓库。

4. 第一次提交前，在自己克隆出来的仓库里设置提交身份。**不要加 `--global`**，避免影响你电脑上的其它项目：

```powershell
git config user.name "<你的名字>"
git config user.email "<你的 GitHub 邮箱>"
```

### 1.2 第一次遇到认证或权限错误

- 提示 `Permission denied (publickey)`：SSH key 没配好。停下来问负责人，不要关闭 SSL 校验，也不要把 token 写到命令里发给别人。
- 提示 `Authentication failed` / `Invalid username or token`：HTTPS 认证没配好。不要继续反复试密码；先确认 GitHub 邀请已接受，再让 Git Credential Manager 重新登录。
- 提示 `403`、`not found`、看不到仓库：先确认自己已经接受 Collaborator 邀请。如果邀请过期，请负责人重发。
- **不要把 Personal Access Token、SSH 私钥、登录截图或密码贴到 PR、Issue、聊天群或 AI 对话里。**

---

## 2. 日常开发流程（从拉代码到合并）

下面命令都在仓库根目录执行。`<...>` 是占位符，换成实际名字。

### 第 0 步：切换前先确认工作区干净

```powershell
git status --short --branch
git branch --show-current
```

如果 `git status` 除了第一行 `## ...` 之外还有任何文件行，说明有未提交改动。此时不要直接 `git switch main`：改动可能被带到 `main`，也可能让你切不过去。先停，说明这些改动属于哪个任务，再问负责人应该先提交、保留还是处理。

### 第 1 步：同步 `main`

```powershell
git switch main
git pull --ff-only
```

如果 `git pull --ff-only` 失败，说明本地 `main` 和远程分叉了。**停下来**，把 `git status` 和 `git log --oneline -5` 发给负责人，不要自己 `reset`。

### 第 2 步：从 `main` 建自己的分支

```powershell
git switch -c feat/short-description
```

命名规则见第 3 节。分支名用小写英文、短横线，不用中文和空格。

### 第 3 步：改代码

只改本任务相关的文件。不要“顺手”格式化整个仓库、重命名无关文件、升级依赖。改动越大，审阅越难，出错越难查。

### 第 4 步：提交前检查

```powershell
git status
git diff --stat
git diff
```

确认三件事：

1. 改动列表里没有你不想提交的文件；
2. 没有 `*.csv`、`workspace/`、`private/`、`.env`、`.secrets/`、`node_modules/`、`.conda/`、`.tools/`、`learning/`；
3. 没有把别人的改动混进来。

### 第 5 步：只添加明确的文件

```powershell
git add path/to/file1 path/to/file2
git diff --cached
```

**不要用 `git add .` 或 `git add -A`**。这两个命令会把当前目录下所有意外文件一起加进去，是初学者最常见的误操作。

### 第 6 步：提交

```powershell
git commit -m "feat(scope): short summary"
```

提交信息规则见第 3 节。一个提交只做一件事；不要把“改功能 + 改文档 + 格式化”混在一个提交里。

### 第 7 步：推送自己的分支

```powershell
git push -u origin feat/short-description
```

只推自己的分支。**永远不要** `git push origin main`，也不要用 `--force`。

### 第 8 步：开 PR

在 GitHub 页面点 `Compare & pull request`，或者在推送后打开 GitHub 给出的链接。

PR 里至少写清楚：

- **做了什么**：一两句话；
- **为什么**：解决什么问题；
- **怎么验证**：跑了哪些测试，或为什么不需要测试；
- **风险/边界**：没做完的部分、已知限制。

标题格式：`type(scope): summary`，例如 `fix(parser): handle empty dates`。

### 第 9 步：等 CI

PR 页面会显示检查项。当前仓库会在 **Windows** 和 **Ubuntu** 上各跑一次 Python 测试和仓库策略检查。具体检查项以 PR 页面为准；push 和 PR 可能各触发一轮。等全部变绿再请人批准；CI 红的时候不要批准，也不要合并。

### 第 10 步：合作者审阅

审阅步骤见第 5 节。合作者只做 `Approve` 或 `Request changes`，不点合并。

### 第 11 步：负责人合并

负责人确认“CI 全绿 + 至少 1 个批准 + 没有未解决的 Request changes”后，点 `Merge pull request`。

### 第 12 步：合并后清理

合并后可以删掉自己的远程分支（GitHub 页面的 `Delete branch`），然后本地：

```powershell
git switch main
git pull --ff-only
git branch -d feat/short-description
```

如果 `git branch -d` 提示“未合并”，不要用 `-D` 强删；先确认这个分支是不是真的已经合并。

---

## 3. 分支名与提交信息

### 3.1 分支名

| 类型 | 格式 | 例子 |
| :--- | :--- | :--- |
| 新功能 | `feat/<short>` | `feat/date-parser` |
| 修 bug | `fix/<short>` | `fix/empty-cell-crash` |
| 文档 | `docs/<short>` | `docs/git-guide` |
| 测试 | `test/<short>` | `test/verify-assertions` |
| 杂项 | `chore/<short>` | `chore/ci-cache` |

要求：小写英文、数字、短横线；不要用中文、空格、`#`、`@`。

### 3.2 提交信息

格式：

```text
type(scope): summary

optional body
```

常用 `type`：`feat`、`fix`、`docs`、`test`、`chore`、`refactor`。

例子：

```text
feat(cli): require preview hash before approval
fix(bridge): return domain errors unchanged
docs(ops): add collaborator git guide
```

不要写“update”“fix bug”“改了一下”这种看不出内容的提交信息。

---

## 4. 禁止操作清单

这一节不是“建议”，而是本项目的硬规则。看到不认识的命令，尤其包含 `force`、`hard`、`clean`、`delete`、`-D` 的命令，先不要执行。

### 4.1 会改写历史或删除本地内容的命令

| 禁止的操作 | 可能造成什么 | 应该怎么做 |
| :--- | :--- | :--- |
| `git push origin main` | 绕过 PR 和审阅，直接改主线；分支保护也可能直接拒绝 | 只推自己的分支，开 PR |
| `git push --force` / `--force-with-lease` | 覆盖远程历史，别人已拉取的提交可能消失 | 停下来，把 `git status` 和错误发给负责人 |
| 对共享分支执行 `git rebase` | 改写提交历史，导致别人的分支无法正常合并 | 不要 rebase；同步问题交给负责人判断 |
| `git reset --hard` | 未提交改动直接丢失，当前分支位置被强行移动 | 不要执行；先说明你想撤销什么 |
| `git clean -fd` / `git clean -fdx` | 删除所有未跟踪文件，包括你还没提交的工作 | 只手动删除你确认过的具体文件 |
| `git restore .` / `git checkout -- .` | 覆盖当前目录下所有未提交修改 | 只对明确文件使用 `git restore --staged <file>` 取消暂存；内容恢复先问 |
| `git add .` / `git add -A` | 把日志、数据、缓存、别人的文件一起加进提交 | 在 `git status` 中逐个确认，再 `git add <明确路径>` |
| `git add -f` / `git add --force` | 强制加入被 `.gitignore` 挡住的敏感文件 | 不要使用；被忽略的文件先按第 7 节判断，不能靠 `-f` 绕过 |
| `git commit --amend` | 改写最近一次提交；若已 push，会和远程分叉 | 没有负责人明确要求时不要用 |
| `git branch -D <name>` | 强制删除“尚未合并”的分支，提交可能找不回 | 只在确认已合并后用 `git branch -d`；提示未合并就停 |
| `git push origin --delete <branch>` | 删除远程分支 | 只允许删自己刚合并的分支，且优先用 GitHub 页面的 `Delete branch` |
| `git stash drop` / `git stash clear` | 丢弃暂存的未提交改动 | 不要清理；先问负责人是否需要保留 |
| 自行 `git stash` 后切换分支 | 改动被藏起来，容易忘记或产生冲突 | 先把当前改动处理清楚；不要用 stash 当“临时清空”工具 |
| `git rm -r` | 批量删除已跟踪文件并暂存删除 | 只删除任务明确要求删除的具体文件 |

### 4.2 不要自行改 GitHub 设置

合作者不要操作以下页面或按钮：

- **`Merge pull request`**：合并只能由负责人执行。
- **`gh pr merge` 或任何自动合并命令**：效果等同于点合并按钮，同样禁止。
- **Settings → Rulesets / Branches**：会改变 `main` 的保护规则。
- **Settings → Collaborators**：会增减仓库成员和权限。
- **Settings → Secrets and variables / Actions**：可能影响 CI 和密钥。
- **Settings → Webhooks / Deploy keys / Integrations**：会引入外部写入通道。
- 仓库可见性（public/private）、仓库转移、删除仓库。
- 删除别人的分支、tag、Release，或修改别人的 PR 标题/描述。

如果任务确实需要改 `.github/workflows/`、`scripts/check_repo_policy.py` 或 `.gitignore`，必须由负责人在任务里明确写出。原因是这些文件控制“什么能进仓库”和“CI 检查什么”，改错等于把门禁关掉。

### 4.3 不要提交的内容

不要把下面任何东西提交到代码仓库：

- 真实数据、清洗后的答案、带噪全量数据、oracle、噪声日志、seed、行映射；
- `*.csv`（除 `tests/fixtures/` 下的合成测试样本）、`*.parquet`、数据库文件；
- `workspace/`、`private/`、`runs/`、模型缓存、浏览器缓存；
- `.env`、`.secrets/`、token、cookie、SSH 私钥、云服务密钥；
- 含 token 的日志、终端截图、请求抓包、内部地址；
- `node_modules/`、`.conda/`、`.tools/`、`.pytest_cache/`、`__pycache__/`；
- 与本次任务无关的大文件或二进制文件。

详细判断标准见第 7 节。

---

## 5. 审阅 PR（合作者最常做的写操作）

### 5.1 进入正确的 PR

1. 打开仓库首页，点顶部的 **Pull requests**。
2. 点 PR 的**标题文字**进入详情页。绿色/紫色的 `Open` 只是状态标签，不是按钮。
3. 先看 **Conversation**：标题、描述、作者、目标分支是否是 `main`、有没有未解决评论。
4. 再点 **Files changed**：这里才是实际 diff。

### 5.2 提交审阅意见

在 `Files changed` 页面右上角：

1. 点 **Review changes**；
2. 选择 **Approve**（批准）或 **Request changes**（要求修改）；
3. 写清楚理由，尤其是 `Request changes`；
4. 点 **Submit review**。

注意：

- 只选 **Comment** 不会形成批准，PR 仍然没有 approval。
- 作者不能批准自己的 PR，所以按钮变灰是正常的。
- 如果 `Approve` / `Request changes` 都不可点，依次检查：是不是自己的 PR、是否登录了正确账号、是否已接受 Collaborator 邀请、是否已经有未提交的 review。
- **不要点 `Merge pull request`。** 批准之后由负责人合并。

### 5.3 批准前至少检查什么

按下面顺序看，不要只看标题：

1. **范围**：`Files changed` 里的文件是否都属于这个任务；有没有几百个文件、整仓格式化、无关依赖升级。
2. **敏感内容**：有没有数据文件、`.env`、token、真实路径、内部地址、日志、oracle 或噪声信息。
3. **逻辑**：重点看删除、覆盖、文件写入、网络请求、命令执行、审批绕过、路径拼接；看不懂就问，不要装懂。
4. **测试**：PR 描述是否说明跑了什么；新增行为是否有测试；测试是否只“看起来像”。
5. **CI**：页面底部检查是否全部通过。当前 CI 覆盖 Python 测试、Node 测试和仓库策略；仍未覆盖真实模型调用和桌面端行为，CI 绿不等于代码一定正确。
6. **未解决讨论**：有 `Request changes` 或未解决 conversation 时不要批准。

审阅意见要可执行，例如：

- `src/foo.py:42：这里把用户输入直接拼进路径，可能逃出 workspace；请加规范化后的前缀检查。`
- `docs/...:18：这段说“已实现”，但代码里还没有对应测试；请改成“设计”或补证据。`

### 5.4 批准之后又出现新提交

仓库启用了“新提交使旧批准失效”。作者再 push 后：

- 旧批准可能自动变成 stale；
- 合作者需要重新看新增 diff，并重新 `Approve`；
- 负责人不能把“之前批过”当作“现在也批过”。

如果 PR 被 `Request changes`，作者应继续在同一分支修复并 push；不要关掉 PR 重开，除非负责人要求。

### 5.5 合并冲突

PR 页面提示 `This branch has conflicts that must be resolved` 时：

- 不要在网页上凭感觉点“Resolve conflicts”；
- 不要本地执行 `git rebase`、`git reset --hard` 或强制推送；
- 把冲突文件列表、`git status` 和截图发给负责人，由负责人决定由谁处理。

---

## 6. 出问题时的停机与恢复规则

### 6.1 先收集现场，不要先“修”

任何时候觉得状态不对，先停止操作，在仓库根目录运行：

```powershell
git status --short --branch
git branch --show-current
git log --oneline --decorate -5
git remote -v
```

然后把**完整输出**和报错文字发给负责人。截图也可以，但要先遮住 token、邮箱、内部路径等敏感信息。

`git status --short` 的常见符号：

| 显示 | 意思 |
| :--- | :--- |
| `## main...origin/main` | 当前在 `main`，且本地记录的远程主线是 `origin/main` |
| `## feat/x...origin/feat/x [ahead 1]` | 本地比远程多 1 个提交，尚未 push |
| `[behind 2]` | 远程比本地多 2 个提交，需要同步 |
| `[ahead 1, behind 2]` | 两边分叉，必须先停下来判断，不能强推 |
| ` M file` | 工作区改了但还没暂存 |
| `M  file` | 已暂存，下一次 commit 会包含 |
| `A  file` | 新文件已暂存 |
| `?? file` | 未跟踪文件，尚未纳入 Git |

### 6.2 不要用“多试几个命令”来赌

AI 助手最常见的危险行为，是在不知道仓库状态时连续执行 `pull`、`reset`、`clean`、`rebase`、`force push`。本项目明确禁止这种试错。正确顺序是：

1. 停止；
2. 收集上面的现场；
3. 说明你原本想做什么；
4. 等负责人给出**一条**明确命令；
5. 执行后再次报告 `git status`。

### 6.3 常见错误对照表

| 现象 | 不要做什么 | 正确做法 |
| :--- | :--- | :--- |
| `git pull --ff-only` 失败，提示 `not possible to fast-forward` | 不要改成 `git pull`、`git pull --rebase` 或 `reset --hard` | 说明本地 `main` 与远程分叉；发 `git status` + `git log --oneline -5` 给负责人 |
| `push` 被拒，提示 `non-fast-forward` / `fetch first` | 不要 `--force`，不要 `--force-with-lease` | 先 `git fetch origin`，再发状态给负责人；由负责人判断如何同步 |
| `push` 被拒，提示 `protected branch` / `GH006` | 不要尝试换 token、换账号或强推 | 你正在直接推 `main`；改为自己的分支并开 PR |
| 合并出现 `CONFLICT` | 不要 `git checkout --theirs .`，不要删冲突标记后猜 | 停下，保留现场，发冲突文件列表和 `git status` |
| 误把文件加入暂存区，还没 commit | 不要 `git restore .` | 用 `git restore --staged <具体文件>` 取消暂存；工作区内容不会丢 |
| 已经 commit 了不该提交的文件，还没 push | 不要自行 `reset --hard` 或 `rebase` | 停下，说明提交 SHA 和文件；让负责人决定如何撤回 |
| 已经 push 了密钥或真实数据 | 不要只在下一个提交里删掉；历史里仍然有 | 立即停止扩散，立刻通知负责人并吊销/轮换密钥；历史处理只由负责人做 |
| 在错误分支上改了文件 | 不要 reset，不要复制粘贴覆盖 | 先 `git status`，说明当前分支和目标分支；让负责人判断能否安全切换 |
| 出现 `HEAD detached at ...` | 不要在这个状态继续 commit | 工作区干净时执行 `git switch -` 回到原分支；有未提交改动就先停 |
| `git branch -d` 提示 `not fully merged` | 不要改用 `-D` | 发分支名和 `git log --oneline <branch> -5`，确认是否真的已合并 |
| `Permission denied` / `Authentication failed` | 不要把 token 写进命令或文档，不要关闭 SSL | 检查邀请、SSH key 或 Git Credential Manager；仍失败就找负责人 |
| 文件出现大量“整文件改动” | 不要直接提交 | 可能是换行符或编码变化；先发 `git diff --stat`，不要改 `.gitattributes` |

### 6.4 误操作之后的底线

- 不确认的提交，不要 push。
- 已经 push 的危险内容，不要靠“再提交一次删除”解决。
- 不删除 `.git/` 目录，不重新 clone 覆盖现场；那会把证据一起丢掉。
- 不把“修好了”当作结论，必须给出新的 `git status`、测试结果和 diff 范围。

---

## 7. 数据与密钥红线

### 7.1 本仓库只放什么

允许进入代码仓库的：

- 源代码、测试代码、文档、配置模板；
- `tests/fixtures/` 下的小型、合成、可公开测试数据；
- 不含秘密的示例配置，例如 `data.lock.example.json`；
- 与代码行为直接相关的小型文本夹具。

不允许进入代码仓库的：

| 类别 | 例子 | 正确处理 |
| :--- | :--- | :--- |
| 真实数据 | 原始 CSV、清洗后数据、带噪全量数据 | 放数据组私有仓库或共享盘，不进代码仓库 |
| 答案 | oracle、clean 数据、gold label、期望输出 | 只放评测环境；绝不进 Agent 机器或 Git 历史 |
| 噪声信息 | `noise_log.csv`、seed、行映射、注入参数 | 只放 private bundle |
| 凭据 | `.env`、API key、token、cookie、SSH 私钥 | 本机环境变量或密钥管理器；泄露后立即轮换 |
| 运行产物 | `workspace/`、`runs/`、日志、缓存、数据库 | 留在本机；必要时另行归档 |
| 大文件 | 模型权重、压缩包、视频、超大二进制 | 先问负责人，使用专用存储，不塞进普通 Git |

### 7.2 `.gitignore` 不是保密措施

`.gitignore` 只影响“普通 `git add` 会不会自动加入文件”，不等于文件安全：

- 被忽略的文件仍然在你的磁盘上；
- 有仓库读权限的人可以读所有分支和提交历史；
- **Git 分支不是隔离 oracle 的手段**；
- 文件一旦进入历史，即使下一个提交删除，旧提交里仍然能取回。

所以 oracle、private bundle、噪声日志必须物理上不放在 Agent 机器和本仓库，而不是“放在另一个分支”。

### 7.3 提交前的自动检查

仓库有 `scripts/check_repo_policy.py`。当前它会拒绝：

- 路径中出现 `oracle`、`gold`、`answers`、`expected`、`private` 等目录名；
- 非 `tests/fixtures/` 下的 `.csv` / `.parquet`；
- 超过 1 MB 的已跟踪文件；
- 检测到多个根提交（可能把 oracle 历史合进来了）。

提交前运行：

```powershell
git diff --cached --name-only
git diff --cached
& .\.conda\python.exe scripts\check_repo_policy.py
```

如果检查失败，不要把检查脚本改松。先把对应文件从暂存区移除，再问负责人这个文件应该放哪里。

### 7.4 不确定某个文件能不能提交

先运行：

```powershell
git check-ignore -v <path>
Get-Item <path> | Select-Object FullName,Length
```

然后把路径、大小、来源和用途发给负责人。**“它是测试数据”不是自动豁免理由；只有合成、可公开、足够小的 fixture 才可以。**

---

## 8. 权限边界

### 8.1 谁能做什么

| 动作 | 负责人 | 合作者 | 说明 |
| :--- | :---: | :---: | :--- |
| 拉代码、建自己的分支 | 是 | 是 | 从最新 `main` 起分支 |
| 修改代码、提交、push 自己的分支 | 是 | 是 | 不得直接 push `main` |
| 开 PR | 是 | 是 | 目标分支必须是 `main` |
| 审阅别人的 PR | 是 | 是 | 作者不能批准自己的 PR |
| 批准 / 要求修改 | 是 | 是 | `Comment` 不算批准 |
| 合并 PR | 是 | 否 | 只由负责人操作 |
| 改 Rulesets / Collaborators / Secrets | 是 | 否 | 合作者需要时先提出理由 |
| 删除别人的分支、tag、Release | 是 | 否 | 自己的分支合并后可删 |
| 改写 Git 历史 | 是 | 否 | 仅负责人在事故处理时评估 |

### 8.2 Collaborator 权限的含义

个人私有仓库里的 Collaborator 是**写权限**，不是“只读旁听”：

- 对方可以推自己的分支；
- 对方可以开 PR；
- 对方的权限不只限于某一个文件或某一条分支；
- `main` 的 Ruleset 只能阻止直接改写主线，**不能阻止对方读取仓库内容**。

因此：

- 不要把不该读代码或数据的人加为 Collaborator；
- 不要把 oracle 放进这个仓库，再指望“只给某个人看某个分支”；
- 如果确实需要只读权限，应改用 GitHub Organization 和 Team 权限；这是负责人需要重新设计的设置，不是合作者自行处理。

### 8.3 网页编辑的陷阱

在 GitHub 网页上点铅笔图标编辑文件时，页面底部通常有两种选择：

- `Commit directly to the main branch`：**不要选**；即使被 Ruleset 挡住，也不应该养成习惯；
- `Create a new branch for this commit and start a pull request`：只有在负责人明确同意、且你确认目标分支和文件名时才使用。

网页编辑适合改一行文档、修错别字；不适合改代码、移动文件、解决冲突或批量重构。

### 8.4 需要更高权限时

不要自己尝试提权、换账号、使用负责人的 token 或修改仓库设置。正确做法是向负责人说明：

1. 你要完成什么任务；
2. 现在被哪条规则挡住；
3. 需要的是“写分支”“审阅”还是“管理设置”；
4. 为什么当前权限不够。

负责人确认后再操作。权限变更必须留下文字记录，不能只在口头说一句。

---

## 9. 给 AI Agent 的启动提示词

合作者可以让自己的 AI 助手执行操作，但**必须先把规则交给它**。下面两段可以直接复制；尖括号内容由人类填写。

### 9.1 开发 / 修改任务

```text
你是本仓库的代码协作 Agent。请先阅读仓库根目录的
docs/operations/collaborator-git-guide.md，并严格遵守。若本地还有 AGENTS.md
或其它更具体的项目说明，也要一起遵守；冲突时以更严格、更具体的人类指令为准。

本次任务：
- 仓库：<仓库地址或“当前已 clone 的目录”>
- 任务目标：<用一两句话说明要改什么>
- 允许修改的文件/目录：<明确范围；没有就写“仅与本任务直接相关的文件”>
- 验收方式：<命令、测试或人工检查点>
- 本次授权：<只改代码 / 允许本地 commit / 允许 push 自己的分支>
- 目标分支：<通常是从 main 新建的 feat/...、fix/...、docs/...>

开始前必须做：
1. 确认当前目录是仓库根目录；
2. 运行 git status --short --branch、git branch --show-current、git remote -v；
3. 把当前分支和工作区状态报告给人类；
4. 如果工作区有未提交改动、状态看不懂，立即停下来问人类，不要自行清理。
   工作区干净但任务需要独立分支时，按下面的分支流程新建分支；不要在 main 上直接修改。

硬规则：
1. 永远不要直接 push main，不要合并 PR，不要改 GitHub 仓库设置。
2. 禁止 git push --force、--force-with-lease、git rebase、git reset --hard、
   git clean -fd、git clean -fdx、git restore .、git checkout -- .。
3. 禁止 git add . 和 git add -A；只能 git add 明确文件路径。
4. 禁止 git commit --amend、git branch -D、git stash clear/drop、批量 git rm -r。
5. 不提交任何真实数据、CSV/Parquet（tests/fixtures/ 的合成夹具除外）、
   workspace/、private/、runs/、.env、.secrets/、token、cookie、私钥、
   oracle、噪声日志、seed、日志或含敏感信息的截图。
6. 不修改 .github/workflows/、scripts/check_repo_policy.py、.gitignore，
   除非本次任务明确要求。
7. 不自行升级依赖、不全局安装包、不修改全局 git config、不关闭 SSL 校验。
8. 不修复与本任务无关的失败；发现无关问题只报告。
9. 没有真实运行过的测试，不得声称通过；不能运行就明确写“未运行及原因”。
10. 不把 token、密钥、内部路径或大段私有数据放进提交、日志或最终回答。

分支与同步：
- 需要新分支时，先确认工作区干净，再执行 git switch main 和 git pull --ff-only，
  然后 git switch -c <分支名>。
- git pull --ff-only 失败时立即停止，不改成普通 pull、不 rebase、不 reset。
- push 被拒时立即停止，不强制推送；把 git status 和报错原样报告。

修改与验证：
- 先读相关代码和测试，保持现有风格，改动尽量小。
- 只改任务范围内的文件；不要整仓格式化或重命名无关文件。
- 运行与改动最相关的测试；若可行，再运行仓库策略检查。
- 提交前运行 git status、git diff --stat、git diff，并检查暂存区。

提交与推送：
- 未获得“允许本地 commit”的授权时，只修改和验证，不提交。
- 未获得“允许 push 自己的分支”的授权时，不 push。
- commit 信息使用 type(scope): summary，例如 feat(cli): add status command。
- 只 push 当前任务分支，使用 git push -u origin <当前分支>。

必须停下来问人类的情况：
- 工作区不干净、当前分支不对、pull/push 被拒、出现合并冲突；
- 需要删除或覆盖文件、需要改写历史、需要 force push；
- 发现疑似密钥、真实数据、oracle 或无关大文件；
- 测试失败原因不明，或修复需要扩大任务范围；
- 不确定某个文件是否应该提交；
- 任何规则之间看起来冲突。

最终回答必须包含：
1. 改了哪些文件（逐个列出）；
2. 实际运行了哪些命令/测试，结果是什么；
3. 哪些内容只是推断、没有验证；
4. 当前 git status 和分支；
5. 需要人类确认的问题；
6. 如果没有提交或 push，明确说明。
```

### 9.2 只读审阅任务

```text
你是本仓库的只读审阅 Agent。你的任务不是改代码，也不是替人类批准或合并。

请先阅读 docs/operations/collaborator-git-guide.md，然后检查：
- PR 链接或编号：<PR URL / 编号>
- 目标分支：应为 main
- 作者声称做了什么：<PR 标题和描述>

只读规则：
1. 不修改文件、不 commit、不 push、不 checkout 别人的分支到工作区、
   不执行 git reset / clean / rebase / force push。
2. 可以运行 git fetch origin 和只读的 git diff / git log / git show；
   如果这些命令会改变工作区，先停下来问人类。
3. 不替人类点 Approve、Request changes 或 Merge；只给出建议和证据。

审阅顺序：
1. 看 PR 描述是否说清“做了什么、为什么、怎么验证、已知风险”；
2. 看文件范围是否与任务一致，有没有无关改动；
3. 查敏感内容：真实数据、oracle、noise_log、seed、密钥、token、
   .env、日志、内部地址、超大文件；
4. 查危险代码：删除/覆盖、文件写入、路径拼接、命令执行、网络请求、
   审批绕过、权限检查缺失；
5. 查测试：新增行为有没有对应测试，测试是否真的覆盖失败路径；
6. 看 CI 状态，但不要把“CI 绿”当成充分证据；
7. 查未解决的 review comments。

输出格式：
- 结论：建议 Approve / 建议 Request changes / 需要人类判断（三选一）；
- 阻断问题：必须修的具体文件和行号；
- 非阻断建议：可以以后改的；
- 已核实的事实：引用 diff、测试输出或 CI 结果；
- 未核实的假设：明确写出；
- 建议审阅意见：可直接粘贴到 GitHub 的中文文字。

如果信息不足、CI 结果看不到、diff 太大或无法判断，结论必须是“需要人类判断”，
不要为了给出漂亮结论而猜测。
```

### 9.3 使用提示词时的注意事项

- 把尖括号全部替换成实际信息，不要把 `<...>` 原样交给 AI。
- “允许 push”只给**自己的任务分支**，不要给 `main`，也不要给管理权限。
- 不要把 GitHub 管理员 token、SSH 私钥或数据组私有仓库凭据交给外部 AI。
- AI 给出的命令如果违反本文第 4 节，直接拒绝，不要“先试试看”。
- AI 说“测试通过”时，要求它贴出实际命令和输出摘要；没有证据就按未验证处理。
- AI 审阅给出 `Approve` 建议，不等于人类已经批准；最终按钮由人类点。

---

## 10. 自检清单与 FAQ

### 10.1 提交前

- [ ] 当前不在 `main` 上（`git branch --show-current`）。
- [ ] `git status` 里只有本任务相关文件。
- [ ] `git diff` 和 `git diff --cached` 都看过，没有意外整文件改动。
- [ ] 没有 CSV/Parquet、真实数据、oracle、日志、密钥、缓存、超大文件。
- [ ] 暂存时用的是明确路径，不是 `git add .`。
- [ ] 相关测试通过；没有运行的测试已经在说明里写明。
- [ ] `git diff --check` 没有空白错误。
- [ ] `scripts/check_repo_policy.py` 通过（若本地环境可用）。

### 10.2 开 PR 前

- [ ] 分支名符合 `feat/`、`fix/`、`docs/`、`test/`、`chore/` 约定。
- [ ] 目标分支是 `main`，不是别人的分支。
- [ ] PR 标题能看出改了什么。
- [ ] PR 描述包含：做了什么、为什么、怎么验证、已知风险。
- [ ] 没有把无关提交带进来。

### 10.3 批准前

- [ ] 已看 `Files changed`，不是只看标题。
- [ ] 没有敏感数据和危险逻辑。
- [ ] CI 全部通过；红叉或黄点时不批准。
- [ ] 没有未解决的 `Request changes`。
- [ ] 如果需要，自己能在本地复现关键验证。
- [ ] 提交审阅时只点 `Approve` 或 `Request changes`，不点 `Merge pull request`。

### 10.4 合并后

- [ ] 负责人已确认合并成功。
- [ ] 本地切回 `main` 并 `git pull --ff-only`。
- [ ] 确认自己的分支已经合并，再删除。
- [ ] 没有用 `-D` 强删未合并分支。

### 10.5 常见问题

**问：CI 全绿了，我可以直接合并吗？**

不可以。CI 只证明自动检查通过；本项目要求至少 1 人审阅，且合并只由负责人执行。

**问：为什么我的 `Approve` 按钮是灰的？**

最常见原因是这是你自己的 PR。作者不能批准自己的 PR。其次检查是否登录了正确账号、是否接受了 Collaborator 邀请、是否已经提交过 review。

**问：我不是作者，为什么也不能合并？**

本项目把合并权集中给负责人，合作者只负责审阅。看到绿色 `Merge pull request` 按钮也不要点。

**问：我已经批准了，作者又 push 了怎么办？**

旧批准可能失效。重新看新增 diff，再决定是否重新批准。

**问：可以直接改 `main` 吗？**

不可以。即使某次技术上能推上去，也违反流程；应立即停止并报告。

**问：可以用 GitHub 网页改文件吗？**

可以改很小的文档错别字，但必须选择“新建分支并开 PR”，不能选“直接提交到 main”。改代码、移动文件、解决冲突不要用网页。

**问：我可以 rebase 自己的分支来跟上 `main` 吗？**

本项目默认不允许。共享分支 rebase 会改写历史。需要同步时先问负责人，由负责人给出一种做法。

**问：可以 force push 自己的分支吗？**

不可以。即使是自己的分支，也可能有人在审阅；`--force-with-lease` 同样不允许。

**问：合并冲突我能自己解决吗？**

如果你完全理解冲突内容，可以在负责人同意后处理；否则停下，保留现场。不要用 `checkout --theirs .` 或删除冲突标记后猜。

**问：测试失败了，但看起来和我的改动无关，可以不管吗？**

先报告失败命令、错误摘要和你的判断。不要顺手修无关代码，也不要在 CI 红的时候批准。

**问：真实数据或 oracle 应该放哪？**

不放在这个代码仓库，也不放在 Agent 机器。数据组使用独立私有仓库/共享盘；public bundle 通过约定渠道交付，private/oracle 只留评测环境。Git 分支不是保密手段。

**问：只做审阅，需要把仓库 clone 下来吗？**

不必须。GitHub 的 `Files changed` 和 CI 页面足够完成基本审阅；需要本地复现时再 clone。

**问：我的 AI 助手说可以用 `reset --hard` 修好，能试吗？**

不能。先让它给出当前 `git status`、它要丢弃哪些改动、为什么不会影响别人；然后由人类决定。AI 不能替代负责人做历史操作。

**问：误把密钥 push 上去了怎么办？**

立即停止继续 push，立刻通知负责人并轮换/吊销密钥。不要只发一个“删除密钥”的新提交，因为旧提交仍然保留内容。

**问：一个 PR 应该多大？**

一个 PR 只做一件事，尽量小到能在一轮审阅里看完。功能、文档、格式化、依赖升级不要混在一起。

---

## 附：一页速查

**正常路径**

```text
同步 main → 新建自己的分支 → 小范围修改 → git status/diff
→ 精确 git add → commit → push 自己的分支 → 开 PR
→ 等 CI → 合作者审阅/批准 → 负责人合并 → 清理自己的分支
```

**看到这些就停**

```text
push main
--force / --force-with-lease
rebase
reset --hard
clean -fd / clean -fdx
restore . / checkout -- .
add . / add -A
commit --amend
branch -D
Merge pull request
Settings / Rulesets / Collaborators / Secrets
.csv / .env / oracle / noise_log / workspace / private
```

**发求助时至少带四样**

```text
1. 你想做什么
2. git status --short --branch 的完整输出
3. git log --oneline --decorate -5 的完整输出
4. 报错原文或 PR 链接（先遮住 token 和个人敏感信息）
```