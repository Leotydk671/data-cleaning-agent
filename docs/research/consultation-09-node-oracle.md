# 咨询 09 回复：Node 放置与 oracle 隔离

> 归档说明：这是 Claude 对 `consultation-09-node-oracle-prompt.md` 的原始回复。回答在 oracle 表格的 S0+ 行中途被截断；S1/S2/S3、泄漏面清单、数据契约和拍板事项没有返回。不要把本文当成完整的 oracle 方案。补问 `consultation-09b-oracle-prompt.md` 因本地代理未启动而未完成。

以下只基于本材料。先说结论：

- **Node**：现在继续用 D（只用 Python CLI）。开始接入 Pi 时切换到 A（项目内便携 Node），并且把 npm 缓存和临时目录都重定向到项目内。
- **oracle**：当前阶段最便宜也最有效的做法，是"S0 目录约定 + oracle 物理不在本机"。由数据组手工评测，相当于一个人工版的 S3。在本机做 ACL（S1）的条件还不具备，收益也不如把 oracle 移出本机。

---

## 1. Node 方案比较

| 维度 | A 项目内便携 `.tools/node/` | B 用户级 `%LOCALAPPDATA%` | C 系统级 Program Files | D 不装，只用 Python CLI |
|---|---|---|---|---|
| 可复现性 | 高。版本由仓库内的锁文件和 SHA256 固定，换机器后执行 bootstrap 即可得到同一版本 | 中。每人装的版本不同，PATH 顺序也可能不同 | 低。容易被其他软件或系统更新改动 | 高，但 Pi 无法运行 |
| 仓库污染 | 进入 `.gitignore` 后为零。风险是忘了忽略，误提交约 80MB 的二进制 | 无 | 无 | 无 |
| 队友协作 | 好。队友不需要管理员权限，执行同一脚本即可 | 中。需要写安装说明 | 差。需要管理员，队友机器上的权限情况也不清楚 | 最好，零新增依赖 |
| CI | 好。CI 跑同一个 bootstrap，或者 CI 用 `setup-node` 加同一版本号 | 中 | 中（CI 镜像自带 Node，但版本不一定一致） | 好 |
| 升级 | 改版本号和哈希，重跑 bootstrap，可以回滚 | 手动，回滚麻烦 | 需要管理员 | 不涉及 |
| 权限 | 只需项目写权限，**符合"只能写项目目录"的约束** | 材料说只能写项目目录，`%LOCALAPPDATA%` 能否写入**待确认** | 当前不可行 | 不涉及 |
| 杀毒 / 路径长度 | Defender 扫描项目内的 `node_modules` 会拖慢 `npm ci`，加排除项需要管理员。项目路径过深时，`node_modules` 可能触及 260 字符的 MAX_PATH 限制，开启 LongPaths 也需要管理员。**缓解办法是把项目放在短路径下，如 `C:\dq\`** | 路径通常较短，杀毒影响相同 | 同 B | 不涉及 |
| 未来桌面端打包 | 版本锁定可以复用，但这份 node.exe 本身未必会被分发（见 §2.3） | 无帮助 | 无帮助 | 同样要打包 Python |

**一个隐藏问题：A 和 B 都需要处理。** 即使 Node 放在项目内，npm 默认仍会写入 `%LOCALAPPDATA%\npm-cache`、`%APPDATA%\npm` 和系统 `%TEMP%`。在当前"只能写项目目录"的限制下，必须在**进程级**（不是全局）设置以下变量：

```
npm_config_cache  = <repo>\.tools\npm-cache
npm_config_prefix = <repo>\.tools\npm-global
TEMP / TMP        = <repo>\.tools\tmp
```

否则安装可能失败，或者把文件散落到项目外。

### 1.2 项目内放 Node 会不会让数据目录和运行时目录混在一起？

会，前提是"Agent 的可读根目录 = 仓库根目录"。真正的风险不在 Node 本身，而在 Agent 的根目录定义得太宽。措施如下：

- **Agent 的文件根目录是 `workspace/`，不是仓库根目录。** `.tools/`、`private/`、`dq_core/`、`agent/` 都不在这个根目录下。由 dq_core 的路径策略强制执行，不能只靠提示词。代价约半天，加若干测试。
- **打包时用白名单，不用黑名单。** 打包脚本只收录显式列出的目录，`.tools/`、`private/`、`workspace/`、`runs/` 永远不进安装包或提交包。代价低。
- 这样一来，`.tools/` 和数据目录物理上是兄弟目录，逻辑上互不可见，混放的风险就降到"目录约定写错"这一层。

### 1.3 桌面端分发

- 便携 Node **不会直接成为分发物**。如果走 Electron，Electron 自带 Node 运行时。如果走 Tauri 等方案，需要把 node.exe 作为 sidecar 打包。无论哪种，`.tools/node` 只是开发期运行时。
- 如果把 node.exe 作为 sidecar 分发：node.exe 本身由上游签名，但安装包和启动器要由你方签名。更新时还要跟进 Node 的安全补丁，相当于你方承担了运行时更新责任。
- **更大的打包问题是 Python。** A-lite 每次工具调用都会启动 Python 子进程，所以桌面端还要分发 Python 运行时和 dq_core。这比 Node 更麻烦，应该在决定桌面端之前单独评估。
- A 的真正价值在于"版本锁定 + 免安装"。这个价值能延续到 S2：Windows Sandbox 每次启动都是干净环境，可以把便携 Node 和便携 Python 以只读方式映射进去直接使用。这是 A 胜过 B 的另一个理由。

---

## 2. Node 推荐与目录约定

**推荐：现在用 D，接入 Pi 当天切换到 A。** B 作为 A 遇到杀毒或路径问题时的备选，前提是确认 `%LOCALAPPDATA%` 可写。C 排除。

理由：

- Pi 尚未接入，现在安装 Node 没有收益，只会多出维护面。
- 到接入时，A 是唯一满足"无管理员、只写项目目录、可复现"三条约束的方案。

```
C:\dq\data-quality-agent\           # 尽量短路径
├─ .node-version                    # 精确版本号（选当时的 Active LTS，并核对 Pi 的 engines 要求）
├─ tools.lock                       # Node 压缩包文件名 + SHA256
├─ scripts\
│  ├─ bootstrap-node.ps1            # 下载/解压/校验哈希，失败即退出
│  └─ env.ps1                       # 仅当前进程：PATH、npm_config_*、TEMP/TMP
├─ .tools\                          # gitignored，运行时，Agent 不可见
│  ├─ node\  npm-cache\  npm-global\  tmp\
├─ agent\                           # Pi/TS 代码，package.json + package-lock.json（提交）
├─ dq_core\                         # Python 内核
├─ workspace\                       # ← Agent 唯一文件根，gitignored
│  ├─ public\                       #   只读输入
│  └─ published\                    #   Agent 唯一可写的输出位置
├─ runs\                            # 审计日志，gitignored；Agent 只追加、不读回
└─ private\                         # gitignored；当前阶段建议为空，oracle 不放本机
```

`.gitignore`：

```gitignore
/.tools/
/workspace/
/private/
/runs/
node_modules/
*.log
# 防误提交数据
*.csv
!/dq_core/tests/fixtures/**/*.csv
```

`*.csv` 全局忽略、只放行测试夹具，代价是新增数据文件时需要显式放行。好处是能防止 oracle 进入 git 历史：一旦进入历史，删文件也没有用。

---

## 3. oracle 隔离 S0–S3

| 阶段 | 做法 | 能防什么 | 不能防什么 | 实现成本 | 对四人协作的影响 | 何时必须升级 |
|---|---|---|---|---|---|---|
| **S0 目录约定 + 工具白名单** | Agent 根目录为 `workspace/`。`public/` 只读，`published/` 只写。dq_core 做路径规范化，拒绝重解析点，Pi 内置工具全部关闭 | 模型通过正常工具调用误读 private；日志或报错里误带路径 | 同用户下任何代码执行（Python 子进程本身就能打开任意文件）；工具实现 bug；人为把 oracle 放错位置 | 低：1–2 天，加路径攻击测试 | 数据组只需按 public/private 拆包 | 开放 shell 或代码执行；开放 `auto`；评测结果需要对外作为成绩 |
| **S0+（推荐当前做法）oracle 不在本机** | oracle 只留在数据组机器上，或以加密归档形式存放，密码不进入 Agent 进程环境。评测由数据组手工执行 | 本机上任何读取 oracle 的路径，因为 oracle 不存在 | 分数反馈侧信道；数据本身的泄漏（见 §4） | 很低 | 评测要等队友执行，有往返延迟 | 评测频率上升到手工

