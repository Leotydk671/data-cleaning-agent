# Node 与运行时目录放置

> 状态：设计稿，2026-10-31。本文只决定“Node 和运行时文件放在哪里”，不改变已定下的 Pi + A-lite 路线。  
> 结论先说：**现在继续只用 Python CLI；真正接入 Pi 时，把便携 Node 放进项目内的 `.tools/node/`，并把 npm 缓存和临时目录一起重定向进项目。** 用户级安装作为备选，系统级安装排除。

## 1. 先解释名词

| 名词 | 本文中的意思 |
| :--- | :--- |
| Node | 运行 Pi 的 JavaScript 运行时。Pi 是 TypeScript 写的，必须有 Node 才能启动。 |
| 便携 Node（portable Node） | 把一个固定版本的 Node 压缩包解压到指定目录，不改系统 PATH，不写注册表。删掉目录就等于卸载。 |
| `node_modules` | npm 安装的 JavaScript 依赖目录，通常很大、文件很多。 |
| npm cache | npm 下载依赖时保存的缓存。默认不在项目里，而在用户目录。 |
| PATH | 操作系统查找可执行文件的目录列表。改 PATH 就是告诉系统“去这里找 node.exe”。 |
| sidecar | 桌面应用旁边附带的一个独立子进程，例如 Tauri 应用附带 node.exe 或 python.exe。 |
| MAX_PATH | Windows 传统路径长度上限 260 个字符。超过后部分工具会报错。 |

## 2. 当前选择：项目内 Node（已执行）

Pi 宿主和最薄 CLI 已经接入，因此本机使用项目内 Node：

- Node 固定在 `.tools/node/`，`agent/node_modules/` 固定依赖版本；
- 两者都在 `.gitignore` 中，不进入提交历史，也不会被模型的文件工具访问（模型根本没有文件工具）；
- Windows 10/11 x64 是首发目标，跨平台留给后续阶段；
- 早期“只用 Python CLI、暂不装 Node”的 D 方案已被实际接入工作取代。

Node 放在项目内的代价仍然存在：多一个运行时版本、一套 npm 缓存和更长的首次安装步骤。换成用户级或系统级 Node 只会把“这个项目依赖哪个版本”变得更不可控，所以当前不采用。

### 2.1 依赖补丁：为什么仓库里有 `agent/patches/`

Pi 1.4.0 的自动重试名单缺少 HTTP `529`。529 是供应商过载的瞬态错误，如果不重试，整轮实验会直接失败。为了不把 `node_modules` 提交进仓库，也不在每台机器上手工改文件，我们使用 `patch-package`：

| 项 | 说明 |
| :--- | :--- |
| 补丁文件 | `agent/patches/@earendil-works+pi-ai+1.4.0.patch` |
| 改动范围 | 只把 `529` 加进 `RETRYABLE_PROVIDER_ERROR_PATTERN` 的状态码列表 |
| 应用时机 | `agent/package.json` 的 `postinstall` 执行 `patch-package`；`npm install` / `npm ci` 后自动应用 |
| 为什么不用手改 | 手改 `node_modules` 不会进入仓库，换机器或重装就丢失，而且没人知道改过什么 |
| 升级 Pi 时 | 先升级并重新生成补丁；如果 `postinstall` 报错，必须停下来复核，不能静默跳过 |
| 如何验证 | 跑 `agent/test/cli.test.ts` 里的 529 重试用例；它会用一个只返回 529 的假模型确认补丁生效 |

补丁只影响“哪些错误值得重试”，不改变审批、工具边界、模型投影删除或报告口径。


## 3. A/B/C/D 四种放法

| 维度 | A 项目内 `.tools/node/` | B 用户级 `%LOCALAPPDATA%` | C 系统级 Program Files | D 不装，只用 Python CLI |
| :--- | :--- | :--- | :--- | :--- |
| 可复现性 | 高。版本和 SHA256 写在仓库里，换机器执行同一个脚本得到同一版本 | 中。每个人装的版本可能不同，PATH 顺序也可能不同 | 低。会被其他软件或系统更新改动 | 高，但 Pi 跑不起来 |
| 是否需要管理员 | 不需要 | 通常不需要 | 需要 | 不需要 |
| 是否写项目外 | 解压本身不写；但 npm 默认会写用户缓存，必须重定向 | 会写用户目录 | 会写系统目录 | 不写 |
| 仓库污染 | 加入 `.gitignore` 后为零；风险是忘了忽略，误提交约 80–120 MB 二进制 | 无 | 无 | 无 |
| 队友协作 | 好。队友不需要管理员；不跑 Pi 的队友根本不用装 | 中。要写安装说明，版本容易漂 | 差。需要管理员，队友权限不确定 | 最好，零新增依赖 |
| CI | 好。CI 可以跑同一个 bootstrap，或改用 `setup-node` 但锁同一版本号 | 中 | 中 | 好 |
| 升级/回滚 | 改版本号和哈希，重跑脚本；旧目录可保留回滚 | 手动，回滚麻烦 | 需要管理员 | 不涉及 |
| 杀毒扫描 | Defender 会扫描项目内大量 `node_modules`，`npm ci` 可能变慢；加排除项需要管理员 | 同样会扫描 | 同样会扫描 | 不涉及 |
| 路径长度 | 项目路径越深越危险；当前机器已开启 LongPaths，但仍有个别工具不认长路径 | 路径通常较短 | 较短 | 不涉及 |
| 未来桌面端 | 版本锁定可复用；但这份 node.exe 不是最终分发物 | 对打包无帮助 | 对打包无帮助 | 同样要打包 Python |
| Windows Sandbox | 可以把 `.tools` 以只读方式映射进去，适合做隔离实验 | 需要额外映射用户目录 | 不可控 | 不涉及 |

### 3.1 为什么 A 比 B 更适合这个项目

不是因为 A 更快，而是因为 A 同时满足三个约束：

1. **不需要管理员**：当前账户不是管理员，S 系统级方案直接排除。
2. **只写项目目录**：这是当前环境和实验纪律的要求；A 的解压和 npm 缓存都可以收进项目。
3. **可复现**：版本、哈希、启动脚本都在仓库里；队友和 CI 不需要“碰运气”装到同一个版本。

B 的唯一优势是路径短、装一次多个项目共用；但它把“版本”交给了每台机器的用户目录，和可复现目标冲突。B 只作为 A 遇到杀毒或路径问题时的备选。

## 4. 当前机器的硬约束

以下是本机实测，不是假设：

| 项目 | 实测结果 | 影响 |
| :--- | :--- | :--- |
| 系统版本 | Windows 10 Home China，25H2，build 26200 | 家庭版；Windows Sandbox 只随 Professional/Enterprise/Education 提供，Home 不提供 |
| 当前账户 | 非管理员 | 不能装系统级软件，不能改系统 ACL，不能加 Defender 排除项 |
| LongPathsEnabled | 已开启（值为 1） | 260 字符限制有所缓解，但不能假设所有工具都支持 |
| 项目根路径长度 | `data-quality-agent` 约 75 字符，`workspace` 约 85 字符 | 当前不算危险；如果以后把项目放得更深，`node_modules` 仍可能出问题 |
| Docker/Podman | 未安装 | 不能用容器做隔离 |
| WSL | 命令存在但访问被拒 | 不能假设 WSL 可用 |

因此，Node 的放置不能依赖管理员权限，也不能依赖系统级安装。A 是唯一同时满足“免管理员 + 可复现 + 只写项目”的方案。

## 5. A 方案的最小目录约定

接入 Pi 时，建议把目录整理成下面这样。路径尽量短；如果以后要迁移，优先迁到 `C:\dq\data-quality-agent` 这类短路径。

```text
data-quality-agent/
├─ .node-version                 # 精确版本号，例如 22.x.y
├─ tools.lock                    # Node 压缩包文件名 + SHA256
├─ scripts/
│  ├─ bootstrap-node.ps1         # 下载、解压、校验哈希；失败即退出
│  └─ env.ps1                    # 只改当前进程：PATH、npm 缓存、TEMP/TMP
├─ .tools/                       # gitignored，运行时不进 Agent 可见范围
│  ├─ node/
│  ├─ npm-cache/
│  ├─ npm-global/
│  └─ tmp/
├─ agent/                        # Pi/TypeScript 代码
├─ src/dq_core/                  # Python 内核
├─ workspace/                    # Agent 唯一文件根
│  ├─ public/                    # 只读输入
│  └─ published/                 # Agent 唯一可写输出
├─ runs/                         # 审计日志，gitignored
└─ private/                      # gitignored；当前为空；最多放 validation oracle，test oracle 不放本机
```

### 5.1 即使 Node 在项目内，npm 仍会写项目外

这是最容易漏掉的一点。npm 的默认位置是：

- 缓存：`%LOCALAPPDATA%\npm-cache`
- 全局前缀：`%APPDATA%\npm`
- 临时文件：系统 `%TEMP%`

所以启动 Pi 或执行 `npm ci` 之前，必须在**当前进程**里设置：

```text
npm_config_cache  = <repo>\.tools\npm-cache
npm_config_prefix = <repo>\.tools\npm-global
TEMP / TMP        = <repo>\.tools\tmp
```

不要改系统环境变量，也不要写用户级 `.npmrc` 作为唯一手段；进程级设置最容易审计，也最容易回滚。`scripts/env.ps1` 的职责就是设置这些变量，然后启动 Node。

### 5.2 `.gitignore` 建议

```gitignore
/.tools/
/workspace/
/private/
/runs/
node_modules/
*.log

# 防止数据或 oracle 误入 git 历史
*.csv
!/tests/fixtures/**/*.csv
```

`*.csv` 全局忽略、只放行测试夹具，代价是新增数据文件时要显式放行；好处是能防止 oracle 进入 git 历史。**文件一旦进入 git 历史，删掉文件也没有用**，所以这条要在第一次提交数据前就定好。

## 6. Node 在项目内，不等于 Agent 能看见它

真正的边界不是“Node 放在哪”，而是 **Agent 的文件根目录是什么**。

- Agent 的文件根目录必须是 `workspace/`，不是仓库根目录。
- `.tools/`、`private/`、`runs/`、`src/dq_core/`、`agent/` 都不在 Agent 的文件根目录下。
- 由 `dq_core` 的路径策略强制执行，不能只靠提示词。
- Pi 的内置工具（bash、read、write、edit、web）必须全部关闭；只注册 5 个领域工具 + `ask_user`。
- 打包时用白名单，不用黑名单。安装包只收录显式列出的目录，`.tools/`、`private/`、`workspace/`、`runs/` 永远不进入安装包或提交包。

一个反例：如果图省事把 Agent 根目录设成仓库根目录，那么即使 oracle 放在 `private/`，模型也可能通过路径参数读到它。**目录约定只有配合工具白名单和路径校验才是边界。**

## 7. 未来桌面端的影响

### 7.1 Electron

Electron 自带 Node 运行时。开发期的 `.tools/node` 不会直接变成分发物；打包时用 Electron 自带的运行时即可。优点是省事；代价是安装包大、内存占用高。

### 7.2 Tauri

Tauri 不自带 Node。如果桌面壳需要启动 Pi，就要把 `node.exe` 作为 sidecar 一起打包。此时：

- node.exe 本身由上游签名；
- 安装包和启动器要由你们签名；
- Node 的安全更新要你们跟进；
- sidecar 的路径、权限、启动参数要写死，不能由模型控制。

### 7.3 比 Node 更麻烦的是 Python

A-lite 的结构是“每次工具调用启动一个短命 Python 子进程”。这意味着桌面端还要分发 Python 运行时和 `dq_core`。可选方案：

- 用 PyInstaller 把 `dq_core` 打成单文件 exe；
- 或把 Python 作为第二个 sidecar 打包；
- 或把内核改成常驻进程（这会改变 A-lite 的进程模型，需要重新评估）。

**结论：Node 的位置不是桌面端的主要成本；Python 运行时才是。** 在决定做桌面端之前，先单独评估 Python 打包，不要因为“Node 已经便携了”就低估工作量。

## 8. 对队友和 CI 的影响

- 只做数据准备和清洗脚本的队友**不需要安装 Node**；他们只需要 Python 和 `dq` CLI。
- 做 Agent 集成的队友执行 `bootstrap-node.ps1` 即可，不需要管理员。
- CI 用 `setup-node` 固定 Node 22.x，与本地主版本一致（本地 22.23.4）；如果以后改用 bootstrap 脚本，版本号必须和它保持一致。
- 升级 Node 时改 `.node-version` 和 `tools.lock`，重跑 bootstrap；旧版本目录保留一个版本用于回滚。

## 9. 待拍板

| 事项 | 推荐 | 不拍板的后果 |
| :--- | :--- | :--- |
| Node 放 A/B/C/D | 现在 D，接入 Pi 时 A | 继续拖，接入时临时装一个用户级版本，后面难复现 |
| 是否迁移到短路径 | 如果 `node_modules` 报路径过长再迁；当前 LongPaths 已开，可先不迁 | 真遇到 260 字符问题时再迁，成本更高 |
| 是否接受 `.tools` 约 100 MB | 接受，gitignore | 为了省磁盘去装系统级，反而引入权限问题 |
| 桌面端是否真的要做 | 先不做，只保留 stdio JSONL 接口 | 过早打包会把 Python 运行时问题拖进主线 |

## 10. 一句话总结

**Node 放项目内，是为了可复现和免管理员；不是为了安全。安全边界仍然是“Agent 只看得到 `workspace/`，Pi 只注册白名单工具”。**
