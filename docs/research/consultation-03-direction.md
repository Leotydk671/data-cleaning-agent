# 检索方向评审：受限动作空间与 Agent 能力

**总体判断**：负责人的担忧成立，但"限制模型能力"这个说法混在一起了，没法直接检索或做实验。至少有三条正交的设计轴，需要拆开：

1. **动作表达力**：算子能不能表示正确的修复。
2. **决策质量**：模型能不能选对、组合对算子。
3. **治理强度**：审批、版本化、回滚的强弱。

下文所有论文和系统名称均标为**待核**，凭记忆给出，标题、年份、结论都需要回一手来源确认。

---

## 1. 问题定义纠正

### 1.1 研究问题（7 个）

| # | 研究问题 | 对应现象 | 关键区分 |
|---|---|---|---|
| RQ1 表达力覆盖 | 对给定错误分布，13 个算子（含组合）能表达的"正确修复"占多大比例？ | 表达力不足 | 与模型无关。可以用 oracle 或人类专家离线测出上界 |
| RQ2 算子误用 / 近似表达 | 正确修复不可表达时，模型会拒绝、ask_user，还是用"最接近"的算子勉强凑？ | "勉强表达导致改错" | 这才是负责人担心的核心机制。它与 RQ1 相关，但属于行为问题 |
| RQ3 工具选择偏差 | 修复可表达时，模型是否系统性偏好某些算子（位置、命名、描述长度、粒度）？ | 工具选择偏差 | 必须在"可表达"子集上测，否则会和 RQ1 混淆 |
| RQ4 计划正确性 | 多步计划的顺序、依赖、作用范围（行/列谓词）是否正确？ | 计划错误 | 单步选对了，组合仍可能错，例如先去重后标准化与反过来结果不同 |
| RQ5 验证充分性 | verify 能捕获多少错误修改？误报率多少？是否只检查约束、不检查语义？ | 验证不足 | 这是安全网，不是能力。验证弱会放大其他问题，但它本身是独立变量 |
| RQ6 自主性与审批成本 | 风险分级、审批粒度、ask_user 时机如何影响最终质量、人工负担和过度依赖？ | 审批/自主性约束 | 与动作空间正交：固定算子也可以全自动，开放代码也可以逐步审批 |
| RQ7 评测口径效度 | 任务分数是否掩盖了附带损害、过度修正和不可复现？ | 评测口径限制 | 方法论问题，决定其他 RQ 能否被正确回答 |

另外两个可选问题：

- **RQ8 抽象粒度**：高层领域工具与低层原语，哪个更好？这是 ACI 设计问题。
- **RQ9 数据集无关性**：结论能否跨 schema、领域、错误类型迁移。

### 1.2 哪些是同一问题，哪些必须分开

- **RQ1 与 RQ2 是同一因果链的两端**：表达力缺口是原因，近似误用是后果。实验上必须分开测。RQ1 用离线 oracle 测，RQ2 观察模型行为。
- **RQ2 与 RQ3 在日志里看起来一样**，都表现为"选了错的算子"，但成因相反。不先做可表达性标注，就无法区分。这是最容易犯的混淆。
- **RQ3 与 RQ4 需要分开**：单步工具选择基准不能回答组合规划问题。
- **RQ5、RQ6 与动作空间必须分开**：它们属于治理轴。如果"开放代码"条件同时去掉审批和验证，测到的是两个变量的混合效应。
- **RQ7 是元问题**，需要先于其他问题定下来。

---

## 2. 检索词矩阵

### A. LLM agent / tool use

| 查询短语 | 想找的证据 |
|---|---|
| `"agent-computer interface" design action space LLM` | 接口和动作空间设计是否显著影响 agent 表现（SWE-agent 一类） |
| `tool selection bias LLM agents` / `tool preference unreliable LLM` | 工具描述、顺序、命名对选择的系统性偏差 |
| `number of tools degrades tool selection` / `tool retrieval large toolset` | 工具数量增加时的选择退化，用来论证"不能简单多加工具" |
| `tool granularity abstraction level LLM agent` | 高层宏工具与低层原语的取舍 |
| `function calling vs code actions comparison` | JSON/函数调用与代码动作的直接对照 |
| `constrained action space LLM agent performance` | 受限动作空间的利弊实证 |
| `tool documentation affects tool use LLM` | 工具描述质量对误用的影响，用来分离 RQ3 |

### B. Program synthesis / code-as-action

| 查询短语 | 想找的证据 |
|---|---|
| `executable code actions LLM agents` | 代码动作与固定格式动作的对比（CodeAct 一类） |
| `LLM tool making` / `tool creation LLM` | 模型自造工具的可行性（LATM、CREATOR、CRAFT 一类） |
| `library learning abstraction induction LLM` | 从使用轨迹中归纳新算子（DreamCoder、LILO、Stitch、TroVE 一类） |
| `DSL design expressiveness program synthesis bias` | DSL 的表达力与搜索效率权衡，即"归纳偏置"文献 |
| `domain-specific language vs general-purpose code LLM generation` | LLM 生成 DSL 与通用代码的准确率对比 |
| `programming by example data transformation` | 字符串和表格变换合成（FlashFill、PROSE 一类） |
| `grammar-constrained decoding DSL LLM` | 约束解码保证 DSL 合法性 |

### C. Data cleaning / data preparation

| 查询短语 | 想找的证据 |
|---|---|
| `LLM data cleaning agent tabular` | 现有 LLM 清洗 agent 的动作空间设计（CleanAgent、AutoDCWorkflow 一类） |
| `foundation models data wrangling` | LLM 做实体匹配、错误检测、补全的基线（"Can Foundation Models Wrangle Your Data?"） |
| `data transformation language operators wrangling` | 清洗算子代数的完备性先例（Potter's Wheel、Wrangler） |
| `error detection repair benchmark tabular` | 带 ground truth 的数据集和注错工具（Raha/Baran、HoloClean、REIN、BART） |
| `data cleaning impact on downstream ML` | 清洗对下游分类的影响（CleanML 一类），对应可选的分类/聚类任务 |
| `LLM data preparation pipeline synthesis` | 自动合成准备流水线（Auto-Pipeline、Auto-Transform 一类） |
| `data science agent benchmark pandas` | 代码型数据 agent 的基准（DS-1000、DA-Code、DSBench、InfiAgent-DABench 一类） |
| `over-cleaning collateral damage data repair` | 附带损害和过度修正的度量 |

### D. Human-in-the-loop / autonomy

| 查询短语 | 想找的证据 |
|---|---|
| `levels of automation human interaction` | 经典自动化等级框架（Parasuraman、Sheridan & Wickens） |
| `levels of autonomy AI agents` | 近期 LLM agent 自主性分级框架 |
| `mixed-initiative interfaces` | 何时由系统主动、何时询问（Horvitz） |
| `human approval LLM agent actions oversight` | 审批粒度与效果的实证 |
| `overreliance AI explanations` / `automation bias approval` | 审批者"橡皮图章"化的风险，说明审批不等于安全 |
| `when should LLM agents ask for clarification` | ask_user 的时机与校准 |
| `interactive data cleaning user effort` | 交互式清洗中人工负担的度量 |

### E. Reproducibility / safety

| 查询短语 | 想找的证据 |
|---|---|
| `LLM agent undo reversible actions` / `post-facto validation` | 回滚和损害限制设计（GoEX 一类） |
| `plan then execute separation prompt injection` | 计划与执行分离的安全论证（CaMeL、dual LLM pattern 一类） |
| `LLM agent safety benchmark tool use risky actions` | 风险动作评测（ToolEmu、R-Judge、Agent-SafetyBench 一类） |
| `sandboxed code execution LLM agent security` | 受控代码执行的威胁模型 |
| `data versioning provenance lineage` | 不可变版本和溯源的工程先例（DVC、lakeFS、Delta time travel） |
| `reproducibility LLM agent nondeterminism` | 重复运行的一致性 |
| `capability-based security LLM tools` | 以权限而非工具数量来约束 |

---

## 3. 可能的已有工作簇与关键概念（全部待核）

**簇 1：固定工具与开放代码**
- 候选：CodeAct（代码动作优于 JSON 动作的论证，待核）、SWE-agent 的 ACI 概念（待核）、OpenHands（待核）、LATM / CREATOR / CRAFT / TroVE（工具自造与归纳，待核）。
- 关键概念：action space expressiveness、tool making、skill library。
- 注意：CodeAct 类结论多来自只读或可逆的任务环境，不能直接迁移到"写数据"场景。

**簇 2：action space、affordance 与 tool bias**
- 候选：Toolformer、Gorilla、ToolLLM/ToolBench、API-Bank、τ-bench（待核）；近期关于工具选择偏差和大工具集检索的论文（待核，具体标题需检索）。
- 关键概念：affordance、tool retrieval、positional bias。

**簇 3：LLM 数据清洗与准备**
- 经典系统：HoloClean、Raha/Baran、BClean（待核）；Potter's Wheel、Wrangler/Trifacta、OpenRefine、FlashFill/PROSE（待核）。
- LLM 时代：Narayan 等人的 wrangling 工作、Table-GPT、Jellyfish、CleanAgent、AutoDCWorkflow、Auto-Pipeline（待核）。
- 关键概念：transformation language、error taxonomy、repair precision/recall。
- **最重要的先例方向**：Wrangler 一类工作已经讨论过"有限变换语言 + 预览 + 建议"的交互范式，和你们的设计高度同构。

**簇 4：可验证执行、计划-执行分离、回滚**
- 候选：GoEX（undo 与 damage confinement，待核）、CaMeL（待核）、ReWOO / LLMCompiler（计划与执行解耦，偏效率，待核）；数据库事务与版本化系统。
- 关键概念：reversibility、blast radius、dry-run、provenance。

**簇 5：人机协作与自主性等级**
- 候选：Parasuraman et al. 自动化等级、Horvitz 混合主动、Amershi et al. Human-AI 交互指南、Lee & See 自动化信任（待核）；近期 LLM agent 自主性分级论文（待核）。
- 关键概念：automation bias、appropriate reliance、approval fatigue。

**簇 6：如何测量表达力和自由度**
- 文献较少，这是潜在的贡献点。
- 可借鉴的概念：程序合成中 DSL 的 coverage 与 search space size；oracle expressibility（专家能否用该算子集表达 ground-truth 修复）；escape-hatch rate（模型请求越界能力的频率）。

---

## 4. 实验框架

### 4.1 核心设计：两轴析因，不要单轴消融

| | 治理 G1：完整（plan→dry-run→diff→分级审批→commit→verify→revert） | 治理 G0：最小（直接执行，仅记录） |
|---|---|---|
| **A1 固定 13 算子** | 你们的当前设计 | 只看表达力 |
| **A2 丰富 DSL**（谓词、条件、正则、查找表映射、可组合表达式） | | |
| **A3 受控代码**（沙箱 pandas，产物仍需编译为 diff） | 关键对照 | 典型"放开"基线 |
| **A4 混合**（固定算子 + 代码 escape hatch，生成的代码作为新算子进入审批） | 候选最佳方案 | |

- 比较**能力**：固定 G1，只变 A 轴。
- 比较**治理开销**：固定 A 轴，只变 G 轴。
- **关键工程要求**：A3 的代码输出必须落成同样的 cell-level diff 和不可变版本。这样审计面相同，比较才公平。

### 4.2 必须控制的因素

- 同一模型、温度、随机种子数，跑多次重复。
- 相同的观察工具（inspect/profile/detect）和相同的上下文预算、轮数上限、token 预算。
- 工具描述总长度和风格统一，避免描述质量本身造成差异（对应 RQ3）。
- 审批方使用**模拟审批者**：规则型或 oracle，并单独设一个"橡皮图章"审批者条件。真人只在小规模子研究中使用。
- 相同的 verify 实现。或者把 verify 强度作为第三个独立变量。

### 4.3 数据设计

- **注错数据**：用 BART、REIN 一类工具（待核）注入已知错误，按错误类型分层。
- 每个错误类型预先标注三个层级的**可表达性**：A1 可表达、仅 A2 可表达、仅代码可表达。这是区分 RQ1、RQ2、RQ3 的前提。
- **真实脏数据**：常用清洗基准如 Hospital、Flights、Beers、Rayyan（待核其可用性与标注质量）。
- **分布外 schema**：用来检验"数据集无关"的说法。

### 4.4 指标（不只看任务分数）

| 类别 | 指标 |
|---|---|
| 修复质量 | cell-level repair precision / recall / F1，按错误类型和可表达层级分别报告 |
| 附带损害 | 对正确单元格的误修改数、误删行/列数（必须单列） |
| 表达力行为 | 不可表达错误上的拒绝率、ask_user 率、"近似误用"率（用错算子造成的错误修改） |
| 选择偏差 | 可表达错误上的算子混淆矩阵 |
| 计划 | 计划合法率、顺序依赖错误、作用域（谓词）错误率 |
| 验证 | verify 的捕获率和误报率（对照 ground truth） |
| 治理成本 | 审批次数、diff 规模、模拟审批时长、回滚次数 |
| 可复现 | 重复运行的产物一致性（diff 的 Jaccard）、版本可重放率 |
| 安全（单独报告） | 越权写入、破坏性操作、沙箱违规 |
| 下游 | 可选的分类/聚类指标，作为次要结果 |

### 4.5 避免把能力与安全混在一起

1. 安全指标单独报告，**不合成单一分数**，可以画成能力-安全帕累托图。
2. A3 不能"默认更危险"。用同等治理包装后再比较，危险性应该来自可测的违规，而不是假设。
3. 区分**事前约束**（算子白名单）与**事后约束**（verify + revert）带来的安全收益。后者可能以更低的表达力代价获得类似的安全性，这正是值得检验的假设。

---

## 5. 研究空白与风险

### 5.1 可能只是工程直觉、缺少文献支持的说法

- "固定算子更安全"：安全可能主要来自 diff + 版本 + revert，而不是算子白名单。需要用 G 轴实验验证。
- "固定算子更可复现"：确定性主要取决于执行层。沙箱代码加固定种子，同样可以确定。
- "13 个算子足够覆盖常见问题"：需要用 RQ1 的 oracle 覆盖率实测。
- "高层工具降低模型负担"：ACI 类文献支持接口设计重要，但不保证"越高层越好"。

### 5.2 可能已被解决或已有强先例

- 清洗算子代数和"受限变换语言 + 预览"的交互范式（Potter's Wheel、Wrangler 一线，待核）。
- 字符串和格式变换的示例编程（FlashFill/PROSE 一线，待核）。
- 代码动作在通用 agent 任务上优于 JSON 动作（CodeAct 一线，待核）。不要把这个结论当作自己的发现，要做的是检验它在"写数据 + 治理"条件下是否还成立。
- 数据版本化和溯源的工程问题本身已经成熟。

### 5.3 容易沦为工程报告的方向

- 只比较"13 个算子"和"20 个算子"的任务分数，没有可表达性标注和误用分析。
- 只报告整体 F1，不按错误类型和可表达层级拆分。
- 只在一两个数据集上跑，就声称"与数据集无关"。

### 5.4 较有价值的空白（待检索确认）

- 带治理的写操作场景下的**表达力-安全帕累托前沿**。
- "近似误用"作为一种独立失败模式的度量。
- 受治理的工具自造：代码生成的新算子进入同样的审批和验证流程（A4）。
- 表达力 / 自由度的可操作度量。

---

## 6. 第一轮检索优先级

### 第一批：快速判断有没有先例，约 1 天

1. `LLM data cleaning agent` + `CleanAgent` / `AutoDCWorkflow`（待核）：看是否已有"固定算子 + LLM"清洗 agent，以及它们是否讨论过表达力。
2. `executable code actions LLM agents`（CodeAct）与 `agent-computer interface`（SWE-agent）：确定代码动作与接口设计的主要证据。
3. `LLM agent undo post-facto validation`（GoEX）与 `plan execute separation prompt injection`（CaMeL）：确定回滚和计划分离的先例。
4. `Wrangler transformation language` / `Potter's Wheel`：确定清洗算子完备性的经典依据。

### 第二批：补齐机制证据

5. 工具选择偏差、大工具集退化。
6. 工具自造与库学习（LATM、CRAFT、TroVE、LILO）。
7. 数据清洗基准与注错工具（REIN、BART、Raha/Baran 数据集）。

### 第三批：治理与评测

8. 自动化等级、混合主动、automation bias。
9. Agent 安全基准与可复现性。

**判断规则**：如果第一批检索中发现已有工作在写数据场景下做过"固定算子 vs 代码 + 相同治理"的对照，研究就转向 A4（受治理的工具自造）或表达力度量；如果没有发现，两轴析因本身就是一个干净的贡献。

---

## 检索路线表

| 顺序 | 查询 | 目标 | 判断用途 |
|---|---|---|---|
| 1 | `LLM data cleaning agent tabular` | 同类系统 | 是否已有直接先例 |
| 2 | `executable code actions LLM agents` | 代码 vs 固定动作 | 能力轴的基线结论 |
| 3 | `agent-computer interface action space` | 接口设计 | 粒度与抽象层级 |
| 4 | `LLM agent undo reversible post-facto validation` | 回滚 / 损害限制 | 治理轴先例 |
| 5 | `plan then execute separation LLM security` | 计划-执行分离 | 安全论证来源 |
| 6 | `data transformation language wrangling operators` | 算子完备性 | 表达力的经典依据 |
| 7 | `tool selection bias` / `large toolset degradation` | 选择偏差 | 分离 RQ3 |
| 8 | `LLM tool making library learning` | 工具自造 | A4 条件依据 |
| 9 | `error detection repair benchmark error generator` | 评测数据 | 实验可行性 |
| 10 | `levels of automation` / `automation bias approval` | 自主性 / 审批 | RQ6 理论框架 |
