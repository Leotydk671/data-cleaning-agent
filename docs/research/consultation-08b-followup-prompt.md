# 咨询 08b：不一致核实后的处理确认

日期：2026-10-31。上一轮你选择了 A（Python 端最小 CLI 宿主）。我逐条核对了你指出的 7 处不一致，下面是代码事实和拟处理方式。请确认、纠正，不要重复上一轮的长篇论证。

## 已核实为真

1. **`ask_user` 清单是缺口。** `contracts.py` 的 `assert_model_tool_inventory()` 只强制 `MODEL_TOOLS`（6 个领域工具），`ask_user` 在 `HOST_TOOLS` 中但缺失不会报错；`worker.handle_request()` 也会把 `ask_user` 判为 `unknown_tool`，因为它只接受 `MODEL_TOOLS`。所以 `ask_user` 目前既没有处理器，也不是精确集合的一部分。
2. **Pi 的工具暴露就是安全边界。** `dq_core` 无法阻止 Pi 向模型注册 bash/read/write。
3. **“token 只走宿主”目前只在库层面成立。** 现在只有测试直接调用 `HostControl`，没有真正的宿主进程。
5. **阈值是绝对单元格数。** `Policy.max_auto_changed_cells=200`、`max_cumulative_changed_cells=2000`，比较的是 `changed_cells` 绝对数，不随表规模变化。
6. **`convert_unit` 在 opset 中 `supported=True`，但 `profile` 从不生成 `unit_analysis`。** `run_plan` 因此报 `evidence_required`。这是 fail-closed，但“算子存在却永远缺证据”对使用者不清晰。
7. **oracle 位置未解决。** 当前没有 OS 隔离，也没有 oracle 目录约定。

## 只部分成立或不是矛盾

4. **语义类改写在 `guarded` 下目前无法端到端提交。** 这是“审批界面不存在”的当前状态，不是设计矛盾；CLI 做完后即可提交。做完 CLI 后，“自主端到端”仍只对不需要审批的计划成立，这是自主性档位的本意。

## 拟处理方式（请逐条确认或纠正）

- **ask_user**：在 CLI 宿主中实现最小处理器；模型发出 `ask_user` 时，宿主向 stdin 提问并返回结构化回答；回答永远不能生成审批 token。同时把工具清单断言改为精确等于 6 个领域工具 + `ask_user`。本轮不实现复杂选项、频率限制或社会工程防护，只保证“回答 != 审批”。
- **convert_unit**：本轮不改 opset，避免版本与审批绑定变化；在文档和 CLI 报错里明确写“opset 中存在但当前缺证据生成器，调用会 fail-closed”。如果你认为必须标 `supported=False`，请说明为什么值得现在改 opset。
- **阈值**：本轮不改 200/2000，继续标为“未校准默认值”；在影响信息中保留绝对数，并在文档中写明“小表可能过松、大表可能过严”。是否改成比例，等真实数据实验再定。
- **CLI 范围**：`init/status/propose --script/diff/approve/commit/verify`；`approve` 只接受交互式 TTY，不提供 `--yes`；脚本只走 worker JSON 请求路径；`revert` 暂不进入本轮；输出同时支持人类可读和 `--json`。
- **威胁模型**：明确写“CLI 审批防误操作、陈旧预览、计划/预览不一致和内核 bug；不防同用户恶意进程”，不使用“防篡改”“Agent 无法自批”这类表述。

## 请你只回答

1. 上述 5 条处理方式，哪些同意、哪些反对？反对的给出替代方案。
2. `ask_user` 最小处理器是否会和“模型不能自批”冲突？如果有，最小正确实现应长什么样？
3. `convert_unit` 保持 `supported=True` 但文档标注 fail-closed，是否可接受？
4. 阈值本轮不改，只写清绝对数风险，是否可接受？
5. 你对 CLI 的 `propose --script` 输入格式有什么最低要求？请给一个最小 JSON 形状，不要展开成完整协议。
6. 如果你认为还有比 A 更该先做的，直接推翻上一轮结论并说明理由。
