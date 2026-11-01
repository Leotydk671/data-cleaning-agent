**结论**：代码仓库先私有，结课后再决定是否公开；`learning/` 和 `ask_claude.ps1` 都不进代码仓库；首次提交前先扫描密钥和个人路径；oracle（标准答案，用于评测）单独放在私有仓库。

## C. 首次提交与仓库边界

1. **可见性**：先私有。课程期间公开容易被抄，也可能误带数据。oracle 的保密靠独立仓库保证，与代码仓库是否公开无关。四人都设为 collaborator（协作者）。
2. **`learning/`**：不进。它是个人研究笔记，与产品无关，还会增加审查噪音。可移到仓库外，或单独建私有笔记仓库，有价值的结论再整理进 `docs/`。**`ask_claude.ps1`**：不进。它含个人绝对路径和代理配置，属于本机工具。如确实需要共享，改写成读取环境变量的 `tools/*.example.ps1` 再提交。
3. **首次提交前必查**：
   - 检索 `token|key|proxy|C:\\Users`
   - `.conda/`、`__pycache__`、`dist/`、`build/`、`.env`、真实数据和 oracle 已被忽略
   - 66 项测试通过
   - 首次提交范围：`src/`、`tests/`、`docs/`、CI 草稿、`pyproject`/环境文件（`environment.yml`）、`.gitignore`、`.gitattributes`、`data.lock.example.json`
4. **协作最小契约**：
   - 分支命名：`feat/`、`fix/`、`data/`、`docs/` 加简述
   - 一律通过 PR（合并请求）合入，禁止直接 push main
   - PR 必须注明对应的 `data.lock` 版本
   - CI（自动测试）通过且至少 1 人 review 后才能合并
   - **Free 私有仓库无法开分支保护时的替代**：成员申请学生包 Pro，由仓库所有者启用保护；否则靠书面约定，加 CI 失败即不合并，并由一人负责合并。
5. **`data.lock.json`**（锁定数据版本的清单）：
   - 应引用：数据集 ID、数据仓库 commit/tag、文件相对路径加 sha256、schema 版本。
   - 不应引用：绝对路径、oracle 内容或答案、凭据、临时下载链接。
   - 数据组仓库未建好之前，先放 `example` 加小型 fixture（测试用样例数据）就够了，但要标明“非真实数据”。
6. **Windows 初始化命令**（不执行）：
```
git config core.autocrlf false
git config user.name "<名>"; git config user.email "<邮箱>"
# .gitattributes: * text=auto eol=lf ; *.ps1 text eol=crlf ; *.bat text eol=crlf
# 编写 .gitignore，移出 learning/ 与 ask_claude.ps1
git add .gitattributes .gitignore; git add -A
git status; git diff --cached --stat   # 人工复核
git commit -m "chore: initial commit"
# 网页创建私有空仓库（不勾选 README）
git remote add origin https://github.com/<owner>/data-quality-agent.git
git push -u origin main
```

## D. 决策与行动

| 决策 | 建议 | 代价 | 何时必须做 |
|---|---|---|---|
| 仓库拓扑 | 代码仓库 + 私有 oracle 仓库 | 需同步两个仓库 | 首次 push 前 |
| 可见性 | 先私有 | 无法免费启用分支保护 | 首次 push 前 |
| oracle 存放 | 独立私有仓库，仅数据组可写 | 权限需单独管理 | 第一批 oracle 产出前 |
| 开发环境 | conda + `environment.yml` | 体积大 | 已满足 |
| 发布格式 | PyInstaller onedir | 包较大 | 首次发布前 |
| 首发平台 | Windows x64 | 其他平台暂不支持 | 已定 |
| 测试包命名 | runtime / eval-kit / oracle 三个包 | 需写文档说明 | 首次发布前 |
| 首次提交范围 | 只含代码、测试、文档、CI | 需先清理文件 | 现在 |

**行动顺序**
- **现在可做**：清理文件，初始化并首次提交，建私有远程仓库，让 CI 跑通，写协作契约，编写 lock 的 example。
- **必须等数据组**：真实 `data.lock`、oracle 仓库、eval-kit 的评测脚本。
- **必须等 Pi 接入**：Agent 端到端测试，以及 runtime 中哪些组件可打包、哪些依赖外部的说明。

**四个说法的准确表述**

| 说法 | 准确表述 | 不可说 |
|---|---|---|
| 分支隔离 | 分支用于隔离开发进度 | 分支可以保护 oracle |
| 自包含 | dq CLI（命令行工具）免装 Python 即可运行 | 完整 Agent 自包含 |
| 任意机器可用 | Windows x64 解压即用 | 任意机器、任意系统可用 |
| 带测试 / 不带测试 | runtime 不含测试；eval-kit 含评测脚本但不含 oracle | 测试包含答案 |

**你判断正确的部分**：区分 runtime / eval-kit / oracle、用 onedir、Windows 首发、oracle 不靠分支保密，这几点都对。

**需要你现在拍板的 5 个问题**（按重要性排序）：
1. oracle 仓库由谁拥有，谁有读权限？
2. 是否申请学生包 Pro 以启用分支保护？
3. `learning/` 放仓库外，还是单独建私有笔记仓库？
4. 合并 PR 由谁负责，需要几人 review？
5. 结课后代码仓库是否公开？
