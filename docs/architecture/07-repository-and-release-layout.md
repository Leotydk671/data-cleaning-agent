# 仓库与发布布局

> 状态：设计稿，2026-10-31；状态行于 2026-11-01 更新。**代码已提交到 GitHub 私有仓库，`main` 启用分支保护和 Windows/Ubuntu 双平台 CI；Pi 与最薄 CLI 已接入；PyInstaller 打包尚未实现。**
>
> 目的：把“代码、数据、oracle、发布包”分开，保证普通用户拿到的是可直接运行的 runtime，评测人员拿到的是 eval-kit + 加密 oracle-pack。

## 1. 一句话原则

**代码进代码仓库，数据进私有数据仓库，oracle 只走加密 oracle-pack；Git 分支不是隔离手段。**

## 2. 两个仓库

```text
dq-agent/                         # 代码仓库，先私有
├─ agent/                         # Pi/TypeScript（后续）
├─ src/dq_core/                   # Python 内核
├─ tests/                         # T-code + 合成 fixture
├─ docs/                          # 架构、评测、数据契约
├─ scripts/                       # bootstrap、build_release、scan
├─ workspace/.gitkeep             # 只放空模板
├─ data.lock.json                 # 引用 public bundle，不含 oracle
├─ environment.yml                # 开发环境
├─ pyproject.toml
├─ .gitignore
├─ .gitattributes
└─ .github/workflows/ci.yml       # 只跑代码测试
```

```text
dq-data-private/                  # 私有数据仓库，只数据组可达
├─ public/<data-version>/         # 带噪输入 + manifest（可发布）
├─ private/<data-version>/        # oracle、噪声日志、canary、eval.py
└─ releases/                      # 加密 oracle-pack
```

**不要**把 `private/`、`oracle/`、真实数据放进代码仓库。`workspace/` 只保留空模板；运行时数据由使用者自己创建。

## 3. 分支模型

| 分支/标签 | 用途 | 规则 |
| :--- | :--- | :--- |
| `main` | 可发布代码 | 受保护；禁止直推；PR + CI；squash 合并 |
| `<name>/<topic>` | 个人功能分支 | 从 `main` 切出；PR 回 `main` |
| `data-<version>` | 数据版本引用（可选） | 只放 `data.lock.json` 和说明，不放数据 |
| `vX.Y.Z` tag | 发布 | 只能打在 `main`；从 tag 构建制品 |

**不使用 `oracle` 明文分支。** Git 分支是版本组织方式，不是访问控制：有仓库读权限的人可以读取所有分支和历史；默认 clone 也会带下其他分支对象。即使使用孤儿分支、永不合并、`--single-branch`，也只能降低误操作概率，不能保密。默认方案是独立私有数据仓库；如果坚持单仓库，只能存放加密的 `oracle.tar.age`，密钥必须留在库外。

> GitHub 个人账号的私有仓库只能给协作者写权限；需要只读评测人员时，使用 organization（组织）仓库分配 Read/Write。GitHub Free 的私有仓库不能启用 branch protection/ruleset；需要学生包 Pro 或 Team，或者用 CI + 书面约定替代。

## 4. `data.lock.json`

代码仓库只引用数据版本，不携带数据本身。

| 字段 | 含义 |
| :--- | :--- |
| `dataset_id` | 数据集标识 |
| `data_version` | 例如 `2026.11a` |
| `public_bundle_sha256` | public bundle 内容哈希 |
| `public_files` | public 文件白名单 |
| `eval_contract_version` | 评测接口版本 |
| `source` | 私有数据仓库的 release 标识或内部下载方式 |

不要写 oracle 路径、噪声日志路径、评测脚本源码。

## 5. 四个发布 profile

| profile | 包含 | 不含 | 谁可以拿 |
| :--- | :--- | :--- | :--- |
| `runtime` | `src/dq_core`、`agent`（后续）、依赖锁、配置模板、README、LICENSE、manifest | 测试代码、测试输入、oracle | 普通用户/部署方 |
| `eval-kit` | 评分器、测试代码、`workspace/` 模板、`data.lock.json`、public 测试输入 | oracle | 评测人员、agent 开发者 |
| `oracle-pack` | 仅 oracle、schema、sha256 manifest | 任何代码 | 数据组、指定评测人员 |
| `dev` | 代码仓库 tag（含测试代码 + 合成 fixture） | oracle、真实测试输入 | 4 名开发者 |

**“带测试/不带测试”要拆成三种东西**：

- `T-code`：测试代码和评分器逻辑；
- `T-input`：测试输入/public bundle；
- `T-oracle`：答案、期望输出、标签。

`runtime` 三者都不含；`eval-kit` 含 `T-code` 和 public `T-input`；`oracle-pack` 只含 `T-oracle`。

## 6. 构建流程

### 6.1 通用原则

- 只从 `git archive <tag>` 构建，不从开发者的工作目录构建；
- 构建脚本使用白名单复制，不使用“排除黑名单”；
- 构建后在 CI 里列出 `dist/` 文件，出现 `tests|docs|workspace/private|oracle|.env` 就失败；
- `oracle-pack` 永不上 GitHub Release。

### 6.2 `runtime`（Windows x64 先行）

```text
git archive --format=zip --prefix=dq-runtime/ -o build/source.zip <tag>
# 解压到 build/src
python -m venv build/venv
build/venv/Scripts/python -m pip install -r requirements.lock
build/venv/Scripts/python -m pip install pyinstaller==<fixed>
build/venv/Scripts/pyinstaller --clean --noconfirm dq_core.spec
# 产物：dist/dq_core/（onedir）
```

要求：

- `--onedir`，不要 `--onefile`；
- 入口 `entry.py` 只调用 `dq_core.cli:main`；
- `collect_dynamic_libs("pyarrow")`、`collect_data_files("pyarrow")`、`tzdata`；
- `excludes=["pytest","pandas.tests","numpy.tests","pyarrow.tests","tkinter","IPython"]`；
- `upx=False`，减少杀毒误报；
- 产物 zip 附 `SHA256SUMS`。

### 6.3 `eval-kit`

- 从同一个 tag 构建，但包含 `tests/`、`eval/`、`scripts/`；
- 不包含 oracle；
- 用 dummy oracle 跑一次评分器，确认输出格式；
- 附 `data.lock.json` 和 public 测试输入的 hash。

### 6.4 `oracle-pack`

- 只在数据组机器构建；
- 内容：oracle、schema、sha256 manifest；
- 用 age 或 gpg 按人加密；
- 不进入 GitHub Release，不进入代码仓库；
- 解密后先校验 hash，再评分；评分后删除明文。

## 7. 开发环境

```powershell
.\scripts\bootstrap-dev.ps1 -Proxy http://127.0.0.1:7891
```

它会：

1. 在项目内创建 `.conda`；
2. 把 conda 包缓存放 `.conda-pkgs`；
3. 禁用 channel notices（否则 conda 会尝试写用户缓存）；
4. 安装 `numpy=1.26`、`pandas=2.2`、`pyarrow=14.0.2`、`pytest`；
5. 以 editable 模式安装本项目；
6. 验证 import。

**`.conda` 只用于开发，不可重定位，不能作为分发物。** 发布用 PyInstaller onedir。

2026-10-31 实测：

- `.conda` 创建成功：Python 3.12.16、numpy 1.26.4、pandas 2.2.3、pyarrow 14.0.2；
- 该环境 **66 passed**；
- 2026-11-01 复测：同一环境 **95 passed**（新增桥接 24 条、档位语义 5 条等）；Node 侧 **29 passed**；
- `.conda` 约 1.5 GB，`.conda-pkgs` 约 1.9 GB；
- conda 会警告“Unable to register environment”，因为 `%USERPROFILE%\.conda\environments.txt` 不可写；不影响直接用 `.conda\python.exe`；
- `conda activate ./.conda` 可能找不到该环境，脚本和文档统一用绝对路径 `.conda\python.exe`。

## 8. CI 与 PR 检查

### 8.1 CI

- 只跑 `pytest` 和合成 fixture；
- 不配置 oracle 凭据；
- 不 checkout 非触发 ref；
- `actions/checkout` 不使用 `fetch-depth: 0`；
- `permissions: contents: read`；
- Windows 和 Ubuntu 各跑一次 Python 3.12。

### 8.2 PR 拒绝规则

出现以下任一情况就拒绝合并：

- 路径/文件名含 `oracle`、`answer`、`gold`、`expected`、`label`；
- 出现 `*.age`、`*.gpg`、`*.oracle.*`；
- 跟踪了 `*.csv`、`*.parquet`，但不在 `tests/fixtures/`；
- 单个文件超过 1 MB；
- `workspace/` 下有非 `.gitkeep` 文件；
- 修改 `data.lock.json` 但没有数据组审批；
- `git rev-list --max-parents=0 HEAD` 出现多个根提交（说明 oracle 被合进来）；
- CI 日志出现 oracle 路径或数据内容。

## 9. 失败剧本

| 场景 | 早期信号 | 缓解 |
| :--- | :--- | :--- |
| oracle 进 Git 分支 | 仓库体积突增；出现 `oracle` 分支 | 禁止；已发生则视为泄漏，重做 test 集 |
| runtime 误带测试数据 | runtime 包体积异常；扫描发现 CSV/parquet | 白名单构建 + `dist/` 文件清单检查 |
| eval-kit 误带 oracle | 包内出现 oracle 关键字；分数异常高 | 构建后扫描；oracle 单独加密交付 |
| 版本错配 | `data.lock` hash 与 public bundle 不符 | 评测前校验 hash；版本不匹配直接拒绝 |
| 同机评测泄漏 | agent 日志/缓存出现 oracle 值 | 评分阶段才解密；评分后删除明文；独立用户/机器 |
| PyInstaller 缺 DLL | 干净机器 `DLL load failed` | `collect_dynamic_libs`；干净 VM smoke test |
| 中文/空格路径失败 | 只在用户机器上失败 | CI 用中文+空格路径测试；统一 `pathlib` |

## 10. 分阶段

| 阶段 | 做法 |
| :--- | :--- |
| 现在（Pi 已接入、CLI 已打通） | 维护 CI 和 PR 规则、`data.lock` 草案、`.conda` 开发环境；准备真实 LLM 实验（A2） |
| 接入 Pi 后 | Pi 代码进 `agent/`；锁文件；工具白名单负向测试 |
| 第一个可分发包 | Windows x64 PyInstaller onedir zip；runtime + eval-kit |
| 论文/最终交付 | tag 冻结；可选 macOS/Linux；SBOM 和许可证清单 |

## 11. 未实现 / 待拍板

- Git 仓库已初始化（`main`），但尚无 commit、remote 或推送；
- GitHub 私有仓库尚未创建；
- PyInstaller spec、构建锁文件、`entry.py` 和干净机器 smoke test 尚未写；
- `.github/workflows/ci.yml` 已在 GitHub Actions 实跑：Windows / Ubuntu 上跑 Python 测试、Node 测试和仓库策略检查；发布流水线仍未做；
- `T-code` / `T-input` / `T-oracle` 的实际文件清单尚未与数据组确认；
- 3/4/5 三项仍暂缓，见 `operations/open-decisions.md`。

## 12. 已拍板（2026-10-31）

- 首发只支持 Windows 10/11 x64；其他平台等链路稳定后再谈。
- 代码仓库现在私有，结课后转为公开；公开前检查全部历史和个人路径。
- PR 由 Agent 负责人合并；review 由用户和另一名成员承担，至少 1 人批准。
- branch protection 是否启用、oracle 存放与持有人仍待确认；流程见 `../operations/team-workflow.md`。
