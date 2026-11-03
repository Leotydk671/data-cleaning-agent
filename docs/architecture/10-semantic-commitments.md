# 语义承诺：宿主生成、批准即确认

> 状态：**设计已定，待实现**（2026-11-03）。  
> 代码：`src/dq_core/approval_view.py`、`agent/src/approval-render.ts`、`scripts/a2_report.py`。  
> 触发原因：A2 五轮真机运行中，`email` 大小写在 run-03 / run-05 被静默改变，在 run-01 / run-02 / run-04 没有被改变。

## 0. 一句话结论

对"这一步在语义上断言了什么"，**由宿主从算子参数生成一句确定的话**，放在审批卡片最上方，人输入预览哈希就等于确认它；模型自己写的 `uncertain` 只作为补充说明，不再决定这句话是否出现。

## 1. 名词

- **语义承诺（semantic commitment）**：一次操作隐含的"把两个不同的取值当成同一个"或"按某种解释理解数据"的判断。例如把 `USA` 映射为 `US`，或把 `Alice@Example.COM` 改写成 `alice@example.com`。
- **形状歧义（shape ambiguity）**：改哪些列、删不删行、处理范围多大。它改变计划本身，答错要重做计划。
- **取值歧义（value ambiguity）**：计划形状不变，但要在同一列的多个标准值之间选一个。
- **宿主生成（host-derived）**：文本由 Python 内核根据 `op` 与 `params` 拼出，不经过模型。

## 2. 为什么需要单独一层

现有实现已经有三样东西，但都不足以防止"静默的语义改动"：

| 已有机制 | 它保证什么 | 它遗漏什么 |
| :--- | :--- | :--- |
| `risk` / `flags` | 把高风险变更抬到 R3，强制审批 | 只对"确实合并了值"或"类别映射"触发。run-03/05 的 email casefold 是 R2、`flags=[]` |
| `plan.uncertain` | 模型可以自述假设 | **模型不写，人就看到"无假设"**。是否披露取决于模型 |
| 审批卡片"假设与限制（批准即确认）" | 人批准时能看到已披露的假设 | 同上：列表来源仍是模型 |

结论：缺的不是展示位置，而是**这句话的来源**。来源必须是内核，不能是被审查的一方。

## 3. 规则

对每个步骤，若满足以下任一条件，内核生成一条语义承诺：

- `OPS[op].semantic` 为真（`cast_type`、`standardize_missing`、`parse_datetime`、`map_categories`、`convert_unit`）；
- `op == "normalize_text"` 且 `operations` 含 `casefold`。

`strip` 不生成承诺：它不主张两个不同取值等价。

生成文本使用列名与参数，不使用任何数据集特有的词汇，因此与数据集无关。示例：

- `email：casefold 把大小写不同的取值视为同一个值`
- `country：把 USA、United States 映射为 US；未列出的取值保持不变`
- `order_date：按 %Y-%m-%d 解析日期`
- `amount：转换为 int`

## 4. 人看到什么

审批卡片顶部固定区块，宿主生成的行在前，模型自述的行在后：

```
假设与限制（批准即确认）
- email：casefold 把大小写不同的取值视为同一个值
- country：把 USA、United States 映射为 US；未列出的取值保持不变
- 模型自述：order_date 未转换为日期类型
```

区块紧邻 `批准：输入上面 preview_hash 的前 6 位` 这一行，人在找哈希时必然经过它。输入哈希 = 确认全部条目，不额外增加一次问答。

## 5. 为什么不改成"有假设就先问"

曾考虑：`plan.uncertain` 非空时禁止 `propose_plan`，必须先 `ask_user`。否决理由有两条，都来自实测：

1. **拦错对象**。真正出事的 email 提案是 R2、无 `flags`；按"R3 且 uncertain 非空"拦，会抓住已经会提问的 country 映射，放过 email。
2. **激励反向**。模型只要不写 `uncertain` 就能绕过闸门，而删一句备注比多一轮问答便宜。宿主生成则无法绕过：模型不写，条目照样出现。

保留 `ask_user` 给**形状歧义**（改哪些列、删不删行）。取值歧义走"承诺 + 批准"。

## 6. 还没做（已记录，别丢）

- **`ack N` 确认**：批准前要求输入假设条数，证明人确实看到了有 N 条。当前判断是 CLI 暂不加：哈希每提案不同，人必须读卡片才能找到，再要一次输入是双倍成本。
- **桌面端勾选框**：把每条假设渲染成可勾选条目，人逐条确认后才能点批准。这是 `ack N` 的图形化版本，交互成本更低、保证更强。**已确认要做，等桌面端启动时实现**，接口按 `semantic_commitments: string[]` + `assumptions: string[]` 两组字段预留。
- **承诺的完备性**：内核只能对它认识的算子生成承诺。若某种语义改动能用看起来无害的算子表达（例如 `strip` 顺带合并了值），仍依赖 `text_normalization_merges_values` 这类事后检测兜底。

## 7. 度量

`a2_report.py` 每个提案输出：

- `semantic_commitments`：宿主生成的条数（确定性，应为 0 或正数，不随模型波动）；
- `uncertain_count`：模型自述条数；
- `assumptions_disclosed`：两者之和，即人在卡片上实际看到的条数。

用途：比较"语义承诺数"与"模型自述数"，衡量模型披露假设的意愿；若某轮 `semantic_commitments > 0` 而卡片未展示，即为回归。

## 8. 测试

- 单步 `normalize_text + casefold` → 生成 1 条承诺；
- 单步 `normalize_text + strip` → 0 条；
- `map_categories` 的映射对按参数顺序出现在文本中；
- 承诺数超过上限时 `semantic_commitments_omitted` 计数正确；
- 模型 `uncertain` 为空但存在 semantic 步骤时，卡片仍有内容（本设计的核心断言）。