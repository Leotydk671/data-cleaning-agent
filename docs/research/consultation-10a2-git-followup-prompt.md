# 咨询 10a2：只补 Git 分发布、合并契约与失败剧本

日期：2026-10-31。前面的 10a 已经给出以下结论，请**不要重复**，只补缺失部分：

- Git 分支不是访问控制；公开仓库绝对不能放 oracle；私有仓库所有协作者也能读所有分支。
- 默认 clone 会拿到其他分支对象；`--single-branch`、partial clone、sparse-checkout 都只是带宽优化。
- 推荐“代码仓库 + 数据私有仓库/库外存储”，代码仓库用 `data.lock.json` 引用 public bundle；test oracle 只在数据组。
- 分发建议 4 个 profile：`runtime`、`eval-kit`、`oracle-pack`、`dev`。
- 打包必须白名单，并从 `git archive <tag>` 构建。
- 当前威胁模型是防呆、不防同用户恶意进程；一旦 oracle 进入 Git 历史就视为永久泄漏。

请只回答下面四块，尽量用表格，控制在 1500 字以内。

## 1. 四个 profile 的具体内容

对 `runtime`、`eval-kit`、`oracle-pack`、`dev` 分别列出：

- 包含什么；
- 不包含什么；
- 谁可以拿；
- 如何命名/版本化；
- 最小验收测试。

特别说明“带测试/不带测试”应该拆成哪几种东西（测试代码、测试输入、答案 oracle），避免歧义。

## 2. eval-kit 与 oracle-pack 的交付

- 公开 release、私有 release、手工发送、加密压缩包、只在评测机构建，这几种方式怎么选？
- 如果评测人员和 Agent 同机运行 eval-kit/oracle-pack，风险是什么？最小缓解是什么？
- 发布包里是否应包含 `workspace/` 模板、示例数据、README、许可证、版本 manifest？
- 干净机器 smoke test 最少要测什么？

## 3. 四人合并的最小 Git 契约

给出一个可以直接照做的表：

- 目录边界（agent 代码、数据、oracle、文档、脚本、workspace、private）；
- 分支命名和合并流程；
- 数据版本如何标识，代码如何引用；
- `.gitignore` / `.gitattributes` / Git LFS 的边界；
- CI 如何只跑代码测试、不接触 oracle；
- PR 检查清单：哪些文件/路径出现就拒绝合并；
- release tag 和制品命名；
- 数据组和 agent 侧各自负责什么。

## 4. 失败剧本与推荐顺序

列出以下三项的失败剧本、早期信号、缓解办法：

1. oracle 放 Git 分支；
2. 用 runtime/eval-kit/oracle-pack 三个 artifact 分发；
3. 四人 monorepo 合并。

最后给出：在“评测执行与分数可见性、任务定义、`_rid`/`_split`/噪声日志”三项暂缓的前提下，未来 1–2 周关于 Git 和分发的最小行动顺序，以及需要用户拍板的事项排序。

不要声称当前已经实现了任何隔离或打包。
