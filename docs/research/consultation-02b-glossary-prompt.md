# 给项目负责人的名词解释请求

读者是数据挖掘方向的研究者，熟悉机器学习实验，但没有现代 Agent 工程经验。请不要假设他懂 Node.js、进程、协议、版本控制或审批系统。

请用中文解释下面这些词。按五组组织：

1. Agent 与工程结构
2. 通信、进程与安全边界
3. 数据版本与状态
4. 评测与实验设计
5. 审批与自主性

每个词按固定格式写：

- **一句话定义**：不用术语解释术语。
- **在本项目里指什么**：落到具体组件、文件或动作。
- **生活化例子**：一个类比。
- **为什么需要它**：如果没有会发生什么。

不要写代码，不要重复架构全文。总长控制在 3000 字以内。

词表：

harness、agent loop、tool、tool registry、allowlist、tool call、session、context window、TUI、headless、runtime、Node.js、Python 子进程、stdio、stdin/stdout/stderr、JSON envelope、JSONL、trace、transport、沙箱、能力缺失、审批中介、父进程/子进程、超时与取消。

workspace、raw、public、oracle、HEAD、version、snapshot、manifest、hash、atomic rename、optimistic lock、expected_version、proposal、plan、plan_hash、commit、rollback/revert、candidate、publish、run、base_version、lineage。

row id、row_key、split、train/test、duplicate group、data leakage、transductive leakage、held-out、baseline、B0/B1/B2、oracle evaluation、cell-level metric、comparator、repair recall、collateral damage、macro-F1、ARI、置信区间、方差/seed、ablation、confounder、benchmark bundle。

autonomy mode、review、guarded、auto、risk class、evidence、threshold、policy、approval provider、scripted approver、TTY、fail-closed、dry-run、deferred、pending、red line、human-in-the-loop。

最后用 10 个步骤讲一遍“一次 run 从输入到评测到底发生了什么”，每步一句话。再给一段“哪些词懂了就可以回答 A–F，哪些必须等数据组确认”。
