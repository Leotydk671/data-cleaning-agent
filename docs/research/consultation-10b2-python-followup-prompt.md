# 咨询 10b2：只补 PyInstaller、A-lite、桌面端与分阶段方案

日期：2026-10-31。前面的 10b 已经给出以下结论，请**不要重复**，只补缺失部分：

- conda 环境（`-p ./.conda`）不可重定位，只能当开发环境，不能当分发物。
- 推荐 PyInstaller `--onedir`，按平台分别构建，zip 分发；不要用 `--onefile`，因为 A-lite 每次调用都会解压。
- 备选是 Windows embeddable Python + 展开的 site-packages。
- 构建环境要和开发环境分开；不要从 conda base 构建。
- `pyarrow>=14,<15` 没有约束 numpy，pip 可能装 numpy 2.x 导致 ABI 错误；pyarrow 14.0.0 还有 CVE-2023-47248，建议至少 14.0.1，或升级到 ≥16。

请只回答下面四块，尽量用表格，控制在 1500 字以内。

## 1. PyInstaller onedir 的落地步骤

- 需要哪些 spec 配置、hidden imports、collect-data/collect-dynamic-libs；
- pandas/pyarrow 最容易漏什么；
- 如何避免把测试、docs、workspace、private 打进包；
- 在干净 Windows 机器上的最小 smoke test；
- 如何固定版本、如何签名/杀毒误报处理（课程项目没有证书时怎么办）。

## 2. A-lite 启动开销

- 如何测量一次工具调用的 Python 启动时间；
- 懒加载、预编译 pyc、预热一次性进程分别能改善多少；
- 什么阈值下应该改成常驻 worker；
- 常驻 worker 会破坏 A-lite 的哪些安全假设，最小替代方案是什么。

## 3. 桌面端

- Electron/Tauri 下 Python 应该怎么作为 sidecar 打包；
- 启动、路径、权限、更新、签名分别要注意什么；
- 是否应该把 `dq_core` 打成 exe，还是分发嵌入式 Python；
- CLI 和桌面端能否共用同一个发布物。

## 4. 分阶段方案与失败剧本

给出：

- 现在（Pi 未接入）、接入 Pi 后、第一个可分发包、论文/最终交付，分别用什么；
- 每个阶段的锁文件、CI matrix、smoke test；
- 以下失败剧本的早期信号和缓解：conda 分发、PyInstaller onefile、PyInstaller onedir、中文/空格路径、干净机器缺 VC++ runtime 或 pyarrow DLL、A-lite 启动明显变慢；
- 需要用户拍板的事项排序。

不要声称当前已经实现了任何打包。
