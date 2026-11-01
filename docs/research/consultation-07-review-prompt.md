你是一名严格的系统安全与智能体架构红队审稿人。下面是一个四人课程项目的“智能体侧”安全内核最新状态。请只根据我给出的材料做审查，不要假设仓库里还有未展示的检查；如果结论依赖未提供的代码，请明确说“材料不足”。

## 背景与硬约束

- 目标是做一个与具体数据集无关、与数据形式尽量无关的表格数据质量智能体。
- 采用开源的 Pi 作为 agent harness（尚未接入），Python `dq_core` 作为唯一可信执行内核。
- 模型不可信；宿主/人类可信但当前没有 OS 级隔离。
- 原则是 fail-closed：遇到不确定、证据不足或高风险，停止或转人工；不能靠提示词约束。
- 用户明确要求：既支持自主端到端，也支持多级人机协作；遇到问题先问，不要自行主张。
- 当前只实现 `review` 和 `guarded`，`auto` 被代码拒绝。
- 当前模型领域工具 6 个：inspect/profile/detect/propose_plan/commit_plan/verify；另有宿主语义澄清 `ask_user`（尚未实现）。`revert`、审批、`publish` 不在模型工具里。
- 全部 Python 测试最近结果是 36 passed，只有一个 pyarrow 弃用警告。

## 本轮新增/修改的关键行为

1. `HostControl` 在 `proposal_summary`、`approve`、`approve_and_commit` 前调用 `_validated_proposal`：
   - 先让 session 校验 proposal；
   - 要求 preview 目录存在 `complete.json`；
   - `complete.complete is True`、`proposal_id` 一致、`preview_hash` 一致；
   - 要求 `data.parquet`、`diff.parquet`、`summary.json` 三个文件存在。
2. `set_cell` 和 `fill_constant` 在 `run_plan` 末尾追加 flag：
   `{"code":"literal_write_requires_approval","message":"writing a literal value has no independent evidence and requires human review","steps":[...]}`。
   由于 `_risk` 遇到 flags 会把风险至少升到 R3，`_needs_approval` 在 guarded 下会因为 flags 要求审批。
3. `_swap_day_month` 现在只在“第一个日期指令是 %d 或 %m”时推导日/月互换：
   - `%Y-%m-%d`、`%b %d %Y` 不推导，避免把 ISO 或含月份名的格式误判为日/月歧义；
   - `%d/%m/%Y`、`%m/%d/%Y` 推导互换。
4. `DQError.to_dict()` 对错误详情递归清洗：字符串用 `safe_text` 转义控制字符/双向文本并截断；dict/list 最多 50 项；深度最多 4。

## 关键代码

```python
# host.py
def _validated_proposal(self, session, proposal_id):
    proposal = session._proposal(proposal_id)
    preview_dir = safe_join(session.run_dir, f"previews/{proposal_id}")
    complete_path = safe_join(preview_dir, "complete.json")
    if not complete_path.exists():
        fail("preview_incomplete", "proposal has no complete preview", proposal_id=proposal_id)
    complete = read_json(complete_path)
    if (
        not isinstance(complete, dict)
        or complete.get("complete") is not True
        or complete.get("proposal_id") != proposal_id
        or complete.get("preview_hash") != proposal["preview_hash"]
    ):
        fail("preview_incomplete", "preview marker does not match the proposal", proposal_id=proposal_id)
    for name in ("data.parquet", "diff.parquet", "summary.json"):
        if not safe_join(preview_dir, name).is_file():
            fail("preview_incomplete", "preview artifact is missing", proposal_id=proposal_id, artifact=name)
    return proposal
```

```python
# ops.py run_plan 末尾
literal_write_steps = [step["step_id"] for step in steps if step["op"] in {"set_cell", "fill_constant"}]
if literal_write_steps:
    flags.append({
        "code": "literal_write_requires_approval",
        "message": "writing a literal value has no independent evidence and requires human review",
        "steps": literal_write_steps,
    })
```

```python
# session.py
def _swap_day_month(date_format: str) -> str | None:
    parts = re.split(r"(%[A-Za-z%])", date_format)
    first_date_directive = next(
        (part for part in parts if part in {"%d", "%m", "%b", "%B", "%y", "%Y"}),
        None,
    )
    if first_date_directive not in {"%d", "%m"}:
        return None
    if "%d" not in parts or "%m" not in parts:
        return None
    swapped = ["%m" if part == "%d" else "%d" if part == "%m" else part for part in parts]
    return "".join(swapped)
```

```python
# session.py 关键风险/审批逻辑
if any(step["op"] in {"parse_datetime", "map_categories", "convert_unit", "standardize_missing"} for step in steps) and changed_cells:
    impact_rank = max(impact_rank, 3)

def _needs_approval(self, risk, impact, uncertain):
    return (
        self.policy.autonomy == "review"
        or risk in {"R4", "R5"}
        or (risk == "R3" and (
            impact["changed_cells"] > self.policy.max_auto_changed_cells
            or impact["cumulative_changed_cells"] > self.policy.max_cumulative_changed_cells
            or bool(impact.get("flags"))
        ))
        or bool(uncertain)
    )
```

```python
# errors.py
def _safe_detail(value, depth=0):
    if depth > 4:
        return "<truncated>"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else str(value)
    if isinstance(value, str):
        from .util import safe_text
        return safe_text(value, limit=240)
    if isinstance(value, dict):
        from .util import safe_text
        return {safe_text(str(key), limit=80): _safe_detail(child, depth + 1)
                for key, child in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_safe_detail(child, depth + 1) for child in list(value)[:50]]
    return f"<{type(value).__name__}>"
```

## 已知未封住的风险（文档中已承认）

- 没有 OS 级沙箱：同用户进程仍可能读 oracle、改事件日志或伪造凭据。
- Pi 未接入，Node/npm 未安装。
- `auto` 未开放；200/2000 阈值未实验校准。
- `convert_unit` 缺 `unit_analysis` 证据生成器；`handle_outliers` 未实现。
- 字面值写入现在强制审批，但没有逐格证据生成器。
- 事件哈希链不是签名。

## 请重点审查以下问题

1. HostControl 的 preview 校验是否真的能防止“人看到 A、内核提交 B”？同用户攻击者能否在审批后替换 preview 文件或 complete.json，而不被 commit 的重算 preview_hash 发现？还有哪些文件完整性/TOCTOU 缺口？
2. 把 `set_cell`/`fill_constant` 统一标记为必须审批，是否合理？会不会误伤正常的自主端到端流程，或者仍然留下“模型先做别的变换再字面写入”的绕过？是否应进一步删除、限制次数、要求来源证据，或改成人工显式触发？
3. `_swap_day_month` 对 Python strptime 各种格式（%D、%x、%b、%B、%y、时间在前、时区、转义 %% 等）是否仍有误判/漏判？请给出具体反例。
4. 错误详情清洗是否会导致信息丢失、循环导入、类型契约破坏或新的注入路径？是否还应清洗 message/diff/审批摘要的其他路径？
5. 从“零训练智能体、可自主也可协作”的总体目标看，这一轮的安全收紧是否过度，是否会显著削弱模型能力或让系统变成只会请求许可的壳？请区分“必要安全”与“过度工程”。
6. 当前最应该先做的下一道门是什么：Pi 工具清单接入、OS 隔离、CLI 审批/ask_user，还是阈值实验？给出排序和理由。
7. 文档声称“已经封住”的出口中，有没有夸大或不准确的表述？请指出具体应改的说法。

## 输出要求

- 先给一句总体判断：可以继续 / 先修再继续 / 不建议继续。
- 然后按严重度列出问题：Blocker / High / Medium / Low。
- 每条包含：问题、为什么危险或为什么只是理论风险、可验证的攻击/失败剧本或反例、最小修复建议。
- 单独列出“我认为你过度设计了什么”和“我认为你还漏了什么”。
- 不要泛泛而谈，不要用“建议加强测试”这种没有具体对象的建议；尽量给可执行断言。
- 如果你认为某个担忧在当前威胁模型下不成立，也请明确说。