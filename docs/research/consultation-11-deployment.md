> 状态：2026-10-31。Claude 对 A/B 的回复在 B5 处被截断；C/D 见 `consultation-11b-git-followup.md`，综合见 `consultation-11-synthesis.md`。

# 结论

1. **Git 分支不能用来保密 oracle**（oracle：评测用的标准答案/期望输出）。分支只是指向提交的指针，不是权限边界。分支可以用来“分开存放”，但不能用来“不给人看”。**明文 oracle 放在代码仓库的任何分支上，我判定为不可接受。** 只有一种情况例外：用户明确把标准降为“队友可见，只防程序误打包”。
2. **最小可行拓扑**是：代码仓库（四人可写）加 oracle 私有仓库（只有数据组和评测人员）。测试输入和 oracle 分开存放、分开发布。同时，Agent 运行期间，机器上不应该有 oracle。最后这一条最便宜，也最有效。
3. **“自包含”只对 dq CLI 成立。** 完整 agent 需要 Node/Pi、网络和用户自己的 API key，不能叫“任意机器直接可用”。准确的说法是：“Windows x64 已验证，dq CLI 免安装；完整 agent 需自备运行条件”。
4. **你的几个判断是对的：**
   - 用 conda `-p` 环境做开发环境；
   - 用 PyInstaller 一类工具把 Python 打成自包含产物；
   - 用 GitHub 协作；
   - 区分多种交付版本。

   要改的是三处：oracle 的存放位置、“带测试”这个词的含义、以及承诺的范围。
5. **你们的威胁模型里有一个漏洞。** Pi 一类 agent 通常自带 bash/read 工具，可以绕过 dq_core 的路径白名单。所以“Agent 正常工具路径读不到 oracle”这句话，只有在两种情况下成立：
   - oracle 根本不在本机；
   - oracle 不在本地 clone 的 Git 对象里，也不在 agent 的工作区里。

---

# A. Git 分支隔离 oracle

## A1. 分支能接受吗？要分开看两件事

| 目标 | 分支能否达成 | 说明 |
|---|---|---|
| 防误提交、防误打包 | **部分能**，前提是配合 CI 检查 | 如果打包脚本只从 main 的干净 checkout 构建，oracle 不会进入产物。但任何一次误合并（merge oracle → main）都会把它带进主线。 |
| 评测答案保密 | **不能** | 默认的 `git clone` 和 `git fetch` 会拉下所有分支的对象。Agent 只要能执行 `git show origin/oracle:path`，就能读到答案。一旦有人拉取过，删除分支也收不回。 |

在你们的威胁模型下，“Agent 正常工具路径读不到”这一条，分支方案在任何完整 clone 的开发机上都做不到。

## A2. 私有仓库、四人都有权限时，分支能挡住 Agent 侧成员吗？

**不能。**

- GitHub 的权限粒度是整个仓库。有读权限就能读所有分支、所有历史、所有 PR 引用。
- **branch protection**（分支保护：限制谁能推送或合并某个分支）和 **ruleset**（规则集，分支保护的新版）都只管写入，不管读取。
- 个人账号下的私有仓库，协作者一律是写权限，没有只读角色。组织（organization）仓库才能分配 Read/Write 等角色，但仍然是整库粒度。
- 补充一点：GitHub Free 的私有仓库不能用分支保护。需要 GitHub Pro（学生可以通过 Student Developer Pack 免费获得，**需申请**）或 Team（**付费**）。

## A3. 最小可行拓扑：两个仓库

```
GitHub
├── <you>/data-quality-agent      私有，4 人可写
│   ├── src/dq_core/ ...           代码
│   ├── tests/                     单元测试（不含 oracle）
│   ├── data/examples/             合成小样例，可公开
│   ├── data.lock.json             引用测试输入的发布版本
│   ├── scorer/                    评分逻辑（代码不是秘密）
│   └── Releases: dq-testinputs-<ver>.zip   测试输入，由数据组上传
│
└── <datalead>/dq-oracle          私有，仅数据组 3 人 + 评测人员
    ├── clean/                     干净源数据
    ├── noise/                     噪声注入脚本、seed、注入日志
    ├── oracle/                    标准答案
    ├── oracle.lock.json           oracle 文件的 sha256
    └── build_release.py           产出测试输入，交给代码仓库发布
```

**为什么干净数据、seed、注入日志也要放进 oracle 仓库？** 因为 `干净数据 + 注入脚本 + seed` 可以重算出 oracle，它们等价于答案本身。注入脚本可以公开，但 seed 和干净数据不行。

**权限：**
- 代码仓库：四人 Write。
- oracle 仓库：数据组 Write，评测人员 Read。如果要分配只读角色，需要用 organization（免费即可）。
- 用户（Agent 侧）**不加入** oracle 仓库。

**`data.lock.json`**（数据锁文件：固定使用哪个版本的数据）示例：
```json
{
  "schema": 1,
  "status": "release",
  "dataset": "dq-testinputs",
  "version": "2025.06-r1",
  "source": "github-release:<you>/data-quality-agent@data-2025.06-r1",
  "files": [
    {"path": "inputs/orders_noisy.csv", "sha256": "…", "bytes": 123456}
  ],
  "splits": ["dev", "test"]
}
```

**发布流程：**
1. 数据组在 oracle 仓库生成新版本。
2. 只把测试输入上传到代码仓库的 Release。
3. 数据组提一个 PR，内容只改 `data.lock.json`。
4. CI 校验 sha256，并扫描是否带入了 oracle（见 B4）。
5. 合并。
6. 评测时，评测人员从 oracle 仓库另行获取 oracle-pack。

## A4. “单仓库 + 分支”在什么情况下合理

可以用来放**不含秘密的变体**，例如：
- `release/x.y` 发布分支；
- 实验性的打包配置。

更好的做法是用 main 里的 build profile（构建配置）区分 runtime 和 eval-kit，而不是靠分支。

**边界只有一条：任何分支上的任何内容，都按“所有仓库成员可见，并且 agent 在完整 clone 中可读”来对待。**

## A5. 如果坚持用分支

**最小补救（加密分支）：**
- 用 orphan branch（孤儿分支：不和 main 共享历史）存放加密文件 `oracle.tar.age`。age 是免费的文件加密工具，也可以用 git-crypt。
- 密钥只由数据组持有，通过线下渠道交给评测人员。
- 这样做，实际的保密边界变成了“密钥放在库外”，分支只起到储存作用，因此可以接受。

**残余风险：**
- 密钥一旦泄露，无法撤回，已经被拉取的历史也收不回；
- 文件名、文件大小、提交时间仍然可见；
- 解密后的明文可能残留在评测机上。

**明文分支：直接判定不可接受。**

如果用户接受降级，就必须写明降级后的标准：“oracle 对四名队友可见。只防止产物误带，以及 agent 在 single-branch clone（只拉一个分支的克隆）中误读。不防 Agent 侧开发者看到答案后过拟合。”

配套措施：
- agent 工作区一律用 `git clone --single-branch -b main`；
- 加 pre-push hook，拒绝 main 上出现 `oracle/` 路径；
- CI 做同样的检查。

---

# B. “任意机器可用”的自包含交付

## B1. 每一层能否自包含

| 层 | 能否自包含 | 方式与边界 |
|---|---|---|
| dq CLI（Python） | **能** | 用 PyInstaller 打包，每个操作系统分别构建。 |
| Pi/Node agent | **部分能** | 可以随包附带便携版 node.exe 和 node_modules。Node SEA（单文件可执行）还不成熟。等 Pi 接入后再定。 |
| LLM 配置 | **不能** | API key 不能打包，需要网络，费用由用户承担。只提供 `config.example`。 |
| 数据 | 示例数据能，测试输入按版本单独发布 | 不要把测试输入塞进 runtime。 |
| 单元测试 | 放在 dev 和 eval-kit 中 | runtime 不带。 |
| oracle | **绝不进入任何通用产物** | 只走 oracle-pack，私下分发。 |

## B2. conda `-p` 环境能不能直接拷贝？

**不能当发布物。** 原因有四个：
- 脚本、`.pth` 文件和入口启动器里写死了绝对前缀路径；
- 环境绑定平台和架构；
- 体积大，带有编译器和开发包；
- 没有版本锁，无法复现。

`conda-pack` 能解决重定位问题，但它仍然是“开发环境搬家”，不是产品。

正确做法是：`.conda` 只用于开发；导出 `environment.yml`，最好再加 `conda-lock` 或固定版本的 `requirements.txt`；CI 根据锁文件构建 PyInstaller 产物。

## B3. PyInstaller `--onedir` 还是 `--onefile`

| | onedir（输出一个目录） | onefile（输出单个 exe） |
|---|---|---|
| 启动速度 | 快 | 慢，每次运行都要解压到 `%TEMP%\_MEI*` |
| 杀毒软件误报 | 较少 | 较多 |
| 调试与替换 | 容易 | 困难 |
| 分发 | 打成 zip | 一个文件 |

**建议首发用 onedir + zip。**

**平台边界：** PyInstaller 不能交叉编译，每个平台必须在本平台上构建。
- 首发只承诺 **Windows 10/11 x64**。
- macOS 要区分 arm64 和 x86_64。未签名的包会被 Gatekeeper 拦截，需要用户执行 `xattr -d com.apple.quarantine`。签名和公证需要 Apple Developer 账号（**付费**）。
- Linux 要在较旧的 glibc 上构建。

可以用 GitHub Actions 的 windows/macos/ubuntu runner 构建。私有仓库有免费分钟数，Windows 按 2 倍、macOS 按 10 倍消耗（**超出即付费**）。

## B4. 产物清单

| 产物 | 包含 | 不包含 |
|---|---|---|
| `dq-runtime-<ver>-win-x64.zip` | dq 可执行目录、README、config.example、合成示例数据、SHA256SUMS | 单元测试、测试输入、oracle |
| `dq-evalkit-<ver>-win-x64.zip` | runtime 全部内容 + 测试输入（按 `data.lock.json` 拉取）+ 运行 harness（测试驱动程序）+ scorer 代码 + 单元测试 | **oracle**，以及干净数据和 seed |
| `dq-oracle-<dataver>.tar.age` | oracle 文件、oracle.lock.json | 任何代码 |
| dev | 代码仓库本身 + 环境锁文件 | oracle |

**命名建议：** 不要用“带测试/不带测试”这种说法。“测试”同时可以指单元测试、测试输入和标准答案，太含糊。统一用 runtime / evalkit / oracle。

**防止 eval-kit 误带 oracle：**
1. **白名单清单**：打包脚本只复制 manifest 中列出的路径，不用排除式写法。
2. **构建环境中不存在 oracle**：在 CI 的干净 checkout 中构建，CI 没有 oracle 仓库的凭据。
3. **canary 字符串**：数据组在每个 oracle 文件里嵌入 `DQ-ORACLE-CANARY-<uuid>`，CI 扫描所有产物，发现就失败。
4. **文件列表快照测试**：产物的文件列表一旦变化，必须人工确认。

## B5. 未签名 exe + SHA256 能接受吗？

**课程项目可以接受，但要说清楚它的作用范围：**
- SHA256 只能证明文件在传输中没被损坏或替换。
- 而且前提是哈希值通过可信渠道单独发布。如果和文件放在同一个页面，只能防传输损坏。
- 它不能消除 SmartScreen（Windows 对未知程序的拦截提示）的“未知发布者”警告。
- 代码签名证
