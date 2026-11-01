# Claude 架构审阅稿 01

你是一名资深审稿人，同时熟悉数据挖掘、LLM Agent 系统工程和生产级软件架构。请严格挑错，不要客套，不要复述我的设计。

## 背景

这是四人课程实验，分两条线：

- 数据组负责数据准备、清洗底稿、问题清单、噪声注入和行映射；他们预先知道问题点。
- 我负责 Agent 侧。目标是做一个“零训练”的数据质量 Agent：不训练模型，基于开源 Agent harness，面向表格数据完成质量诊断、清洗方案生成、执行、验证和导出。
- 实验要求：必须尽量与具体数据集无关，最好与数据格式无关；既能自主端到端工作，也能与用户配合完成；需要多级自主性，控制 Agent 向用户索取许可的强度。
- 第一阶段只做 CLI，但设计要给未来桌面端留接口。

## 当前方案：Pi + A-lite

**Pi**

- 开源 TypeScript/Node Agent harness。
- 负责 agent loop、会话、TUI、工具注册、事件和取消。
- 安全边界采用“能力缺失”：Pi 自带的 bash/read/write/edit/grep/find/ls 等通用工具一律不注册，不能只靠 hook 拦截。
- 只注册 7 个领域工具：inspect、profile、detect、propose_plan、commit_plan、verify、revert。
- host 侧另有 ask_user，只用于澄清，不承担审批。

**A-lite**

- 每次模型工具调用启动一个短命 Python 子进程。
- 磁盘是唯一事实源；不维护跨调用的 Python 内存会话。
- Python 从 stdin 接收 JSON，stdout 返回单个 JSON envelope，stderr 返回 JSONL 进度。
- 使用 expected_version 乐观锁、文件锁、临时文件加原子 rename。
- Python 侧 dq_core 是纯 Python 库，不依赖 Pi、不调用 LLM、不联网、不读 oracle。模块包括 ingest/profile/detect/plan/policy/ops/store/verify/model_ready/publish。
- TypeScript 负责 Pi 宿主、工具桥、审批、事件、未来桌面端；Python 负责数据处理、算子、版本、验证和评测。跨语言契约以 Pydantic 为源头，构建期生成 TypeBox。

**入口**

- dq chat：Python CLI 拉起 Node/Pi TUI。
- dq run：Python CLI 拉起 Node dq-host，面向自动化。
- 未来桌面端通过 stdio JSONL 对接 dq-host；当前不实现。

## 自主性与审批

- review：propose_plan 后、commit_plan 前审整个提案；审批绑定 plan_hash + expected_version；同一提案内不逐算子审批；新提案或新版本必须重审。
- guarded：默认。R0-R2 自动；R3 超阈值或证据模糊时询问；R4-R5 必须询问。
- auto：不向用户问许可；证据充分且硬约束满足时可提交 R0-R5，否则停止并报告；永不自动 publish。
- dry-run 与三档正交，写入 runs/<id>/dryrun/，不推进 HEAD。
- publish 是唯一正式授权点，只能人工执行 dq publish，不是模型工具。
- 当前基础版不打算实现 dq approve / dq resume；无 TTY 时 fail-closed，写 pending，返回 APPROVAL_UNAVAILABLE 或 REVIEW_REQUIRED。

## 数据契约

- public/：带噪输入，Agent 可见。
- oracle/：干净底稿、问题清单、行映射，仅独立 eval 可读。
- ingest 分配稳定 _rid，并在同一张规范 Parquet 表中写固定 _split: train/test；示例 8:2，规则待数据组确认。
- cleaned 只修事实性质量问题，保留 _split。
- model_ready 只在 train 上 fit 插补/编码/缩放，再 transform test；输出 train.parquet、test.parquet、pipeline.json。
- _split 是元数据，不是特征。
- 统计型算子必须 split-aware，例如 handle_outliers 的分位数只能在 train 上 fit；cleaned 阶段如需统计量，必须按 split 分开算或推迟到 model_ready，禁止全表算阈值。
- drop_rows/drop_duplicates 不能使用测试集标签或测试集统计量。
- 一次 run 一个任务：classification、clustering 或 none。task=none 合法，只产出 cleaned.parquet、报告和 manifest，不生成 train/test/pipeline。

## 算子

cast_type、standardize_missing、normalize_text、map_categories、convert_unit、parse_datetime、handle_outliers、drop_duplicates、drop_rows、drop_column、fill_constant、set_cell、add_flag。

## 评测设想

- Agent 不能看 oracle。
- 独立 eval 可以看 oracle，衡量清洗后的模型效果、质量问题检出率、算子级准确率、报告质量和行为指标。
- 分类与聚类都可以作为任务，但都不是必须执行的任务；任务选择本身可能成为实验变量。

## 请回答

1. 这个架构最可能致命的三个问题是什么？请按“会导致实验做不出来”到“只是不优雅”排序。
2. 逐项评价这些决策，给出保留、修改或删除的明确建议：短命 Python 子进程；磁盘唯一事实源；三个自主性档位；review 在 propose_plan 后确认；auto 可提交 R4/R5 但永不 publish；基础版不做 approve/resume。
3. 在 Agent 看不到 oracle 的前提下，怎样设计公平且可复现的清洗质量评测？请给出最小指标集和至少一个 baseline，说明如何避免测试集泄漏和“按 oracle 调参”。
4. 请给出一份最小、无歧义的数据交接契约，覆盖 public/oracle、_rid、_split、噪声清单、注入行/重复行映射、任务定义。哪些字段应由数据组分配，哪些应由 ingest 分配？
5. 分类、聚类、task=none 三种任务下，各最可能出现哪两类失败？哪些失败会污染实验结论？
6. 基础版本最应该砍掉什么、最应该补上什么？请区分“实验必需”和“工程加分”。
7. 给出按风险排序的四个实现步骤，每步都要有可验证的退出条件。
8. 还有哪些我没有意识到的混淆变量或评审风险？尤其是“数据集无关”“格式无关”“多级自主性”这三个主张是否成立，需要什么证据。

回答请用中文，结构清晰，尽量具体；不要写空泛的原则。
