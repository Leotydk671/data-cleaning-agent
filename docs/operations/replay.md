# 回放操作手册

## 1. 什么时候用

- 想复现某次真实运行的工具轨迹，但不想再调用模型；
- 想检查某个 `proposal_id` 是不是由同一份预览得到的；
- 想在没有 API key 的机器上检查工具链是否一致；
- 想在改代码后确认旧的审计日志仍然能重放出同一个提案。

不要用它做这些事：

- 不要用它替代审批；
- 不要用它证明清洗结果正确；
- 不要用它回放提交后的状态；
- 不要用它读取或推断 oracle。

## 2. 准备

回放需要一个**与记录起点一致的已初始化工作区**。如果 `session.start` 里有 `head`，回放器会检查；旧日志没有 `head`，需要你自己保证。

准备一个干净工作区：

```powershell
.\.conda\python.exe -m dq_core.cli --workspace .tmp\replay\workspace --json init --csv tests\fixtures\dev-smoke.csv
```

如果你要回放一份已经提交过的工作区，先把工作区**复制**一份，再用宿主回滚到记录起点。不要在原工作区上做实验。

## 3. 运行

在 `agent/` 目录：

```powershell
$env:PATH = (Resolve-Path ..\.tools\node).Path + ";" + $env:PATH
npm run replay -- --workspace ..\.tmp\replay\workspace --audit ..\workspace\a2-run-04\.state\agent-cli\run_20261102122441_aa59c054.jsonl --python ..\.conda\python.exe
```

参数：

| 参数 | 必填 | 说明 |
| :--- | :--- | :--- |
| `--workspace <path>` | 是 | 已初始化的 dq 工作区 |
| `--audit <path>` | 是 | CLI 写出的 `.jsonl` 审计日志 |
| `--python <path>` | 否 | dq_core 的 Python；默认 `.conda` 或 `DQ_PYTHON` |
| `--allow-truncated-args` | 否 | 尝试解析被 40k 截断的参数；解析不了仍失败 |
| `--allow-unverified` | 否 | 存在未验证步骤时仍返回 0；默认退出码为 3 |
| `--report <path>` | 否 | 写机器可读的 JSON 报告 |
| `--json` | 否 | stdout 只输出 JSON |

## 4. 输出怎么读

示例（这条旧日志含旧式 `ask_user`，因此有一个未验证步骤）：

```text
replay 完成，但有未验证步骤
审计日志: ...\run_20261102122441_aa59c054.jsonl
工作区: ...\.tmp\replay-a2\a2copy
HEAD: v_d8290c52954938322164ac6e（重放后未改变）
停止: 记录中的 approval.commit（序号 24）；未审批、未提交。
步骤: 5
  5. inspect ok 比较=structuredContent
  6. detect ok 比较=structuredContent
  11. profile ok 比较=structuredContent
  14. ask_user ok 比较=legacy_observation 未验证=legacy_ask_user
     注意: legacy ask_user: used the recorded observation, not a re-execution
  20. propose_plan ok proposal=prop_205d813d3859fba45318740a 比较=preview_hash,impact_common,model_view_stable_fields,proposal_id
未验证步骤: 1
```

关键点：

- `HEAD` 前后一致；
- `停止` 说明为什么没有继续（提交或回滚）；
- `proposal=` 是重放得到的提案 id，应与记录一致；
- `比较=` 列出实际做过的核对项。

如果输出 `replay 完成，但有未验证步骤`，先看每一步的 `未验证=`。旧式 `ask_user` 只能使用记录里的旧观察，因此会标为 `legacy_ask_user`；这不是工具执行失败，但它确实没有重新验证提问链路。同理，2026-11-03 之前允许的 `verify({})` 只走过事件链，内核现在会拒绝空断言，回放器因此不重放它，而是沿用记录并标为 `legacy_empty_verify`。这两种都不是“回放器出错”，而是旧契约留下的缺口。默认退出码是 3；确认接受这个缺口后再加 `--allow-unverified`。

## 5. 常见错误

| 错误码 | 含义 | 处理 |
| :--- | :--- | :--- |
| `replay_workspace_head_mismatch` | 工作区 HEAD 与记录起点不同 | 复制工作区并回滚到记录里的 HEAD |
| `replay_args_truncated` | 参数被 40k 截断 | 默认应失败；确认记录完整后重录，或谨慎使用 `--allow-truncated-args` |
| `replay_args_hash_mismatch` | 参数哈希不一致 | 审计日志被改过，或 `args` 不是原参数 |
| `replay_result_mismatch` | 重放结果与记录不同 | 代码/环境/工作区起点变化；先检查 HEAD 和 Python 环境 |
| `replay_proposal_mismatch` | `proposal_id` 或稳定字段不同 | 预览内容变了；不要用它做审批 |
| `replay_question_unanswered` | 结构化问题没有答案 | 记录不完整；回放不会替你编一个答案 |
| `replay_result_unverifiable` | 结果不可解析且没有结果哈希 | 重新录制，或提供 `tool.result.result_sha256` |
| `replay_error_code_mismatch` | 记录失败与重放失败的错误码不同 | 环境或代码变了；不要因为“都失败了”就放过 |
| `replay_mutated_head` | 回放改变了 HEAD | 这是严重错误；停止并检查是否有代码路径在回放中提交 |

## 6. 与 A2 实验的关系

A2 的三次真实运行会产生三份审计日志。推荐流程：

1. 保留原始工作区和日志，不覆盖；
2. 为每次运行复制一份工作区并回到记录起点；
3. 对每次运行执行回放，记录 `proposal_id` 是否一致、停在第几个提交；
4. 把回放报告和原始运行报告放在一起，不要混成一个分数。

回放成功只说明“工具轨迹可复现”。新日志应带 `session.start.head`、结构化 `question.*`、`approval_view_shown.previewHash` 和失败时的 `error_code`；缺少这些字段时回放会明确标为未验证。清洗质量、证据是否充分、审批是否合理，仍要看原始运行和人工复核。
