# 咨询 11 综合判断：Git、oracle 与自包含交付

> 状态：2026-10-31。Claude 审查见 `consultation-11-deployment.md` 与 `consultation-11b-git-followup.md`。  
> 本文区分三类内容：**技术事实**、**建议方案**、**仍需用户拍板的事项**。没有把建议写成已实现。

## 1. 结论先说

1. **Git 分支不能承担 oracle（评测标准答案）保密。** 分支是版本组织方式，不是权限边界；有仓库读权限的人可以读取所有分支和历史，默认 clone 也会带下其他分支对象。
2. **最小可行拓扑是“代码仓库 + 私有 oracle 仓库 + `data.lock.json`”。** 代码仓库四人可写；oracle 仓库只给数据组和评测人员；Agent 侧不加入 oracle 仓库。
3. **“自包含”只对 `dq` CLI 成立。** 完整 Agent 还需要 Node/Pi、网络和用户自己的 LLM API key，不能承诺“任意机器、任意系统直接可用”。
4. **发布拆成 `runtime`、`eval-kit`、`oracle-pack`、`dev` 四种 profile，不叫“带测试/不带测试”。** “测试”同时可以指测试代码、测试输入和标准答案，容易误解。
5. **`.conda` 只是开发环境，不能直接拷贝分发。** 发布用 PyInstaller `--onedir`；首发只承诺 Windows 10/11 x64。
6. **代码仓库先私有，结课后转公开。** 公开前要检查全部历史、移除个人路径和内部资料；oracle 的保密不依赖代码仓库是否公开，而依赖独立数据仓库和权限。

## 2. 当前事实

| 事项 | 现状 |
| :--- | :--- |
| Git | `data-quality-agent` 已 `git init -b main`；0 commit、0 remote、未推送 |
| GitHub CLI | 本机未安装 `gh`；创建远程仓库需要网页或安装 `gh` |
| 开发环境 | 项目内 `.conda`：Python 3.12.16、numpy 1.26.4、pandas 2.2.3、pyarrow 14.0.2 |
| 测试 | `.conda\python.exe -m pytest -q`：66 passed；pytest 临时目录固定为 `.tmp/pytest` |
| 安全内核 | `src/dq_core/` 与 CLI 已实现；Pi 尚未接入 |
| 打包 | 尚未写 PyInstaller spec、锁文件、`entry.py` 或干净机器 smoke test |
| oracle | test oracle 当前不放在本机；本机 `private/` 为空；本轮不改变这一边界 |
| 暂缓项 | 3/4/5 三项仍按 `operations/open-decisions.md` 暂缓 |

## 3. 为什么“oracle 放分支”不可行

| 目标 | 分支能否做到 | 原因 |
| :--- | :--- | :--- |
| 防止误提交、误打包 | 部分能 | 如果构建只从干净 `main` checkout 做，分支可降低误带概率；但仍需 CI 和白名单 |
| 防止 Agent 侧成员看到答案 | 不能 | GitHub 权限粒度是整仓库；个人私有仓库的协作者只有写权限，能读所有分支 |
| 防止默认 clone 带出答案 | 不能 | `.git` 对象库包含其他分支；`git show origin/oracle:...` 可直接读取 |
| 防止 PR/Actions 泄漏 | 不能 | PR diff、日志、artifact、fork 都可能带出内容 |

**可接受的单仓库例外**：把 oracle 加密成 `oracle.tar.age`，放在独立 orphan 分支，密钥只在库外。但这已经不是“分支保密”，而是“加密文件 + 密钥管理”；复杂度和残留风险都高于直接分仓库，不作为默认方案。

**GitHub 权限补充**：个人账号私有仓库只能给协作者写权限；需要“评测人员只读”时，应使用 organization（组织）仓库。GitHub Free 的私有仓库不能启用 branch protection/ruleset；需要学生包 Pro、Team，或用 CI + 书面约定替代。

## 4. 推荐仓库与交付布局

```text
data-quality-agent/                 # 代码仓库，先私有，四人可写
├─ src/dq_core/                     # Python 安全内核
├─ tests/                           # 单元测试；只含合成 fixture
├─ docs/                            # 架构、数据契约、评测、决策记录
├─ scripts/                         # 开发、构建、扫描脚本
├─ data.lock.example.json           # 数据版本引用模板
├─ data.lock.json                   # 等真实数据版本发布后再填
├─ pyproject.toml
├─ environment.yml
├─ .gitignore
├─ .gitattributes
└─ .github/workflows/ci.yml
```

```text
dq-data-private/                    # 私有数据仓库，只数据组/评测人员
├─ public/<version>/                # 带噪输入 + manifest，可发布
├─ private/<version>/               # oracle、噪声日志、canary、评测脚本
└─ releases/                        # 加密 oracle-pack
```

### 四种 profile

| profile | 给谁 | 包含 | 不包含 |
| :--- | :--- | :--- | :--- |
| `runtime` | 普通用户 | CLI、Agent、依赖、配置模板、合成示例、README | 单元测试、真实测试输入、oracle |
| `eval-kit` | 评测人员/Agent 开发者 | runtime + 测试代码 + public 测试输入 + 评分器 | oracle、干净数据、噪声 seed |
| `oracle-pack` | 数据组/指定评测人员 | oracle、schema、hash manifest | 任何通用代码 |
| `dev` | 四名开发者 | 代码仓库 tag + 开发环境 | oracle、真实测试数据 |

`T-code` = 测试代码；`T-input` = public 测试输入；`T-oracle` = 标准答案。三者必须分开说。

## 5. “任意机器可用”的准确边界

| 层 | 能否自包含 | 说明 |
| :--- | :--- | :--- |
| `dq` CLI | 能 | PyInstaller onedir，按平台构建 |
| Pi/Node Agent | 部分能 | 可以带便携 Node 和 `node_modules`；但需等 Pi 接入后再验证 |
| LLM | 不能 | 用户自备 API key、网络和费用；只提供 `config.example` |
| 数据 | 示例能，测试输入单独发布 | `data.lock.json` 绑定版本 |
| oracle | 绝不进通用包 | 只走加密 `oracle-pack` |
| 桌面壳 | 未实现 | 先保证 CLI，后续复用同一宿主接口 |

**首发承诺**：Windows 10/11 x64，解压即用；不带测试和 oracle。Python 的 `.conda` 目录不随包分发。

## 6. 首次提交建议

**应提交**：`src/`、`tests/`、`docs/`、`scripts/`、`pyproject.toml`、`environment.yml`、`.gitignore`、`.gitattributes`、`data.lock.example.json`、`.github/workflows/ci.yml`、`README.md`。

**暂不提交**：

- `learning/`：本地研究笔记，当前已加入 `.gitignore`；要共享的结论先提炼到 `docs/research/`；
- `tools/ask_claude.ps1`：含个人绝对路径和本地代理配置，当前已加入 `.gitignore`；
- `.conda/`、`.conda-pkgs/`、`.tmp/`、`.secrets/`、`workspace/`、`private/`、`runs/`：均为本机或运行态内容。

提交前必须检查：`git status`、`git diff --cached --stat`、密钥/个人路径扫描、CSV/parquet 白名单、单文件 1 MB 限制、66 项测试。

## 7. 已拍板与待确认

### 已拍板

- 首发只承诺 Windows 10/11 x64；macOS/Linux 等链路稳定后再议。
- 代码仓库现在私有，结课后转为公开。
- PR 由 Agent 负责人（用户）合并；review 由用户和另一名成员承担，至少 1 人批准。

### 待确认

1. 是否申请 GitHub Student Developer Pack（免费含 Pro），用于私有仓库的 branch protection；不申请则用 CI + 书面约定替代。
2. oracle 由数据/答案组自己创建私有仓库，还是用共享盘/加密压缩包；谁持有 test oracle 和评分权限。
3. Agent 机器是否允许存在 validation oracle；如果允许，放在工作区外，只给评测脚本读。

详细流程见 `../operations/team-workflow.md`。

## 8. 行动顺序

| 时间 | 可做 | 依赖 |
| :--- | :--- | :--- |
| 现在 | 清理候选文件、首次 commit、建私有远程、跑 CI | 只需用户确认可见性与首次提交范围 |
| 现在 | 写协作契约、`data.lock` 示例、发布白名单草案 | 无 |
| 等数据组 | 真实 `data.lock.json`、私有 oracle 仓库、eval-kit 评分器 | 数据组交付 public/private bundle |
| 等 Pi 接入 | 端到端 Agent 测试、runtime 中 Node/Pi 的打包验证 | Pi/Node 接入 |
| 首次发布前 | PyInstaller onedir、SHA256SUMS、干净 Windows 机器 smoke test | 构建锁文件与 spec |

## 9. 对外表述边界

可以说：

- “dq CLI 在 Windows x64 上可打成免安装目录；完整 Agent 仍需 Node/Pi 和用户自己的 LLM 配置。”
- “代码仓库与 oracle 仓库分离；普通用户拿不到 test oracle。”
- “runtime 不含测试代码、测试输入和 oracle；eval-kit 含测试代码和 public 输入，但不含 oracle。”

不可以说：

- “Git 分支能保护 oracle。”
- “整个 Agent 已经完全自包含。”
- “任意操作系统、任意机器都能直接运行。”
- “带测试的包就是带答案的包。”
- “已经实现了打包或 OS 级隔离。”

## 10. 暂缓事项

评测执行与分数可见性、整表清洗 vs 规则泛化、`_rid`/`_split`/public-private 字段与噪声日志，仍按 `operations/open-decisions.md` 暂缓；不要在本轮提交中把它们写成既成事实。
