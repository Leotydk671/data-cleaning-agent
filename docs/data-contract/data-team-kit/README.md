# 数据组共享仓库操作手册

> 版本：v0.1，2026-10-31。  
> 适用：数据准备、噪声注入、oracle 维护和最终评测。  
> 用法：把这份文档和 `data-team-kit/` 目录一起交给数据组；他们可以让自己的 Agent 按第 0 节的提示词执行。  
> 一句话：**public bundle 可以交给 Agent；private bundle 只给评测；共享仓库是数据组自己的私有仓库，不是代码仓库。**

## 0. 给执行 Agent 的启动提示词

把下面这段原样交给数据组的 Agent，并把尖括号里的信息换成实际值：

```text
你是数据组的数据工程 Agent。请严格按照《数据组共享仓库操作手册 v0.1》执行。

本次任务：
- 共享仓库：<私有数据仓库 URL>
- dataset_id：<例如 dq-001>
- data_version：<例如 v0.1.0>
- 原始数据：<路径或说明>
- 数据负责人：<姓名>
- 是否已有稳定主键：<有/没有；有则说明列名>
- 当前任务定义：<未定/整表清洗/规则泛化/分类/聚类>

硬约束：
1. public bundle 只能包含带噪输入、列名、声明类型和任务说明；绝不能包含 oracle、clean/original 答案列、noise_log、seed、canary 或逐行答案。
2. private bundle 只放 oracle、noise_log、row_mapping、seed 和评测材料，绝不能复制到 Agent 机器或代码仓库。
3. 不重写 Git 历史，不 force push，不删除分支，不把大数据或密钥提交进 Git。
4. 每次改动前先运行 git status；提交前必须运行 check_bundle.py 并通过。
5. 遇到版本冲突、字段含义不明、任务定义未定、文件超过 50 MB、主键不唯一、权限错误时，停下来问人类，不要猜。
6. 只修改本任务相关文件；不要改动别人的数据版本。

执行顺序：
1. 确认仓库和目录结构；
2. 建分支 data/<dataset_id>-<data_version>；
3. 放入原始/干净/带噪数据；
4. 生成 public bundle 和 manifest.public.json；
5. 运行 check_bundle.py 校验；
6. 提交、推送、开 PR；
7. 把 public bundle 的 zip 和 manifest 交给 Agent 侧；private bundle 留在数据组。

最终请输出：改了哪些文件、校验结果、public bundle 的 SHA256、需要人类确认的问题。
```

## 1. 人类先确认的信息

Agent 在开始前必须向人类确认：

| 信息 | 例子 | 为什么需要 |
| :--- | :--- | :--- |
| 共享仓库 URL | `https://github.com/<data-team>/dq-data-private` | 数据组内部私有仓库 |
| `dataset_id` | `dq-001` | 数据版本的唯一标识 |
| `data_version` | `v0.1.0` | 每次交付一个新版本 |
| 原始数据位置 | 本地目录/网盘 | 不能覆盖原始数据 |
| 主键 | `_rid` 或已有列 | 让 public 和 oracle 能按行对齐 |
| 任务定义 | 未定/整表清洗/规则泛化/分类/聚类 | 不明确就不要硬造 split |
| 数据负责人 | 姓名 | 版本和 oracle 的责任人 |
| 评测负责人 | 姓名 | 只有此人运行 test oracle |

如果任务定义还没定，写 `unspecified`，不要为了填字段硬造 train/test split。

## 2. 术语一分钟

| 术语 | 意思 |
| :--- | :--- |
| 仓库（repo） | 一个带版本历史的文件夹 |
| clone | 把远程仓库复制到本地 |
| branch（分支） | 一条独立的工作线，不直接影响 main |
| commit | 一次本地保存，带说明 |
| push | 把本地 commit 传到远程 |
| PR（Pull Request） | 请求把分支合并进 main；可以 review |
| merge | 把 PR 合进 main |
| tag | 给某个 commit 起固定版本名，例如 `data-dq-001-v0.1.0` |
| public bundle | 给 Agent 的输入包：带噪数据 + 说明，不含答案 |
| private bundle | 给评测的答案包：oracle、噪声日志、seed，不给 Agent |
| oracle | 注入噪声前的干净数据，是评测答案 |
| manifest | 描述数据版本、文件、哈希、列和任务的 JSON 清单 |
| SHA-256 | 文件指纹；用来确认文件没有被换掉 |

## 3. 仓库结构

共享仓库是**数据组内部的私有仓库**，不要和代码仓库 `data-quality-agent` 混在一起。

```text
dq-data-private/
├─ README.md
├─ .gitignore
├─ .gitattributes
├─ data/
│  ├─ raw/<dataset_id>/<version>/        # 原始数据；只读，不覆盖
│  ├─ clean/<dataset_id>/<version>/      # 干净数据；答案，private
│  └─ noisy/<dataset_id>/<version>/      # 完整带噪数据；private
├─ public/<dataset_id>/<version>/        # 给 Agent 的 bundle（可导出）
│  ├─ data.csv 或 data.parquet
│  ├─ manifest.public.json
│  └─ task.md
├─ private/<dataset_id>/<version>/       # 只给评测
│  ├─ oracle.csv
│  ├─ noise_log.csv
│  ├─ row_mapping.csv
│  └─ manifest.private.json
├─ scripts/
│  ├─ inject_noise.py
│  ├─ build_public_bundle.py
│  └─ evaluate.py
└─ releases/                              # 可选：打包好的 zip
```

**重要**：不要为了把 `public/` 给 Agent 侧看，就把 Agent 负责人加进整个私有数据仓库；那样他也能看到 `private/`。正确做法是把 `public/` 打成 zip 发给他，或者单独建一个只含 public bundle 的仓库。

## 4. 数据分层

| 目录 | 内容 | 谁能看 | 能否进 Git |
| :--- | :--- | :--- | :--- |
| `raw/` | 原始数据 | 数据组 | 小文件可以；大文件用共享盘 |
| `clean/` | 干净数据 | 数据组 + 评测 | 是答案，按 private 处理 |
| `noisy/` | 完整带噪数据 | 数据组 | 生成 public 前的中间产物 |
| `public/` | 带噪输入、manifest、任务说明 | Agent 侧 | 可以，但只能含 public 内容 |
| `private/` | oracle、噪声日志、seed、row_mapping | 数据组 + 评测 | 只进私有数据仓库 |

如果单个文件超过 **50 MB**，或整个版本超过 **200 MB**，先停下来问人类，不要直接提交。可以用私有 Release、共享盘或 Git LFS；但不要把大文件硬塞进普通 Git 历史。

## 5. 版本与命名

- `dataset_id`：只用小写字母、数字和短横线，例如 `dq-001`。
- `version`：`v0.1.0`、`v0.1.1`；每次交付新版本，不覆盖旧版本。
- 分支：`data/<dataset_id>-<version>`，例如 `data/dq-001-v0.1.0`。
- tag：`data-<dataset_id>-<version>`，例如 `data-dq-001-v0.1.0`。
- 提交信息：`data(<dataset_id>): add <version> public bundle`。

不要用“最终版”“最新”“改好的”这种无法复现的名字。

## 6. public bundle 规范

目录：

```text
public/<dataset_id>/<version>/
├─ data.csv 或 data.parquet
├─ manifest.public.json
└─ task.md
```

### 6.1 必须包含

- 带噪数据；
- 列名和声明类型；
- 任务说明；
- 稳定的行标识（如果已有主键就保留；没有则按下面规则加 `_rid`）；
- 缺失值、日期、金额的约定；
- `manifest.public.json` 里的文件 SHA-256。

### 6.2 绝不能包含

- oracle / clean / original / ground_truth 列；
- `noise_log.csv`；
- 随机种子、注入脚本的答案参数；
- canary 标记；
- 逐行答案、标签或评分结果；
- 任何指向 `private/` 的路径。

### 6.3 `task.md` 写法

`task.md` 是给人看的任务说明，至少写：

```markdown
# 任务

## 目标
把带噪表格清洗成可直接用于后续分析的数据。

## 输入
- `data.csv`：UTF-8，第一行是表头。
- 声明类型见 `manifest.public.json`。
- 缺失值用空字符串表示。

## 输出
- 保持列名不变（除非任务明确要求改名）。
- 输出完整表格，不要只输出问题行。
- 不要编造无法从数据中推断的值。

## 已知约束
- `_rid` 必须保持不变。
- 日期使用 ISO 8601；金额保留原始精度。
```

任务定义还没定时，不要把任务写成“必须做分类/聚类”；写“后续任务待定”。

## 7. private bundle 规范

目录：

```text
private/<dataset_id>/<version>/
├─ oracle.csv
├─ noise_log.csv
├─ row_mapping.csv
└─ manifest.private.json
```

### 7.1 `noise_log.csv`

至少包含：

| 字段 | 含义 |
| :--- | :--- |
| `rid` | 被修改的行 |
| `column` | 被修改的列 |
| `noise_type` | 缺失、异常、格式、重复、单位、日期等 |
| `original_value` | 原值 |
| `noisy_value` | 注入后的值 |
| `derived_from_rid` | 新增/重复行的来源 |
| `injected_at` | 注入时间或批次 |
| `seed` | 随机种子（如果使用） |

**这张表等于答案，不能进 public。**

### 7.2 `manifest.private.json`

至少包含：

```json
{
  "schema_version": 1,
  "dataset_id": "dq-001",
  "data_version": "v0.1.0",
  "public_manifest_sha256": "<public manifest 的 SHA-256>",
  "created_at": "2026-10-31T12:00:00+08:00",
  "owner": "<数据负责人>",
  "files": [
    {"path": "oracle.csv", "sha256": "<64 hex>", "bytes": 12345},
    {"path": "noise_log.csv", "sha256": "<64 hex>", "bytes": 2345},
    {"path": "row_mapping.csv", "sha256": "<64 hex>", "bytes": 3456}
  ],
  "seed": 12345
}
```

这个文件只留在 `private/`，不要复制到 Agent 机器。

## 8. 操作步骤

### 8.0 建共享私有仓库（数据负责人操作）

1. 登录 GitHub，点 **New repository**。
2. Owner 选数据负责人的账号；仓库名填 `dq-data-private`；可见性选 **Private**。
3. 不要勾选自动生成 README、`.gitignore` 或 license；创建空仓库。
4. 进入 **Settings → Collaborators**，只邀请数据组和评测人；**不要邀请 Agent 负责人**。
5. 复制仓库的 HTTPS URL，填到本手册第 0 节的 `<私有数据仓库 URL>`。

如果个人账号无法给评测人只读权限，就用 organization（组织）仓库；不要把 Agent 负责人加进来“顺便看 public”。public 用 zip 单独交付。

### 8.1 克隆并检查

```powershell
git clone <私有数据仓库 URL>
Set-Location .\dq-data-private
git status
```

确认 `git status` 没有未提交改动。如果有，先问人类，不要覆盖。

### 8.2 建分支

```powershell
git switch -c data/<dataset_id>-<version>
```

如果分支已存在：

```powershell
git switch data/<dataset_id>-<version>
git pull
```

### 8.3 放入数据

- 原始数据放 `data/raw/<dataset_id>/<version>/`；
- 干净数据放 `data/clean/<dataset_id>/<version>/`；
- 完整带噪数据放 `data/noisy/<dataset_id>/<version>/`。

不要覆盖旧版本；不要改原始文件；不要用 Excel 另存为改变编码或日期格式。

### 8.4 生成 public bundle

1. 从完整带噪数据复制一份到 `public/<dataset_id>/<version>/data.csv`；
2. 删除 oracle/clean/original/ground_truth 等答案列；
3. 确认没有 `noise_log`、`seed`、canary；
4. 写 `task.md`；
5. 写 `manifest.public.json`。

`_rid` 暂定规则：

- 已有稳定主键：保留，并在 manifest 的 `primary_key` 写列名；
- 没有主键：在注入噪声前分配 `_rid`，从 `r000001` 开始；
- 重复行：用 `r000001_dup1`，并在 `row_mapping.csv` 记录来源；
- 不要用物理行号当永久 ID；
- `_split` 暂不强制；如果已有，保留并冻结；没有就不要硬造。

### 8.5 写 public manifest

以 `manifest.public.example.json` 为模板。模板里的 0 哈希和示例字节数只是占位符，必须替换成真实值，否则校验器会失败。至少填：

- `dataset_id`、`data_version`、`created_at`；
- `format`：`csv` 或 `parquet`；
- `task`：未定写 `unspecified`；
- `primary_key`：通常是 `_rid`，没有就写 `null`；
- `split_column`：没有就写 `null`；
- `files`：每个文件的相对路径、SHA-256、字节数；
- `columns`：列名、声明类型、说明；
- `missing_value_policy`。

不要写 oracle 路径、绝对路径、密码或密钥。

### 8.6 运行校验

把 `check_bundle.py` 放在数据仓库根目录或 `scripts/`，然后运行：

```powershell
python .\check_bundle.py --bundle .\public\<dataset_id>\<version>
```

必须看到：

```text
PUBLIC BUNDLE OK
```

如果失败，按错误逐条修复；**不要用 `--skip` 或改脚本绕过检查**。

### 8.7 提交、推送、开 PR

```powershell
git status
git add public/<dataset_id>/<version> private/<dataset_id>/<version> scripts
git commit -m "data(<dataset_id>): add <version> public bundle"
git push -u origin data/<dataset_id>-<version>
```

然后在 GitHub 网页开 PR，目标分支选 `main`。由数据负责人 review 并合并；如果仓库有 branch protection，必须等 CI 通过。

### 8.8 交付给 Agent 侧

打包并计算哈希：

```powershell
Compress-Archive -Path public\<dataset_id>\<version>\* -DestinationPath public-<dataset_id>-<version>.zip -Force
Get-FileHash .\public-<dataset_id>-<version>.zip -Algorithm SHA256
```

只发：

- `public/<dataset_id>/<version>/` 的 zip；
- `manifest.public.json`；
- public bundle 的 SHA-256。

不要发 `private/`、`data/clean/`、`noise_log.csv` 或 seed。

## 9. 校验器做什么

运行环境：Python 3.10+。CSV 只依赖标准库；Parquet 在安装了 pyarrow 时会检查内容，否则只校验文件哈希并给出警告。它不依赖 dq_core。

`check_bundle.py` 会检查：

- manifest 是否存在、字段是否齐全；
- 文件路径是否越界、是否符号链接；
- 文件字节数和 SHA-256 是否匹配；
- 是否出现 oracle/answer/noise_log/seed/canary 等可疑文件名；
- CSV 表头是否重复、是否有控制字符；
- 是否出现答案列；
- `_rid` 是否唯一、是否为空；
- `_split` 是否只含允许值；
- 行数是否大于 0；
- 文件是否超过大小上限。

它不能理解业务语义，也不能证明数据绝对干净；它只做机械检查。语义问题仍要人看。

## 10. 交付前验收清单

- [ ] `public/` 下没有 `oracle`、`clean`、`original`、`noise_log`、`seed`、`canary`；
- [ ] `public/` 没有指向 `private/` 的路径；
- [ ] `manifest.public.json` 的 `dataset_id`、`data_version` 与目录一致；
- [ ] 每个文件的 SHA-256 和字节数匹配；
- [ ] `_rid` 唯一且不为空（如果有主键）；
- [ ] `_split` 只含 `train`、`validation`、`test` 或 `none`（如果存在）；
- [ ] CSV 是 UTF-8，没有重复表头或控制字符；
- [ ] 没有超过 50 MB 的单个文件；
- [ ] `noise_log.csv` 只在 `private/`；
- [ ] `manifest.private.json` 只引用 private 文件；
- [ ] 已打 tag，能复现同一版本；
- [ ] 交给 Agent 侧的 zip 里没有 private 内容。

## 11. 必须停下来问人的情况

遇到以下任一情况，Agent 必须停止：

- 任务定义、主键或 `_split` 含义不明确；
- 需要覆盖旧版本或改写 Git 历史；
- 文件超过 50 MB，或总版本超过 200 MB；
- `_rid` 重复、缺失或无法和 oracle 对齐；
- 需要把 oracle 复制到 Agent 机器；
- 需要把 private 文件发给 Agent 侧；
- Git 冲突、权限错误、push 被拒绝；
- 不确定某一列是不是答案列；
- 需要删除文件或分支。

## 12. 禁止事项

- 不要 force push；
- 不要删除远程分支或 tag；
- 不要用 `git reset --hard` 覆盖别人的工作；
- 不要把 `.env`、token、密码、密钥提交；
- 不要把 test oracle 放进 public 或代码仓库；
- 不要为了“让 Agent 跑起来”而把 private bundle 复制到 Agent 机器；
- 不要把大文件直接塞进普通 Git 历史；
- 不要在 public 里保留 `clean`/`original`/`ground_truth` 列。

## 13. Git 命令速查

```powershell
# 看状态
git status

# 看当前分支
git branch --show-current

# 建分支
git switch -c data/<dataset_id>-<version>

# 提交
git add <文件或目录>
git commit -m "data(<dataset_id>): add <version> public bundle"

# 推送
git push -u origin data/<dataset_id>-<version>

# 打 tag
git tag data-<dataset_id>-<version>
git push origin data-<dataset_id>-<version>
```

遇到冲突时不要自己猜，保留现场并问人类。

## 14. 交付话术

给 Agent 侧发消息时，建议直接写：

```text
数据版本：<dataset_id> / <version>
public bundle：<zip 文件名>
SHA-256：<public bundle zip 的 SHA-256>
manifest：public/<dataset_id>/<version>/manifest.public.json
任务说明：public/<dataset_id>/<version>/task.md
本包不含 oracle、noise_log、seed 或 canary。
```

给评测人发消息时，单独说明 private bundle 的位置，不要把 private 内容抄进群里。

---

相关文档：`../01-dataset-bundle.md`（更完整的数据契约）、`../../evaluation/01-oracle-isolation.md`（oracle 隔离边界）。
