# 请对“受限动作空间与自由问题”的证据链做红队审阅

你是严格的研究方法审稿人。请直接指出我们证据链中的过度解释、遗漏和混淆变量。不要为了支持我们的方案而找理由；也不要凭记忆补论文、年份或数字。若你认为某个结论证据不足，明确说“不足”。

## 我们的系统

- 零训练表格数据质量 Agent，基于开源 harness（Pi）+ 短命 Python 内核。
- 模型可见 7 个高层工具：inspect、profile、detect、propose_plan、commit_plan、verify、revert；另有宿主 `ask_user`，共 8 个。
- 写入只能通过 13 个固定算子：cast_type、standardize_missing、normalize_text、map_categories、convert_unit、parse_datetime、handle_outliers、drop_duplicates、drop_rows、drop_column、fill_constant、set_cell、add_flag。
- 所有写入先形成 plan；按 review / guarded / auto 三档自主性决定审批；提交后生成不可变版本，支持 diff、dry-run、verify、revert；publish 永远由人执行。
- 目标是与具体数据集和文件格式无关；分类/聚类是可选下游任务，不是必须。

负责人担心：固定算子可能压制模型本可使用的更强方法，模型只能勉强用不合适的算子表达，反而更容易改错；完全放开代码又会损害安全、可复现和审计。

## 已核对的一手来源与我们的理解

1. **CodeAct（arXiv 2402.01030, ICML 2024）**：预定义 JSON/文本动作受 constrained action space 与 restricted flexibility 限制；统一为可执行 Python 代码动作，17 个 LLM、API-Bank + 新 benchmark，成功率最高高约 20%。我们认为它支持“动作表达力影响能力”，但任务环境不是有写入风险的数据清洗。
2. **SWE-agent（arXiv 2405.15793, NeurIPS 2024）**：agent-computer interface（ACI）设计显著影响行为与表现；SWE-bench pass@1 12.5%，HumanEvalFix 87.7%。我们认为它支持“接口粒度本身是实验变量”，但不是清洗证据。
3. **CleanAgent（arXiv 2403.08291；VLDB 2025 workshop PDF）**：Dataprep.Clean 的声明式、按列类型统一的 API，让 LLM 只生成简短调用；在 Flights 日期标准化上 cell-level matching 42.5%，GPT-4o 直接生成 22.0%，Cocoon 21.5%。我们认为它说明“领域化约束可以提升能力”，但只测了日期标准化、单一数据集、真值由 GPT-4o 生成。
4. **AutoDCWorkflow（arXiv 2412.06724；EMNLP 2025 Findings）**：用 6 个 OpenRefine 操作（upper、trim、numeric、date、mass_edit、regexr_transform）让 LLM 生成清洗 workflow；作者列出错误传播、单列修复、高噪声、采样偏差等限制。我们认为它支持“少量算子 + 参数/组合仍可覆盖不少任务”，但没有与开放代码做同条件对照。
5. **Text-to-Pipeline / PARROT（arXiv 2505.15874）**：约 18,000 条任务、16 个核心 DP 算子；最强 Pipeline-Agent 76.17%，失败集中在多步组合和语义参数 grounding。我们认为它说明固定算子管线可行但远未解决，也没有与代码动作对照。
6. **Waddle（Li & Döhmen, DEEM 2024）**：LLM 代码生成在数据变换上最高提升 37.2 F1，但在实体匹配、错误检测、语义插补上普遍低于逐行 LLM 方法；作者提出 task router + data router + 代码/逐行/人工混合。我们认为这是“开放代码不是普遍更强”的直接反证。
7. **From Abstraction to Action（arXiv 2610.28311, 2026-10）**：人类 curated DSL + 代码生成比直接推理最高提升 10 个绝对 F1，收益集中在高抽象层级；模型自己诱导的 DSL 只恢复部分收益且跨运行不稳定。我们认为它支持“领域 DSL 有价值，但让模型自造 DSL 不可靠”。
8. **MCP-GRANITE（arXiv 2609.24161, 2026-09）**：把工具接口粒度作为受控变量，81 个多步场景、4 个粒度、9 个本地模型；4 工具接口比细粒度原语任务完成率高 16.4%，比单一大工具高 33.6%，参数准确率接近翻倍。我们认为它支持“工具粒度有最优点”，但场景是 edge/IoT，不是数据清洗。
9. **BiasBusters（arXiv 2510.00307, ICLR 2026）**：功能等价 API 之间存在系统性选择偏差；七个模型要么固定偏爱某提供者，要么偏爱上下文中更早出现的工具。我们认为它说明“工具命名、顺序、描述”本身会改变选择，必须在实验里控制。
10. **ToolRet（ACL 2025 Findings）**：43k 工具、7.6k 检索任务；IR 模型在工具检索上表现差，检索质量下降会降低下游 pass rate。我们认为它支持“工具太多会引入检索瓶颈”，但我们的 8 工具场景不直接适用。
11. **GoEX（arXiv 2404.06921）**：主张 post-facto validation、undo、damage confinement，让人看结果而非事前逐动作审批。我们认为它支持“安全不必只靠动作白名单”，但这是系统愿景/运行时设计，不是对照实验。
12. **CaMeL（arXiv 2503.18813）**：分离可信控制流与不可信数据，用 capability 在工具调用时执行安全策略；AgentDojo 上 77% 任务有可证明安全（无防御 84%）。我们认为它支持“计划/执行分离 + 能力约束”，但针对 prompt injection，不是数据质量。
13. **Levels of Autonomy（arXiv 2506.12469）**：把自主性当作独立设计决策，按用户角色分五级。**Autonomy and Agency（arXiv 2605.12105）** 进一步把 agency（能做什么）和 autonomy（多大程度自主）分成两维，提出 checkpoints、escalation、tool provisioning、tool fencing、write staging 等战术。我们认为这支持“动作空间与治理强度必须分开设计/测量”。
14. **Comparing Human Oversight Strategies for Computer-Use Agents（arXiv 2604.04918）**：48 人、192 次实时网页会话；前置计划审批会限制未列出的动作，但会抑制运行时的审查；控制权返回过早/过晚都会造成时序错配。我们认为这对 review 模式是直接警告：计划级审批不等于运行时安全。
15. **AGENTIF（arXiv 2505.16944）**：真实 agent 指令平均 11.9 个约束；模型对复杂约束和工具规格遵循很差，工具约束是最弱类别之一。我们认为这说明“把规则写进系统提示”不能替代结构化约束。
16. **LATM（ICLR 2024）、CRAFT（ICLR 2024）、ToolMaker（ACL 2025）、Tool-Making in Low-Latency Systems（EMNLP 2026 Industry）**：模型可生成/抽象/复用工具；生产系统用“预编译工具 + 必要时回退代码”降低延迟和方差。我们认为这支持“固定工具与代码逃生口可以组合”，但这些工作的任务与治理条件不同。
17. **Wrangler（CHI 2011）、Potter's Wheel（VLDB 2001）、FlashFill（POPL 2011）**：经典数据清洗/表格变换系统使用声明式变换语言、预览、撤销、示例合成；Wrangler 明确报告可减少规格时间并促进可审计变换。我们认为这说明“受限 DSL + 预览 + 撤销”不是新发明，但它们是人工交互系统，不是 LLM agent。

## 请回答

1. 上面 17 条中，哪些“我们认为”是过度解释？逐条指出应该降级成什么说法。
2. 我们是否遗漏了关键文献簇？特别是：动作表达力/自由度的可操作度量、受约束生成（constrained decoding / grammar-constrained tool calls）、工具规格遵循、审批时序、自动化偏差、数据清洗中 fixed operator vs code 的直接对照。只给真实存在的方向或你高度确信的候选，并标注“需核”。
3. 对“固定 13 算子 + 7 工具会不会压制模型能力”这个问题，基于现有证据，最诚实的回答是什么？请区分：表达力上界、模型选择/组合能力、治理成本、评测效度。
4. 如果要在不破坏治理的前提下给模型更多自由，你认为最合理的设计排序是什么：更丰富的领域 DSL、受控代码逃生口、模型自造工具、还是别的？为什么？请给出最小可行版本，不要一上来做最大工程。
5. 我们的两轴析因实验（动作空间 A1 固定算子 / A2 丰富 DSL / A3 受控 pandas / A4 固定 + 代码逃生口；治理 G0 最小 / G1 完整）有什么混淆变量？应该怎样改，才能把“能力”与“治理”分开？
6. 给出 3–5 个最值得补搜的具体查询或论文线索，按价值排序。不要泛泛说“搜 LLM agents”。

回答用中文，尽量具体。最后给一张“结论—证据强度—是否可写进论文”的表。
