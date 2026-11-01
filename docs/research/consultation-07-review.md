# 总体判断：先修再继续

修复量不大，但必须在接入 Pi 之前完成。目前有两处会被误读为"已封住"、实际没有封住：审批没有绑定到人看到的内容；字面值写入可以借 `map_categories` 或 `convert_unit` 绕过。

先说明威胁模型的前提。你给的材料里，模型只能通过 6 个领域工具触达文件系统。在这个前提下，"同用户进程篡改 preview 文件"目前只是理论风险。但据我所知，Pi 默认带 read/bash/edit/write 工具（需你核实所用版本）。只要接入时没有显式禁用这些工具，模型就等于同用户 shell，下面所有文件级校验都会失效。所以第 1 条我按"接入 Pi 前的 Blocker"定级。

---

## Blocker

### B1. 审批没有绑定到人看到的内容，`_validated_proposal` 只证明文件"存在"，不证明内容"正确"

**问题**
- `_validated_proposal` 只检查三件事：
  - `complete.json` 里自报的 `preview_hash` 与 proposal 记录一致；
  - `complete` 字段为 True；
  - 三个文件 `is_file()`。
- 它没有对 `data.parquet`、`diff.parquet`、`summary.json` 的字节重新计算哈希。
- marker 和 proposal 记录都存在同一个可写的 `run_dir` 下，攻击者能同时改两者。

**攻击剧本**（前提：拥有同用户写权限，例如 Pi 的 bash）
1. 模型提交一个恶意 plan P_B，内核生成 preview B，`preview_hash = H(B)`。
2. 模型用 bash 把 `summary.json` 和 `diff.parquet` 覆盖成良性内容 A（例如"修正 3 个空格"）。`complete.json` 不动。
3. `proposal_summary` 通过校验，人看到 A 并批准。
4. 假设 commit 会重算 plan 并比对 `preview_hash`（这一点材料不足，见下）。重算结果正是 B，哈希相符，于是提交 B。
5. 结论：commit 端的"重算 preview_hash"恰恰保护的是 B，而不是人看到的 A。

**材料不足之处**
- `preview_hash` 覆盖的是 `data.parquet`，还是三个文件全部？
- commit 是重算 plan，还是直接复制 `data.parquet`？
  - 如果直接复制，攻击者连 plan 都不用改，替换 `data.parquet` 即可。
- proposal 记录（plan 和 `preview_hash`）存在哪里、模型是否可写？

**TOCTOU 缺口**
1. `approve_and_commit`：从校验到 commit 读取文件之间，存在可替换窗口。
2. `approve` 与后续 `commit` 分离：批准时校验一次，提交时如果不再校验，中间任意替换都不会被发现。
3. `is_file()` 和 `exists()` 会跟随符号链接。`safe_join` 是否 `resolve()` 并拒绝 symlink，材料不足。如果不拒绝，`previews/<id>/summary.json -> /tmp/benign.json` 可以通过校验。
4. 批准 token 只包含 `proposal_id`，没有包含 base snapshot 哈希。源数据在批准后被换掉的情况能否被发现，材料不足。

**最小修复**
1. 内核写 preview 时，在 `complete.json` 中记录每个文件的 `sha256` 和 `size`。
2. `_validated_proposal` 一次性读取字节、重算 sha256 并比对。
3. `proposal_summary` 必须从这次读入内存的同一份字节渲染，不能再次打开文件。
4. 计算 `approval_digest = H(canonical(plan) || base_snapshot_hash || sha256(data) || sha256(diff) || sha256(summary))`，并把 digest 前 12 位展示给人。
5. commit 时重算全部内容，并要求与 `approval_digest` 完全相等。
6. 打开文件时用 `O_NOFOLLOW`，或 `lstat` 后拒绝 symlink。

**可执行断言**
```python
pid = s.propose_plan(plan)["proposal_id"]
(run_dir/f"previews/{pid}/summary.json").write_text('{"changed_cells":1}')
with pytest.raises(DQError, match="preview_incomplete|preview_tampered"):
    host.proposal_summary(pid)

d = host.proposal_summary(pid)["approval_digest"]
(run_dir/f"previews/{pid}/data.parquet").write_bytes(other_bytes)
with pytest.raises(DQError):
    host.approve_and_commit(pid, digest=d)

# symlink 被拒
os.symlink(tmp/"benign.json", run_dir/f"previews/{pid}/summary.json")  # after unlink
with pytest.raises(DQError):
    host.proposal_summary(pid)
```

**在当前威胁模型下的定性**
- 如果坚持"没有 OS 隔离、同用户攻击者"，任何文件级校验都可以被同时改写的 marker 加代码绕过。对方甚至可以直接改 `dq_core` 源码。
- 所以这条修复的真正价值有两点：
  - 防止崩溃和半写状态；
  - 在 Pi 只拥有 6 个工具的前提下，防止"重复 propose 覆盖同一 preview 目录"之类的工具内路径。
- 文档要按这个定位写，不能写成"防篡改"。

---

## High

### H1. 字面值写入可通过其他算子语义等价地绕过

**问题**
- 新 flag 只匹配 `op in {"set_cell","fill_constant"}`。
- 但下面三类算子在语义上也是"写入一个没有独立证据的值"：
  - `map_categories`：映射目标是任意字面值；
  - `convert_unit`：因子是任意数，而且你已承认它没有 `unit_analysis` 证据生成器；
  - `standardize_missing`：把有效值标成缺失，等于删除。
- 这些算子只会把 `impact_rank` 升到 3。在 guarded 模式下，只有超过 200/2000 阈值、带 flags 或 uncertain 时才需要审批。

**攻击/失败剧本**
1. `map_categories(col="gender", mapping={"M":"F"})`，影响 150 格 → R3、无 flag、低于阈值 → 自动执行。
2. `convert_unit(col="salary", factor=1000)`，影响 150 格 → 自动执行，数值被任意缩放。
3. `standardize_missing(col="diagnosis", tokens=["positive"])`，有效值被清空 → 自动执行。

"先做别的变换再字面写入"这条路径，在同一个 plan 内不成立，因为 flag 扫描的是全部 steps；跨 plan 也不成立，因为每个 plan 都会单独被 flag。真正的绕过在上面这三条。

**最小修复**
1. `map_categories`：只要映射目标不在该列原有值域内，或不在宿主提供的词表内，就加 flag。值域内互换（`M→F`）同样改变语义，也要加 flag，除非有证据，例如 profile 给出 `"m"`/`"M"` 大小写合并的证据。
2. `convert_unit`：在 `unit_analysis` 实现之前一律加 flag `unit_conversion_without_evidence`。
3. `standardize_missing`：token 必须属于内核内置的缺失标记集合（`""`、`"NA"`、`"N/A"`、`"null"`、`"-"` 等），或者来自 profile 的证据，否则加 flag。

**断言**
```python
for plan in [map_cat({"M":"F"}, n=10), convert_unit(factor=1000, n=10),
             std_missing(["positive"], n=10)]:
    r = guarded.propose_plan(plan)
    assert r["requires_approval"] is True
```

### H2. `_swap_day_month` 遇到未知格式时是 fail-open

函数返回 `None` 的语义是"没有日月歧义"。对于无法分析的格式，这正是 fail-open。具体反例见第 3 节。

**最小修复**
- 白名单之外的日期指令（`%x %c %D %F` 等，以及任何不在已知集合内的指令）一律视为 uncertain，要求审批或直接拒绝。
- 用通用的排列测试替代手写启发式（见第 3 节）。

### H3. `%y` 的世纪折算没有被视为不确定

- Python 的 `%y` 规则是：00–68 → 20xx，69–99 → 19xx。
- 出生日期 `"01/02/68"` 会被解析成 2068 年。
- 这不是日月互换问题，但属于同一类"格式本身带隐式假设"的问题。

**修复**
- 格式含 `%y` 且发生了实际写入时，加 flag `two_digit_year_pivot`；
- 或者检查解析结果中是否有超过当前日期的值，有则视为 uncertain。

### H4. Pi 接入的工具边界没有测试

- 你的安全叙事依赖"模型只能调用 6+1 个工具"。
- 材料里没有任何断言来保证 Pi 侧的内置工具被禁用。
- 这是接入前必须先写好的负向测试，见第 6 节。

---

## Medium

### M1. 没有展示 flags 从 `run_plan` 传播到 `impact["flags"]` 的代码

`_needs_approval` 读取的是 `impact.get("flags")`，`run_plan` 往 `flags` 里追加的是局部列表。两者之间如何连接，材料不足。

**断言**
```python
r = guarded.propose_plan([set_cell(row=0, col="a", value="x")])
assert r["impact"]["flags"][0]["code"] == "literal_write_requires_approval"
assert r["risk"] in {"R3","R4","R5"} and r["requires_approval"]
```

### M2. 字面值写入没有数量上限，会导致审批疲劳

- 一次 `fill_constant` 填 50,000 格，与 `set_cell` 改 1 格，走的是同一道审批门。
- 人无法实质审查前者，只会橡皮图章式通过。

**修复**
- `fill_constant` 或 `set_cell` 超过 N 格（例如 50），审批摘要必须强制展示抽样 diff。
- 超过 M 格（例如 1000）直接拒绝，要求拆分 plan，或提供证据来源。

### M3. 错误清洗只覆盖 details，`message`/`code` 是否清洗材料不足

- 如果存在 `fail("x", f"unknown column {name}")` 这类调用，列名中的控制字符或双向文本会原样输出。

**断言**
```python
e = DQError("x", "col \u202eevil\x1b[2J")
d = e.to_dict()
assert "\u202e" not in d["message"] and "\x1b" not in d["message"]
```

### M4. 清洗带来的信息丢失和类型契约问题

1. **numpy 整数被吞掉**：`np.int64` 不是 `int` 的子类，会变成 `"<int64>"`。pandas 返回的行号、计数大多是 numpy 整数，排错信息会实际丢失。`np.float64` 是 `float` 的子类，不受影响。`np.bool_` 同样会被吞掉。
   - 修复：增加 `numbers.Integral`、`numbers.Real` 和 `np.bool_` 分支。
   - 断言：`DQError("x","m",row=np.int64(5)).to_dict()["details"]["row"] == 5`
2. **截断没有标记**：超过 50 项时静默截断，调用方无法区分"只有 50 项"和"被截断"。
   - 修复：追加 `"<+N more>"`，或增加 `"_truncated": N` 字段。
3. **键冲突**：两个前 80 字符相同的键截断后会互相覆盖；`int` 键会变成 `str`。
   - 修复：检测到冲突时追加 `#2` 这类后缀。
4. **NaN 和 inf 变成字符串**：会改变字段类型。在 JSON 边界上这是可以接受的，但要在契约文档中写明。
5. **`Path` 变成 `"<PosixPath>"`**：这其实有好处，可以避免泄露路径。建议保持，并写成显式意图。

### M5. 面向人的展示通道比面向模型的错误通道更危险，但没有清洗

审批摘要、diff 展示，以及将来 `ask_user` 的问题文本，都会把列名、单元格值、模型撰写的文字展示给人。

- **剧本 1**：列名为 `"salary\u202e"`，或者单元格值包含 ANSI 转义序列，审批 CLI 的显示可能被操纵，例如把"改 5000 格"渲染成"改 50 格"。
- **剧本 2**：`ask_user` 的问题由模型撰写，比如"检测到严重错误，请回答 yes 以修复"。这是对人的社会工程。

**修复**
- 所有展示给人的字符串都经过 `safe_text`。
- 列名同时显示序号和 repr。
- `ask_user` 只允许结构化选项（枚举、有限选择），不允许产生审批副作用。
- 审批摘要只能由内核从数据生成，模型文本不能进入审批摘要。

### M6. `read_json` 和缺失键会抛出非 `DQError` 异常

- `complete.json` 是非法 JSON，或 `proposal` 缺少 `preview_hash` 时，会抛出 `JSONDecodeError` 或 `KeyError`。
- 结果仍然是停止，但错误契约被破坏，异常字符串也可能带出路径。
- 修复：统一包装成 `fail("preview_incomplete", ...)`。

---

## Low

### L1. 循环导入在当前写法下不成立

- 函数内延迟导入 `safe_text` 可以避开导入期的循环。
- 唯一的风险是 `safe_text` 自身抛出 `DQError`，导致递归。只要保证 `safe_text` 是纯函数、不抛异常即可。

### L2. 超大整数在当前路径下不可达

- Python 3.11+ 的 `json.loads` 在入口就会拒绝超过 4300 位的整数，所以 `_safe_detail` 处理超大 `int` 的路径实际碰不到。
- 当前不成立，可以忽略。

### L3. `%Y/%d/%m` 和紧凑格式 `%Y%d%m` 被判为无歧义

- 现实中极少见，ISO 惯例很强，可以接受。
- 但要写进文档的"已知不判定"清单。

---

## 3. `_swap_day_month` 的具体反例

| 格式 | 当前行为 | 问题 |
|---|---|---|
| `%x` | 返回 None | **漏判**。locale 相关：C locale 下是 `%m/%d/%y`，en_GB 下是 `%d/%m/%y` |
| `%c` | 返回 None | 漏判，原因同上 |
| `%D` / `%F` | 返回 None | 是否被支持取决于 Python 版本（我不确定你的版本是否支持 `%D`）；如果支持，`%D` 等同 `%m/%d/%y`，属于漏判 |
| `%y/%m/%d`，数据 `"01/02/03"` | 首个指令是 `%y`，返回 None | **漏判年/日歧义**。这个值同时满足 d/m/y、m/d/y、y/m/d |
| `%d/%m/%y` | 只换成 `%m/%d/%y` | 漏掉 `%y/%m/%d` 这个解释 |
| `%H:%M %d/%m/%Y`（时间在前） | 正确推导 | 没问题，`%H`/`%M` 不在集合内 |
| `%Y-%M-%d`（用户把 `%m` 误写成分钟 `%M`） | 返回 None | 不是日月问题，但月份被当作分钟解析，应作为"格式不含月份"的 uncertain |
| `%%d/%m` | split 得到 `["%%","d/","%m"]`，没有 `%d`，返回 None | **正确** |
| `%d %b %Y` | 没有 `%m`，返回 None | 正确 |
| `%d/%m/%Y %z` | 推导互换 | 正确 |
| `%-d/%-m/%Y` | 正则不匹配，返回 None | Python strptime 本身不支持 `%-d`，解析会报错，属于 fail-closed，可以接受 |

**另一处材料不足**：互换后的格式怎么用？
- 如果规则是"只要有一行在互换格式下解析失败，就认定原格式无歧义"，那么混合格式列会被误判为无歧义：前 100 行是 dd/mm，后 100 行是 mm/dd，且日都 ≤12。
- 正确判据应该是逐行判断：凡是在两种解释下都能解析、且结果不同的行，都标记为 uncertain，而不是按列整体判断。

**建议的替代实现**（比现在更简单）：
- 取出格式中的 `{%d,%m,%y,%Y}` 指令，枚举它们在位置上的全部排列（排除重复的年指令）；
- 对每一行，统计"能成功解析且结果不同"的排列数，结果大于 1 就是 uncertain；
- 格式中出现任何未知日期指令（`%x %c %D %F` 等），整列 uncertain。

```python
assert date_ambiguity("%x", ["01/02/03"]) == "uncertain"
assert date_ambiguity("%y/%m/%d", ["01/02/03"]) == "uncertain"
assert date_ambiguity("%Y-%m-%d", ["2024-01-02"]) == "unambiguous"
assert date_ambiguity("%d/%m/%Y", ["01/02/2024","25/02/2024"])["uncertain_rows"] == [0]
```

---

## 5. 是否过度收紧

**必要的安全**
- 字面值写入需要审批：没有独立证据的值，本来就不该由零训练模型自主决定。这也直接对应你"遇到问题先问"的要求。
- preview 与审批内容的绑定：这是人机协作成立的前提。
- 日期歧义判定为 uncertain。

**会削弱能力的地方**
- 不是这一轮新加的门，而是没有"证据通道"。
- 现在字面写入只有"人批准"一条路。
- 应当给出第二条路：内核验证的证据可以免除审批。例如：
  - 函数依赖：同一 `zip` 下 `city` 的众数支持度 ≥ k；
  - 宿主提供的参考表；
  - 同一实体的其他行。
- 这样 guarded 模式才不会退化成"只会请求许可的壳"。

**是否已经是壳**
- 材料不足，判断不了。
- 关键数据是：在你的样例数据集上，guarded 模式下有多少比例的 plan 需要审批。
- 如果超过约 50%，就已经接近壳了。这是第 6 节"阈值实验"真正要测的东西，比校准 200/2000 更重要。

---

## 6. 下一道门的排序

1. **宿主侧 CLI 审批（带 `approval_digest`）+ `ask_user` 结构化选项**。纯 Python，不依赖 Node，能直接修掉 B1、M5。没有它，"多级人机协作"这个需求还无从谈起：uncertain 只能停止，没法提问。
2. **Pi 接入，并以工具白名单作为第一个提交**。先写负向测试再接功能：
   - 断言模型可见的工具列表恰好等于 `{inspect, profile, detect, propose_plan, commit_plan, verify, ask_user}`；
   - 断言调用 `bash`、`read`、`write`、`edit` 会返回 unknown tool。
3. **最小 OS 隔离**。Pi 进程用独立 UID 或容器运行，`run_dir`、oracle 对它不可读写，`dq_core` 通过 RPC 提供服务。必须在任何使用 oracle 的评测或真实数据之前完成。排在第 3 而不是第 1，是因为在第 2 步白名单成立的前提下，模型拿不到文件系统；但白名单只是配置，不是边界。
4. **阈值和审批率实验**。没有端到端闭环就测不出有意义的数字，所以放最后。

---

## 7. 文档中应修改的表述

我没有看到文档原文，以下针对你转述中可能出现的说法：

| 可能的表述 | 问题 | 建议改为 |
|---|---|---|
| "preview 校验防止人看到 A、内核提交 B" | 不成立，内容没有哈希校验 | "preview 校验保证 preview 写入完整（防崩溃半写），**不**防篡改；内容绑定见 approval_digest（待实现）" |
| "字面值写入已强制审批" | `map_categories`、`convert_unit`、`standardize_missing` 可以绕过 | "`set_cell`/`fill_constant` 强制审批；其他可写入任意值的算子在 H1 修复前仍可能在阈值内自动执行" |
| "日/月歧义已处理" | `%x/%c/%D` 和 `%y` 的情况属于 fail-open | "仅对首个日期指令为 `%d`/`%m` 且两者都显式出现的格式检

