# 咨询 07 综合：Claude 复核后我们改了什么、还差什么

日期：2026-10-31  
范围：只讨论智能体侧的 Python 安全内核 `dq_core`；Pi 尚未接入，四人协作契约仍未开始。

> 时点说明：本文记录咨询 07 时的状态。之后已按咨询 08 实现最小 CLI，测试增加到 66 项；当前口径以 `docs/architecture/05-p0-implementation-status.md` 和 `docs/research/consultation-08-synthesis.md` 为准。

## 0. 一句话结论

Claude 提出的三个主要问题——预览内容没有被审批绑定、语义改写可以绕过字面值审批、日期格式存在 fail-open——都成立，且已在代码里修掉并补了负向测试。它关于“加载层会静默改写”的判断对当前 CSV 路径不成立，但对未来 Excel/Parquet 是有效预警；它关于“Pi 工具边界”和“没有 OS 隔离”的判断仍然成立，因此现在还不能接 Pi。

## 1. Claude 说对了什么

### B1：只校验“文件存在”不等于“人看到的就是要执行的”

原来的 `HostControl._validated_proposal` 只检查：

- `complete.json` 存在且 `complete=True`；
- `proposal_id` 和 `preview_hash` 与提案记录一致；
- `data.parquet`、`diff.parquet`、`summary.json` 三个文件存在。

它没有重算文件内容的哈希。因此同一个可写目录里的进程可以换掉预览文件，而人看到的摘要仍可能来自另一份内容。

现在的做法：

- `complete.json` 记录三个文件的 SHA-256；
- 宿主一次性读取文件字节，重算文件哈希；
- 宿主从同一份字节解析 `data.parquet`、`diff.parquet`、`summary.json`；
- 数据表重算 `table_hash`，diff 重算行内容哈希，再与提案里的 `preview_data_sha256`、`preview_diff_sha256` 对比；
- `summary.json` 必须与提案的 `diff_summary`、`step_summary`、`flags`、`risk`、`impact` 完全一致；
- 审批记录绑定 `approval_summary_sha256` 和预览文件哈希。

对应测试：篡改 `data.parquet`、`diff.parquet`、`summary.json`、`complete.json`，以及“改了内容并同步改哈希”的摘要/数据，都会被 `preview_incomplete` 拒绝。提案本身改了 `diff_summary` 会被 `proposal_corrupt` 拒绝。

仍然不能宣称的：同用户恶意进程如果同时改写提案、`complete.json`、预览文件和全部哈希，仍可重算出一套自洽内容；这不是密码学签名，也不是 OS 隔离。当前只能防意外损坏、崩溃和“校验后换文件”这类错误，不能防有权限的主动攻击。

### H1：按算子名审批会漏掉语义改写

原来的 `map_categories` 和 `standardize_missing` 在小范围改动时可以在 `guarded` 下自动执行。反例：

- 把 `M` 映射成 `F`，只改 1 格，不触发阈值；
- 把有效值 `positive` 声明成缺失哨兵，只改 1 格，不触发阈值；
- 先做缺失标准化，再用众数填充，组合出任意改写。

现在：

- `map_categories` 只要实际改动了单元格，就生成 `semantic_mapping_requires_approval`；
- `standardize_missing` 只要实际改动了单元格，就生成 `missing_standardization_requires_approval`；
- `normalize_text` 如果让不同原值合并成同一个值，生成 `text_normalization_merges_values`；
- 这些 flag 会让 `_risk` 至少到 R3，并在 `guarded` 下强制人工审批。

对应测试覆盖了“只改 1 格仍要求审批”的场景。

仍然要承认的：这不是“按净语义效果分类”的完整实现。它目前是保守策略——语义类算子宁可按算子名要求审批，也不放过。好处是安全；代价是正常清洗也会增加审批负担。后续如果要做实验，可以在有证据生成器的前提下，把“声明为缺失哨兵→null”等低风险改写降为自动，但不能用提示词替代内核判断。

### H2：日期格式的 `None` 被当成“无歧义”是 fail-open

原来的 `_swap_day_month` 遇到 `%x`、`%c`、`%D`、`%y/%m/%d` 等格式返回 `None`，后续逻辑把 `None` 解释成“没有日/月歧义”，于是可以自动执行。

现在：

- 新增 `dates.py` 做格式评估；
- `%x`、`%c`、`%X`、`%a`、`%A`、`%b`、`%B`、`%p`、`%Z` 被视为 locale 相关，直接拒绝；
- `%y` 被视为两位年份，直接拒绝（当前没有显式 century pivot）；
- 其他未知指令直接拒绝；
- `%Y%d%m`、`%Y%m%d` 这类紧凑格式生成 `compact_date_fields`，要求审批；
- `%d/%m/%Y` 这类格式仍做整列双解释解析；如果所有值都能被两种顺序解析且没有反例，标记 `date_order_ambiguous`；
- 只有出现 `13` 日这类反例，或者数据只匹配其中一种顺序，才允许消解歧义；
- `%Y-%m-%d` 和 `%Y/%m/%d` 作为明确的 ISO 风格格式，不做日/月互换。

对应测试覆盖 `%x` 直接拒绝、`%Y%d%m` 触发审批、ISO 日期不误报、日/月歧义和混合格式。

仍然要承认的：用户显式给的格式串是“用户断言”，不是事实。当前实现用它解析，但会用数据反证；如果数据本身无法反证，仍可能把用户错误的格式当成正确格式。正式评测要有独立 gold 或人工抽检。

## 2. Claude 说对了一半的地方

### “加载层静默改写”

Claude 警告 `"01234"` 被读成数字、`"NA"` 被读成缺失。当前实现不会：

- `from_csv` 用 `csv` 模块逐行读，列全部是字符串；
- `"021000"`、`"NA"`、空串在 T8 测试里都有往返断言；
- 类型转换必须显式调用 `cast_type`，且前导零会拒绝。

但它的预警对后续格式层是有效的：Excel 会把 `021000` 变成数字、把空单元格变成 NaN，Parquet 也有嵌套类型和时区问题。接多格式时不能直接套用 CSV 假设。

### “verify 由模型挑检查项”

这是真的，但 `verify` 是只读工具，不是安全边界。模型可以只挑容易通过的断言，从而在报告里显得“验证通过”。这不是数据被改坏的问题，而是评测可信度问题。正式评测不能让模型自证；应由独立评测器、gold 和固定不变量检查。

### “ask_user 社会工程”

这是真的。`ask_user` 的选项文字和问题框架都由模型控制，用户可能因为“刚才已经同意过”而在审批框里顺手批准。当前 `ask_user` 还没有宿主实现；接 CLI 时必须遵守：

- `ask_user` 的回答永远不能转换成审批；
- 审批界面只渲染内核计算的 diff、计数和文件哈希；
- 模型写的解释单独放在“模型说明（不可信）”区域；
- `ask_user` 选项禁止出现“批准/提交”语义，并限制频率。

## 3. 现在还不能接 Pi 的原因

不是 Python 内核不够，而是 Pi 的工具面还没有被锁住。

Pi 默认可能带 Bash、Read、Write、Edit、Web。只要这些工具对模型可见，模型就可以绕过 6 个领域工具，直接改文件、读 oracle、伪造审批。接入 Pi 的第一件事不是调提示词，而是做负向验收：

1. 用 mock provider 抓取发给模型的真实请求，断言 `tools` 恰好等于 7 个白名单工具；
2. 让 mock 模型返回 `bash`、`read`、`write`、`web_fetch` 的 tool call，断言宿主拒绝、没有子进程、没有文件变更、没有网络连接；
3. 在数据目录放 `.pi/`、extensions、`AGENTS.md`、skills，断言它们没有被加载；
4. 让模型在 `commit_plan` 里附带 `approval_token` 或 `revert` 参数，断言 schema 拒绝；
5. 在只读容器、无网络、仅一个工作目录可写的环境里再跑一遍。

在这些测试通过之前，48/48 项 pytest 只能证明 Python worker 的安全，不能证明 Pi 的安全。

## 4. 当前实现边界

已实现：

- `review` / `guarded` 闭环；
- 6 个领域工具 + `ask_user` 名称约束；
- 审批 token 只走宿主；
- 预览原子生成、逐文件哈希、语义哈希复核；
- 语义改写和日期不确定的审批 flag；
- 事件哈希链、CAS、祖先回滚；
- 48 项测试通过。

未实现/不能宣称：

- Pi 未接入，Node/npm 未安装；
- 没有 OS 隔离，不能宣称“Agent 无法读取 oracle”；
- `auto` 被代码拒绝；
- `convert_unit` 缺证据生成器，实际不可用；
- `handle_outliers` 未实现；
- 只有 CSV 输入；
- 没有正式 CLI/桌面端；
- 审批摘要不是外部签名，不能防同用户主动重算。

## 5. 建议的下一步

1. 先把 `docs/architecture/05-p0-implementation-status.md` 的 48 项测试和残余风险当作对外口径；
2. 接 Pi 前先做工具白名单负向测试，再做最小 CLI 审批流；
3. 再做 `ask_user` 的结构化选项和“不能转审批”约束；
4. 最后才做 OS 隔离、阈值实验和 `auto` 红队评测；
5. 数据组的带噪数据集就绪后，用 gold 测“误改率、漏检率、审批次数”，不要用模型自报的 `verify` 当分数。
