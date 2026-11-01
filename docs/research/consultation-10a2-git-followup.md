# 10a2：分发布、合并契约与失败剧本

> 以下均为**建议方案**，目前未实现任何隔离或打包。

## 1. 四个 profile

**"测试"拆成三种东西，不再混用：**

| 代号 | 含义 | 可进代码仓库？ |
|---|---|---|
| T-code | 测试代码（单元测试、评分器逻辑） | 是 |
| T-input | 测试输入（题目、public bundle） | 否，用 `data.lock.json` 引用 |
| T-oracle | 答案、期望输出、标签 | 永不进入 |

| profile | 包含 | 不含 | 谁可以拿 | 命名/版本 | 最小验收 |
|---|---|---|---|---|---|
| runtime | agent 代码、依赖锁、配置模板、LICENSE、manifest | T-code、T-input、T-oracle | 使用者/部署方 | `proj-runtime-v1.2.0.tar.gz` | 干净环境能安装，`--version` 与 tag 一致，合成样例能跑通 |
| eval-kit | 评分器、T-code、`workspace/` 模板、`data.lock.json`、T-input（public） | T-oracle | 评测人员、agent 开发者 | `proj-evalkit-v1.2.0+data-2026.11a` | 用 dummy oracle 产出合法分数格式；扫描确认无 oracle 文件 |
| oracle-pack | 仅 T-oracle、schema、sha256 manifest | 任何代码 | 数据组、指定评测人员 | `proj-oracle-data-2026.11a.tar.age` | 解密后 hash 一致，schema 校验通过，能被同版本 eval-kit 加载 |
| dev | 代码仓库 tag（含 T-code 和合成 fixture） | T-oracle、真实 T-input | 4 名开发者 | Git tag `v1.2.0`，不单独打包 | CI 全绿，`git archive` 白名单检查通过 |

## 2. 交付方式

| 方式 | 适用 | 不适用 |
|---|---|---|
| 公开 release | runtime（确定开源时） | eval-kit、oracle |
| 私有 release | runtime、eval-kit | oracle（协作者都能下载） |
| 手工发送 | 不建议，无审计、易错版本 | — |
| 加密压缩包（age/gpg，按人加公钥） | **oracle-pack 默认选择** | — |
| 只在评测机构建/拉取 | oracle 的理想终态 | 当前阶段人力不足时可延后 |

**同机运行的风险与缓解**

- 风险：agent 进程能读同一用户可读的 oracle 文件，或从日志、缓存、`workspace/` 残留中拿到答案。
- 最小缓解（仍属防呆，不防恶意）：
  1. 评分阶段才解密 oracle，并放在 agent 工作目录之外。
  2. agent 结束后再评分。
  3. 评分后删除 oracle 明文。
  4. 条件允许时用独立 OS 用户或容器，且不挂载 oracle。

**发布包内容**

| 项 | runtime | eval-kit | oracle-pack |
|---|---|---|---|
| `workspace/` 模板（空） | 否 | 是 | 否 |
| 示例数据 | 仅合成 | 仅合成或 public | 否 |
| README | 是 | 是 | 简短版：版本、解密方式、配对的 eval-kit |
| LICENSE | 是 | 是 | 是（数据许可） |
| manifest（tag、commit、数据版本、sha256） | 是 | 是 | 是 |

**干净机器 smoke test 最少测：**

1. 校验 sha256。
2. 无网安装依赖（或锁定版本）。
3. 用合成数据跑通 runtime。
4. eval-kit + dummy oracle 产出分数。
5. 文件名、内容扫描无 oracle 关键字或路径。
6. manifest 版本与 tag 一致。

## 3. 四人合并最小 Git 契约

| 项 | 规定 |
|---|---|
| 目录 | `agent/` 代码；`eval/` 评分器；`tests/` T-code + 合成 fixture；`docs/`；`scripts/`；`workspace/` 只放 `.gitkeep`；`private/` 永远被忽略；**无 `data/`、无 `oracle/`** |
| 分支 | `main` 受保护；功能分支 `<人>/<主题>`；PR 需 1 人审批 + CI 绿；squash 合并 |
| 数据版本 | 数据组发布 `data-YYYY.MMx`（附 sha256）；代码只通过 `data.lock.json` 引用版本号和 hash |
| `.gitignore` | `workspace/*`、`private/`、`*.age`、`*.oracle.*`、`data/`、`.env` |
| `.gitattributes` | `export-ignore`：`tests/`、`docs/`、`scripts/`，供 runtime 使用 `git archive` |
| LFS | 代码仓库不用；大数据进数据仓库或外部存储 |
| CI | 只跑 T-code + 合成 fixture；不配置 oracle 凭据；拉取 public bundle 时校验 hash |
| PR 拒绝条件 | 出现 `oracle`、`answer`、`gold`、`label`、`expected_output` 路径；`*.age` 文件；超过 1MB 的数据文件；`workspace/` 下有非 `.gitkeep` 文件；改动 `data.lock.json` 但未由数据组审批 |
| tag/制品 | 代码 `vX.Y.Z`；制品名见第 1 节；制品只从 tag 构建 |
| 职责 | 数据组：数据仓库、public bundle、oracle-pack 加密与分发、`data.lock` 审批。agent 侧：代码、CI、runtime/eval-kit 打包、白名单 |

## 4. 失败剧本

| 场景 | 失败剧本 | 早期信号 | 缓解 |
|---|---|---|---|
| oracle 放 Git 分支 | 被 clone 或 fork 后永久扩散；分数失真 | 出现 `oracle`/`answers` 分支；仓库体积突增 | 禁止；已发生则视为泄漏，作废该数据版本并重做 test |
| 三个 artifact 分发 | 版本错配；oracle 混入 eval-kit；手工发错人 | 分数异常偏高；manifest 版本不一致；有人"临时"发 zip | 白名单构建 + 扫描；配对版本写入 manifest；oracle 只走加密包 |
| 四人 monorepo 合并 | 数据被顺手提交；目录冲突；`workspace` 残留入库 | 首个 PR 体积过大；多处出现 `data/` | 先合并骨架和 CI 拒绝规则，再逐人迁入；一律走 PR |

**1–2 周最小行动顺序**（评测执行与分数可见性、任务定义、`_rid`/`_split`/噪声日志三项暂缓）：

1. 清点现有仓库和历史中是否已有 oracle（已有则按泄漏处理）。
2. 建代码仓库骨架：目录、`.gitignore`、`.gitattributes`、受保护 `main`。
3. 加 CI 与 PR 拒绝检查。
4. 数据组建私有数据仓库，发布首个 `data-` 版本，并在代码仓库提交 `data.lock.json`。
5. 四人按 PR 逐个迁入代码。
6. 写白名单打包脚本，从 tag 产出 runtime/eval-kit。
7. 演练一次 oracle-pack 加密分发，并做干净机器 smoke test。

**需用户拍板（按优先级）：**

1. 数据存放：私有仓库还是库外存储。
2. oracle 持有人名单与加密工具（age 或 gpg）。
3. 是否允许同机评测；不允许时谁提供评测机。
4. runtime 是否公开及其许可证。
5. 版本号规则与 `data.lock` 审批人。

