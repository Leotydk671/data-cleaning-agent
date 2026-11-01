# 咨询 10b：自包含 Python、conda 环境与可分发包

以下判断仅基于本材料。文中体积和耗时都是量级估计，**必须在你的机器上实测**。目前任何打包都还没有实现，下文全部是建议。

---

> 归档说明：这是 Claude 对 `consultation-10b-python-prompt.md` 的原始回复。回答在 §1 方案比较表格中途被截断；PyInstaller、A-lite、桌面端和分阶段方案由 `consultation-10b2-python-followup.md` 补全。两份合起来才是完整意见。

## 0. 结论

1. **conda 环境（`-p ./.conda`）只能当开发环境，不能当分发物。** conda 环境不可重定位，复制到别的路径或别的机器都不保证能跑。"环境跟着项目走"和"任意机器可用"这两个目标本身互相矛盾。
2. **推荐的发布形态是 PyInstaller `--onedir`**，按平台分别构建，打成 zip 分发。**不要用 `--onefile`**：它每次启动都要解压，和 A-lite"每次工具调用起一个进程"的模式直接冲突。
3. **备选方案是 Windows embeddable Python 加上一个展开的 site-packages 目录（不用 zipapp）。** 如果 PyInstaller 的杀毒误报解决不了，就切到这个方案。它的 `python.exe` 带 PSF 签名，误报风险更低，但只适用于 Windows。
4. **构建环境要和开发环境分开。** 发布物应从一个干净的 pip/uv 虚拟环境构建，依赖用锁文件固定。不要从 conda base 构建，因为 conda 的 numpy/pyarrow 会带入 MKL 和 `Library\bin` 下的 DLL，PyInstaller 容易漏收，体积也会膨胀。
5. **有一个当前就要处理的阻断风险**：`pyarrow>=14,<15` 没有约束 numpy。pip 会装上 numpy 2.x，而 pyarrow 14 是针对 numpy 1.x 编译的，导入时会报 ABI 错误。要么加 `numpy<2`，要么把 pyarrow 升级到 ≥16（推荐）。另外，pyarrow 14.0.0 有 CVE-2023-47248，至少要用 14.0.1。
6. **"普通用户不用装任何东西"这个目标还漏了 Node/Pi 本身和 LLM 密钥**，见 §7。
7. **A-lite 启动慢时，先做三件事**：懒加载、预编译 pyc、预热一次性进程。都不够时再考虑常驻 worker，因为常驻 worker 会破坏 A-lite 的隔离假设（见 §3.5）。

---

## 1. 方案比较（问题 3.1）

### 1a. 自包含性、体积、构建

| # | 方案 | 真自包含？ | 换路径 / 换机器 | 体积量级（含 pandas+pyarrow） | 启动 | 构建复杂度 | 跨平台 |
|---|---|---|---|---|---|---|---|
| 1 | `conda create -p ./.conda` | 是，自带解释器和 DLL | **都不行**，路径写死（见 §2） | 0.5–1.5 GB（conda-forge 的 pyarrow 依赖链很长） | 同普通 Python；若用 `conda run` 会额外多 1 s 以上 | 低 | 每个 OS/架构单独建 |
| 2 | `python -m venv .venv` | **否**，依赖基础解释器（`pyvenv.cfg` 里的 `home=` 是绝对路径） | 都不行 | 约 200–300 MB | 快 | 低 | 每个 OS 单独建 |
| 3 | `conda-pack` | 是 | 换路径需在目标机执行 `conda-unpack`；换机器要求同 OS、同架构 | tar.gz 约 200–500 MB | 同 conda | 中（不能包含 editable 安装；不能打包 base 环境） | 每个 OS 单独打 |
| 4 | PyInstaller `--onedir` | 是 | **可以**，目录可以放在任意位置 | 解压后约 150–300 MB，zip 后约 60–120 MB | 接近普通 Python | 中（要处理 hook 和 spec） | **每个 OS 单独构建**，不能交叉编译 |
| 5 | PyInstaller `--onefile` | 是 | 可以 | 单个 exe 约 60–120 MB | **慢**：每次解压到 `%TEMP%`，多出数秒 | 中 | 每个 OS 单独构建 |
| 6 | Nuitka（standalone） | 是 | 可以 | 与 onedir 相近或更大 | 与 onedir 相近 | **高**：需要 C 编译器，带 pandas 编译要几十分钟 | 每个 OS 单独构建 |
| 7 | embeddable Python + zipapp | 是 | 可以（`python312._pth` 用相对路径） | 约 200–300 MB | 快 | 中（无 pip，需手工 `pip install --target`） | **embeddable 只有 Windows 版**；Linux/mac 需改用 python-build-standalone |
| 8 | shiv / pex | **否**，目标机必须有 Python 3.12 | 换路径可以；换机器需要同 OS 且有解释器 | 单文件约 60–100 MB | 首次运行解压到 `~/.shiv` 或 `~/.pex`，之后较快 | 低到中 |

