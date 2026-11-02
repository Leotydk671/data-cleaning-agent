# 四人协作与数据交接流程

> 状态：2026-10-31。面向没有 Git/GitHub 协作经验的成员。  
> 目标：把“代码合并”“数据交接”“oracle 保密”三件事分开，避免把测试答案带进 Agent 机器。

> 数据组要实际执行时，直接使用 `../data-contract/data-team-kit/README.md`。
>
> 日常 Git/PR 操作、误操作处置和给合作者 AI 的提示词，见 [collaborator-git-guide.md](collaborator-git-guide.md)。本文保留角色划分、branch protection 初始化与数据交接背景。
>
> 名词提醒：本文中的 review 指 GitHub PR 的“审阅”动作，不是智能体的自主性模式 `review`。模式名与直觉相反，权威定义见 [`concepts/02-canonical-terms.md`](../concepts/02-canonical-terms.md) 第 1 节。

## 1. 角色

| 角色 | 负责 | 不负责 |
| :--- | :--- | :--- |
| Agent 负责人（用户） | 代码仓库、`dq_core`、Pi 接入、PR 合并、发布 | 不持有 test oracle |
| 数据准备组 | 原始数据、清洗、字段定义、`_rid`、`_split` | 不改 Agent 代码 |
| 噪声注入组 | 生成 public bundle、噪声日志、版本号 | 不把 oracle 放进 public |
| 评测/答案组 | 保存 test oracle、运行最终评分、返回聚合指标 | 不把 oracle 提交到代码仓库 |

同一个人可以兼任多个角色，但 **test oracle 的存放位置要和 Agent 运行位置分开**。

## 2. 代码仓库怎么协作

### 2.1 基本规则

- 代码仓库 `data-quality-agent` 现在私有，结课后转公开。
- `main` 是主线；每个人从 `main` 切自己的分支，例如 `feat/pi-tools`、`fix/date-parsing`、`docs/data-contract`。
- 所有改动通过 PR（Pull Request，合并请求）回到 `main`。
- 用户负责点“Merge”；另一名成员负责 review（审阅）。
- 至少 1 人批准；作者不能批准自己的 PR。因此：
  - 别人写的 PR：用户 review 后合并；
  - 用户写的 PR：另一名成员 review 后，用户合并。

### 2.2 branch protection 是什么

branch protection（分支保护）是 GitHub 对 `main` 设的“门禁”：

- 禁止直接 push 到 `main`；
- 必须开 PR；
- 必须有人批准；
- 必须通过 CI（自动测试）；
- 禁止 force push（强制覆盖历史）和删除分支。

它保护的是“主线代码不被误改”，**不保护文件不被读取**。oracle 保密不能靠它。

### 2.3 没有 Pro 时怎么办

GitHub Free 的私有仓库不能启用 branch protection。三个选择：

1. **申请 GitHub Student Developer Pack**：免费包含 GitHub Pro，可在私有仓库启用分支保护。推荐，成本最低。
2. **用 organization（组织）**：便于分配只读/写权限；私有仓库的分支保护仍需要合适套餐。
3. **不启用保护，用约定替代**：
   - 所有人只在自己的分支工作；
   - 只通过 PR 合并；
   - CI 必须通过；
   - 用户负责最终合并；
   - 在本地装 pre-push 钩子，拒绝直接推 `main`（可被绕过，只防手滑）；
   - 每周检查 `git log --first-parent main` 是否都来自 PR。

### 2.4 在 GitHub 上配置 Ruleset（逐步操作）

入口：仓库页面 → **Settings** → 左侧 **Rules → Rulesets** → **New branch ruleset**。

左侧还有一个 **Branches**，那是旧的 classic branch protection。两套机制二选一，推荐用 Rulesets；不要同时给 `main` 配两套，否则以后出现“为什么还是合不进去”时很难排查。

**先做顺序（很重要）**

1. 新仓库先完成第一次 commit 并推到 `main`，再启用“Require a pull request”；否则第一次 push 可能被挡住。本仓库已完成首次推送；新建仓库时仍按此顺序。如果规则已经启用并且首次 push 被拒绝，临时把 Enforcement status 改为 `Disabled`，push 成功后再改回 `Active`；这是初始化时的一次性例外。
2. 在 **Settings → Collaborators** 邀请另一名 review 成员，对方接受邀请。
3. 再创建并启用 Ruleset。原因是 GitHub 不允许作者批准自己的 PR；如果只有你一个人有写权限，要求 1 approval 会让所有 PR 都合不进去。
4. 等第一次 PR 跑完 CI，再回来补 status check。

**创建时的配置**

| 页面项 | 建议值 | 说明 |
| :--- | :--- | :--- |
| Ruleset Name | `main-protection` | 规则集名字，便于以后识别 |
| Enforcement status | `Active` | `Disabled` 只保存不生效；`Evaluate` 只记录不拦截 |
| Bypass list | 先留空 | 名单里的角色/人可以绕过规则；把自己加进去等于规则对自己无效 |
| Target branches | Add target → **Include default branch** | 不设目标，规则不作用于任何分支；确认默认分支是 `main` |
| Require a pull request before merging | 勾选 | 禁止直接 push 到 `main`，所有改动走 PR |
| Required approvals | `1` | 至少 1 人批准；作者不能批准自己的 PR |
| Dismiss stale pull request approvals when new commits are pushed | 勾选 | 批准后又有新 commit，旧批准自动失效，防止“批完再偷改” |
| Block force pushes | 勾选 | 禁止 `git push --force` 覆盖 `main` 历史 |
| Restrict deletions | 勾选 | 禁止删除 `main` |
| Require status checks to pass | 先不勾 | 现在 CI 还没在 GitHub 上跑过，GitHub 不知道检查项名字；等第一次 PR 后再补 |
| Require signed commits | 不勾 | 需要配置签名密钥，学生项目没必要 |
| Require linear history | 不勾 | 会禁止 merge commit；先保持默认 |
| Require review from Code Owners | 不勾 | 没有配置 `CODEOWNERS` 文件 |
| Require deployments / merge queue | 不勾 | 没有部署环境和合并队列 |

**第一次 PR 之后再补 CI 检查**

编辑同一条 Ruleset，勾选 **Require status checks to pass**，在搜索框里选 CI 跑出来的 `test (...)` 检查（矩阵构建通常会出现 Windows 和 Ubuntu 两个，能选的都选上）。如果只看到一个 `ci / test`，就选它。不要凭记忆手填名字，以 GitHub 列表里实际出现的为准。

**创建后验证**

1. Rulesets 列表里状态显示 **Active**，target 包含默认分支 `main`。
2. 从 `main` 切一个测试分支，改一行文档，开 PR。
3. 确认：直接 push `main` 被拒绝；PR 没有 approval 时 Merge 按钮不可用；另一名成员 approve 后可以合并；force push 被拒绝。
4. 验证完删掉测试分支。

如果点 **Create** 后提示升级套餐，说明这个私有仓库还没有 GitHub Pro 权益。去 **Billing and licensing → Overview** 看是否显示 GitHub Pro；学生包已认证的话通常自带。

## 3. oracle 仓库归谁所有

“归谁所有”指 **哪个 GitHub 账号/组织是仓库 owner**，不是知识产权。owner 决定谁能访问、谁能否删除仓库。

**推荐**：由数据/答案组自己创建并持有 `dq-data-private`；Agent 负责人不加入该仓库。这样 Agent 侧从权限上就看不到 test oracle。Agent 负责人不需要创建它，也不需要拥有它。

如果数据组不想用 GitHub，完全可以用 **共享盘或加密压缩包** 代替仓库；此时“owner”就是持有访问权限和解密密钥的人。必须满足：

- 只有指定的人能访问；
- 每个版本有编号和 SHA-256；
- 密码/密钥不写进代码仓库或群公告；
- test oracle 单独存放，只给评测人。

## 4. 三种数据，三种处理

| 数据 | 内容 | 能否放 Agent 机器 | 处理方式 |
| :--- | :--- | :--- | :--- |
| public bundle | 带噪输入、列名、声明类型、任务说明 | 可以 | 放进 Agent 工作区，Agent 正常读取 |
| validation oracle | 验证集答案 | 可以，但必须隔离 | 放在工作区外，只给评测脚本读；Agent 工具白名单拒绝访问 |
| test oracle | 最终测试答案 | 不可以 | 留在数据/评测组机器，Agent 机器上不出现 |

如果为了“方便”把 test oracle 复制到 Agent 机器，那么同用户下的 Agent 进程可能读到它，分数就失去可信度。当前威胁模型只防误操作，不防同用户恶意进程；因此最便宜、最有效的办法就是 **test oracle 根本不在 Agent 机器上**。

## 5. 最小数据交接流程

1. **数据组**产出 `public-bundle-v0.1.zip` 和 `manifest.public.json`，里面只有带噪输入、列名、声明类型、任务说明；不含 oracle、噪声日志、seed。
2. **Agent 负责人**解压到 `workspace/data/v0.1/`（或按 CLI 的 `init --csv` 导入），运行 Agent，产出候选结果。
3. **Agent 负责人**把候选结果（例如 `predictions.csv`）发给评测人；不发送 oracle，也不要求对方把 oracle 发过来。
4. **评测人**在自己的机器上，用代码仓库某个 tag 的 `evaluate.py` 和本机 oracle 评分，只返回聚合指标（如单元格准确率、行准确率、约束满足率）。
5. **Agent 负责人**把 `data.lock.json` 更新为 `dataset_id + version + public_bundle_sha256`；不写 oracle 内容、路径或密钥。
6. 需要多轮验证时，优先使用 validation oracle；test oracle 只在最终评测使用一次。

## 6. `data.lock.json` 放什么

```json
{
  "schema": 1,
  "dataset_id": "dq-v0.1",
  "data_version": "v0.1",
  "public_bundle_sha256": "<64 hex>",
  "public_files": ["public/data.csv", "public/manifest.public.json"],
  "eval_contract_version": 1,
  "source": "shared-drive-or-private-repo:dq-v0.1"
}
```

不放：oracle 内容、oracle 路径、噪声日志、seed、密码、绝对路径。

## 7. 当前建议顺序

1. 先 commit 当前代码仓库（不依赖数据组）。
2. 建 GitHub 私有仓库并推送；邀请三名成员。
3. 按需申请学生包 Pro，启用 `main` 分支保护；申请不到就用上面的约定流程。
4. 数据组先交付一个 **public bundle 小样例**，验证 Agent 能读、能产出结果。
5. 再确定 validation/test oracle 的持有人和评分流程。
6. 最后做 PyInstaller runtime 和 eval-kit。

## 8. 一句话总结

**代码可以本地合并，public 数据可以本地连接 Agent，validation 可以隔离后本地使用，test oracle 必须留在 Agent 机器之外。**
