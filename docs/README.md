# 数据质量智能体：文档索引

本目录按“问题范畴”组织，不把实验记录和临时笔记堆在工程根目录。

## 先读

- `development/00-project-handbook.md`：**给项目成员、评测人和指导老师的项目总手册**（项目内部文档，公开前需复核）：项目是什么、为什么这样设计、当前做到哪一步、数据组怎么进入。名词有解释，设计有理由和代价，状态分“已实现/未实现/明确不做”。第一次接触本项目先读这一份。
- `concepts/00-start-here.md`：给人话版阅读路径、六个核心概念、现有文档问题和 A–F 的非工程解释。
- `concepts/02-canonical-terms.md`：**命名与直觉相反的术语唯一权威表**；登记真实含义、直觉陷阱、代码位置和显示名，并规定“先改表、再改代码”。
- `architecture/01-basic-architecture.md`：目标架构、组件分工、5 个领域工具 + `ask_user` / 13 算子、自主性档位、审批闭环、数据契约与名词表；顶部有“当前只实现两档、方案 A 待真人审批”的状态说明；档位名见 `concepts/02-canonical-terms.md`。
- `architecture/02-four-decisions-adversarial-review.md`：对四项已拍板决定的对抗分析：失败剧本、早期信号、缓解办法、跨决定矛盾和术语表。由 Opus 起草，Codex 按表格清洗场景整理。
- `architecture/03-must-not-happen.md`：Agent 侧 fail-closed 安全不变量、临时数据视图、Plan v0 最小字段和首个 sprint 验收测试。
- `architecture/04-agent-side-p0-gates.md`：Agent 侧 P0 封口：工具清单、预览后审批、服务端风险与证据、累计影响、内容注入、路径与版本边界。
- `architecture/05-p0-implementation-status.md`：P0 安全内核、Pi 桥与最薄 CLI 的实现对照、Python 268 passed / 1 skipped、Node 89 项测试证据、已封口出口、残余风险和对外表述边界。读实现前先读这一页。
- `architecture/06-node-and-runtime-layout.md`：Node 放项目内/用户级/系统级的差别、npm 缓存重定向、Agent 可见范围、未来桌面端打包影响。
- `architecture/07-repository-and-release-layout.md`：代码仓库/私有数据仓库、`data.lock.json`、四个发布 profile、PyInstaller onedir、CI/PR 拒绝规则。
- `architecture/08-clarification-requests.md`：结构化澄清请求：`[主动澄清]/[阻塞澄清]/[审批]/[确认]` 四类标签、问题字段、保守回退、`why/risk/note`、JSONL 与 `decisions.md`、防滥用规则。
- `architecture/09-replay-and-evidence.md`：最小回放的审计事件、参数哈希、停止点、比较口径，以及审批卡上的证据状态与可配置文案；明确“回放不是评测、不是审批”。
- `architecture/10-semantic-commitments.md`：审批卡上的语义承诺由宿主派生（而不是靠模型自觉），包括承诺的生成规则、显示顺序和锁定测试。
- `architecture/11-operator-contract-v2.md`：算子契约 v2：显式目标集（行选择器 × 列 × 单元格选择器）、8 类变更、`resolved_params`、`fit_scope`、冻结、补丁文件、三层顺序、导出闸门与质量闸门、算子清单（P1/P2/暂缓）。
- `architecture/12-data-team-boundary.md`：与数据组的接口边界：谁产出什么、19 个函数的逐条归属、四个实测硬问题（行标识、噪声不可恢复、聚类真值、`?` 的归属），以及可直接发出的请求文本和措辞红线。
- `architecture/13-plan-and-milestones.md`：P0→P3 的倒排计划、P1a 的 12 条可测验收、陷阱夹具处置表、golden test 的等价定义，以及三周兜底的砍单与结论范围声明。
- `evaluation/01-oracle-isolation.md`：oracle 隔离 S0–S3、当前机器约束、泄漏面清单、与数据组的最小数据契约和拍板事项。
- `evaluation/02-a2-runbook.md`：A2 五次运行手册：固定输入、审批口径、报告字段和边界。
- `evaluation/03-a2-rerun.md`：A2 补跑记录：失败槽位、拼合样本和不能忽略的口径说明。
- `evaluation/04-shadow-runbook.md`：Shadow 行为观察手册：固定大表、预注册审批口径、pilot 止损线、token 记录和结论边界。
- `evaluation/05-shadow-remediation.md`：pilot 01 失败证据、根因、列合同/后置条件/残差审计/引擎回填/声明标注等整改，以及下一轮开跑前必须登记的口径；含 P2 报告口径（`decisions` / active / 非缓存 token 闸）、重试分类（`clean` / `recovered` / `dirty` / `infra_failed`）、529 依赖补丁和 `xteristic/claude-sonnet-5-5` 试跑配置。
- `evaluation/06-course-report-plan.md`：课程项目 M1–M6 实施与最终报告计划；记录各阶段交付、A–D 正式复算（正式 D 采用 d-04）、M6 已确认口径、attempt 1/2 无效后的两处修复，以及 attempt 3 的有效预算截止结果（用户已于 2026-12-15 决定采用为 M6 最终轨迹，不再另开 attempt 4）。
- `evaluation/07-m6-acceptance-runbook.md`：M6 真模型综合验收的已确认预注册与运行手册：固定输入、DeepSeek 模型与授权、15 分钟活跃上限、`review` 审批与三行追问、本地预检、运行止损、attempt 1/2 无效运行与修复记录、attempt 3 有效预算截止实测（3 次提交落地，已采用为 M6 最终预算截止轨迹）。
- `data-contract/01-dataset-bundle.md`：给数据组的最小打包规范：public/private 目录、`_rid`、`_split`、噪声日志、oracle 对齐和打包检查清单。
- `data-contract/data-team-kit/README.md`：可直接交给数据组 Agent 执行的共享仓库手册；附 manifest 模板和独立校验器。
- `operations/cli.md`：Python 管理 CLI 与 Pi 智能体 CLI、审批流程、回滚、事件日志、威胁模型和常见错误。
- `operations/replay.md`：回放的准备、命令、输出和错误码；含 A2 三次运行的建议流程。
- `../agent/protocol/approval-view-v1.md`：审批卡片的 `approval_view` 数据契约、摘要区别、逐步采样口径、状态机与受控 diff 导出。
- `operations/model-config.md`：88API / xteristic 与 Pi 的模型/provider 配置、密钥放在哪里、如何验证配置解析，以及“配置解析、真实调用、方案 A 验收”三者的边界。
- `operations/team-workflow.md`：四人代码协作、branch protection 的大白话、oracle 归属和最小数据交接流程。
- `operations/collaborator-git-guide.md`：给合作者的防误操作手册：日常分支/PR、审阅、禁用命令、冲突处理、数据红线，以及可直接交给 AI 助手的提示词。
- `operations/decisions.md`：**决策台账**。已拍板的决定一句话一条，带日期、生效位置和代价；拍板先入账，再改被引用的文档。`operations/open-decisions.md`：未决的三项（评测与分数可见性、任务定义、`_rid`/`_split`/噪声日志），以及重新评估的触发条件。
- `research/consultation-01-synthesis.md`：外部审阅后的综合判断、必须修改项和待拍板事项。
- `research/consultation-02-claude.md`：对外部模型阅读现有架构稿后的具体挑错记录。
- `concepts/01-glossary-draft.md`：工程与实验名词的完整解释表，关键定义已校正。
- `operations/ask-claude.md`：外部 Claude 咨询工具的用法、输出契约和故障处理。
- `research/consultation-13-next-milestone.md`：Pi 接入前的下一步判断：两轮往返后定为“先做能力探针，再冻结协议”。
- `worklog/2026-11-01.md`：当天完成项、证据和下一步；记录规则见 `worklog/README.md`。
- `../agent/README.md`：Pi/TypeScript 侧的目录约定、不可动摇的约束和当前状态。

## 研究与学习

- `../learning/INDEX.md`：学习库总索引。
- `../learning/domains/agent-action-space/CONTEXT.md`：动作空间、表达力、权限与治理的边界定义。
- `../learning/domains/agent-action-space/synthesis-2026-10-31.md`：两轮检索的综合结论、证据边界与最小实验设计。
- `../learning/domains/agent-action-space/logs/2026-10-31-restricted-action-space.md`：查询记录、保留/排除理由和未核实来源。

> 说明：`learning/` 是本地研究库，当前不进入代码仓库；其中要共享的结论应提炼到 `research/` 后再提交。
- `research/consultation-03-direction.md`：检索方向评审。
- `research/consultation-04-review.md`：证据链红队审阅；结尾被截断，补全见下一份。
- `research/consultation-04b-continuation.md`：治理指标、补搜清单和最终表。
- `research/consultation-05-review.md`：第二轮红队复审；包含被截断的“自由维度”开头，补全见 05b/05c。
- `research/consultation-05b-new-evidence.md`：对 Bash 接口研究与 KaggleBench 的边界判断。
- `research/consultation-05c-final-design.md`：约束分层、最小实验和可写结论。
- `research/consultation-06-start-or-discuss.md`：为什么现在应开始实现，以及开工前必须锁定的四个契约。
- `research/consultation-08-synthesis.md`：Claude 选择的下一步、CLI 验收标准和实现后的边界。
- `research/consultation-09-node-oracle.md`：Claude 对 Node 放置与 oracle 隔离的原始回复；oracle 表格在 S0+ 处被截断。
- `research/consultation-09-synthesis.md`：Node 与 oracle 的综合判断、当前机器约束、数据组需确认的六件事和待拍板事项。
- `research/consultation-10-synthesis.md`：Git 分支为什么不是 oracle 隔离、四 profile 分发、conda 开发环境与 PyInstaller 发布方案的综合判断。
- `research/consultation-11-deployment.md`：Claude 对 Git 分支、自包含交付和仓库边界的审查；A/B 部分在 B5 处被截断。
- `research/consultation-11b-git-followup.md`：补全首次提交、仓库边界、决策表和行动顺序。
- `research/consultation-11-synthesis.md`：本轮部署决策的综合记录：已确认事实、建议、待拍板事项和行动顺序。
- `research/consultation-12-branch-oracle.md`：用大白话解释 branch protection、oracle 仓库归属和本地数据交接边界。

## 目录

| 目录 | 放什么 | 典型问题 |
| :--- | :--- | :--- |
| `development/` | 面向项目内部的项目总览、状态、协作与上手路径 | 这个项目是什么？现在到哪一步？新人怎么进入？ |
| `architecture/` | 系统架构、进程边界、审批与自主性 | 这个系统由哪些部分组成？谁负责什么？ |
| `concepts/` | 术语、Pi、A-lite、Node/Python 分工 | 这个名词是什么意思？为什么需要它？ |
| `data-contract/` | 数据集接口、`_rid` / `_split`、噪声与 oracle | 数据组和智能体侧怎么对接？ |
| `operations/` | CLI、运行、审批、故障排查 | 怎么跑？出问题看哪里？ |
| `evaluation/` | 指标、评测隔离、baseline | 怎么判断清洗有效？ |
| `research/` | 记忆、上下文、后续实验设想 | 以后想加什么？现在为什么不加？ |
| `worklog/` | 按日期记录完成项、证据、失败尝试和下一步 | 上次做到哪了？为什么停在这里？ |

## 写作规则

- 设计稿和已实现内容分开写；未实现的地方明确标“设计稿”。
- “待确认”单独列，不混进结论。
- oracle 内容只出现在评测文档，不进入 agent 可见文档。
- 文档引用代码路径和接口名，不复制大段代码。
- 同一事实只保留一个权威位置，其他地方用链接指向它。
- 新术语或改名先改 `concepts/02-canonical-terms.md`：名字与直觉相反、与外部同名概念不同、或定义更窄的，必须写清“直觉陷阱”和代码位置。
- 正文第一次出现反直觉术语时用“显示名（代码名）”，例如“风险分级档（`guarded`）”；不要只用英文字面词讲行为。
- 反直觉行为必须有锁定测试；没有测试的术语约定视为未生效。
