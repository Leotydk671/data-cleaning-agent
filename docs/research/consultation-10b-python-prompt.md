# 咨询 10b：自包含 Python、conda 环境与可分发包

日期：2026-10-31。请只基于这份材料回答，不要假设你看过之前的对话。回答请完整；如果篇幅长，用表格压缩。

## 1. 项目背景

我们在做一个“表格数据质量治理智能体”课程项目，四人小组。我负责智能体侧，三位队友负责数据集。最终交付物希望“任意机器可用”，其他人可以直接使用；分发时可以选择带测试数据或不带测试数据。

智能体侧现状：

- 路线是 Pi（Node/TypeScript agent harness）+ A-lite（每次工具调用启动一个短命 Python 子进程）；
- Python 内核 `dq_core` 已有版本、审批、预览、diff、证据和最小 CLI；
- CLI 入口是 `python -m dq_core.cli`，安装后是 `dq`；
- `pyproject.toml` 要求 Python >=3.12，依赖 `pandas>=2.2,<3`、`pyarrow>=14,<15`；
- 当前机器：Windows 10 Home China 25H2，非管理员；有 conda 24.11.3；base 环境 Python 3.12.3；pandas/pyarrow 已安装；`conda-pack` 已安装；PyInstaller 未安装；没有 Docker/Podman；WSL 访问被拒；Windows Sandbox 家庭版不可用；
- 项目路径包含中文（`C:\Users\JMaoS\Desktop\数据挖掘实验\...`），当前项目根路径约 75 字符；`LongPathsEnabled=1`；
- 最终可能做桌面端（Electron 或 Tauri），也可能只做 CLI。

## 2. 用户的想法

用户希望：

- 用 conda 创建一个“以路径定位的环境”，例如 `conda create -p ./.conda`；
- 这个环境能跟着项目走，换机器也能用；
- 最终交付一个自包含的包，普通用户不用自己装 Python 依赖；
- 评测人员可以选择带测试数据的版本。

## 3. 请回答的问题

### 3.1 方案比较

请比较以下方案，并给出明确推荐：

1. `conda create -p ./.conda`（项目内路径环境）
2. `python -m venv .venv`
3. `conda-pack`
4. PyInstaller `--onedir`
5. PyInstaller `--onefile`
6. Nuitka
7. Python embeddable package + zipapp
8. shiv / pex
9. uv 管理的环境

对每种说明：

- 是否真的“自包含”、能否换机器/换路径；
- 体积、启动时间、构建复杂度；
- 对 pandas/pyarrow 这类大依赖的支持；
- Windows 杀毒误报、中文路径、空格路径、VC++ runtime 的风险；
- 跨平台（Windows/Linux/macOS）是否要分别构建；
- 与 A-lite（每次工具调用启动 Python 子进程）的启动开销是否冲突；
- 适合“开发环境”还是“发布环境”。

### 3.2 conda 环境到底能不能跟着项目走

请具体回答：

1. `conda create -p ./.conda` 的环境是否可重定位？把整个项目目录复制到另一台机器/另一个路径，能否直接运行？
2. `conda-pack` 打包的环境能否换路径？`--dest-prefix` 解决什么、不能解决什么？
3. conda 环境里是否有绝对路径写死（shebang、`.pth`、`conda-meta`、编译扩展的 rpath）？请举具体例子。
4. 如果只是“同一台机器、同一个路径”，`conda create -p` 是否足够？为什么？
5. 如果目标是“任意机器可用”，conda 环境是否应该作为分发物？还是只作为开发环境？

### 3.3 PyInstaller 与 A-lite

1. `--onefile` 是否每次启动都解压到临时目录？对 A-lite 的每次工具调用意味着什么？
2. 是否应该用 `--onedir`？`--onedir` 如何分发、如何启动？
3. PyInstaller 打包 pandas/pyarrow 常见的 hidden import、DLL、数据文件问题是什么？
4. 在干净 Windows 机器上，最小 smoke test 应该测什么？
5. 如果启动开销不可接受，是否应该把 `dq_core` 改成常驻 worker？这会破坏 A-lite 的哪些安全假设？

### 3.4 桌面端

如果最终做 Electron 或 Tauri：

1. Python 应该怎么打包成 sidecar？
2. 启动、路径、权限、更新、签名分别要注意什么？
3. 是否应该把 `dq_core` 打成 exe，还是分发嵌入式 Python？
4. 桌面端和 CLI 是否可以共用同一个 `dq_core` 发布物？

### 3.5 推荐分阶段方案

请给出：

1. 现在（Pi 未接入）用什么开发环境；
2. 接入 Pi 后用什么；
3. 第一个可分发包用什么；
4. 论文/最终交付用什么；
5. 每个阶段的构建脚本、锁文件、CI matrix 和 smoke test 建议；
6. 需要用户拍板的事项，按重要性排序。

### 3.6 对抗分析

请列出以下失败剧本、早期信号和缓解办法：

1. 用 conda 环境做分发；
2. 用 PyInstaller 单文件做分发；
3. 用 PyInstaller onedir 做分发；
4. 项目路径含中文/空格；
5. 干净机器缺 VC++ runtime 或 pyarrow DLL；
6. A-lite 每次启动 Python 导致交互明显变慢。

## 4. 输出要求

1. 先给结论，再给表格和失败剧本；
2. 每个建议说明代价和适用阶段；
3. 不要声称当前已经实现了任何打包；
4. 如果某个方案需要管理员、重启、额外机器或付费服务，请明确标出；
5. 指出这份材料里的自相矛盾或遗漏。
