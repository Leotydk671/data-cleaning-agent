# 10b2 补充：PyInstaller、A-lite、桌面端与分阶段方案

> 以下全是建议，当前没有实现任何打包。耗时数字是经验量级，以实测为准。

## 1. PyInstaller onedir 落地

| 项 | 建议 |
|---|---|
| 入口 | 单独写一个 `entry.py`，只调用 `dq_core.cli:main`。不要直接打包包目录。 |
| spec 关键项 | `console=True`、`upx=False`（UPX 会显著增加杀毒误报）、`noarchive=False`、`exclude_binaries=True` 配合 `COLLECT`（即 onedir） |
| hidden imports | `collect_submodules('pandas._libs')`、`pyarrow.vendored.version`、`dq_core` 里所有动态 import 的插件模块 |
| collect | `collect_dynamic_libs('pyarrow')`（arrow*.dll、parquet*.dll）、`collect_data_files('pyarrow')`、`tzdata`（Windows 没有系统时区库） |
| 版本 | 固定 `pyinstaller` 和 `pyinstaller-hooks-contrib` 的版本，pandas/pyarrow 的 hook 在 contrib 里 |

**pandas/pyarrow 最容易漏的东西**
- pyarrow 的 DLL，以及 numpy 的 openblas DLL。
- `pandas._libs.tslibs.*` 子模块。
- tzdata 数据。
- pyarrow 的可选模块（dataset/compute）只在运行时 import，静态分析看不到。

**防止误打包**
- `excludes=['pytest','pandas.tests','numpy.tests','pyarrow.tests','tkinter','IPython']`。
- `datas` 只用白名单，禁止 glob 整个仓库。
- 构建后在 CI 里检查 `dist/` 文件清单，出现 `tests|docs|workspace|private|.env` 就失败。

**干净 Windows 的最小 smoke test**（Windows Sandbox 或全新 VM，不装 Python/VC++）
1. 解压到 `C:\测试 目录\dq\`，也就是同时带中文和空格的路径。
2. 运行 `dq_core.exe --version`。
3. 运行 `dq_core.exe self-check`：import pandas/pyarrow，写一个 parquet 再读回，比较内容。
4. 退出码为 0，且 stderr 为空。

**锁版本**
- 用 `uv pip compile --generate-hashes` 或 pip-tools 生成锁文件。
- Python 版本精确到小版本，构建机镜像也固定。

**签名与误报（没有证书时）**
- 不签名，随包提供 `SHA256SUMS`。
- README 说明 SmartScreen 拦截时点“仍要运行”，或用 `Unblock-File` 解除。
- 出现误报时提交到 Microsoft WDSI。
- macOS 用 ad-hoc 签名，并说明如何去掉 quarantine 属性。

## 2. A-lite 启动开销

**测量方法**
- `hyperfine -w 3 "dq_core.exe noop"`：测墙钟时间，区分冷启动和热启动。
- `python -X importtime -m dq_core noop`：看每个 import 的耗时。
- 冷启动要在重启后或清缓存后测。Windows 上 Defender 首次扫描可能要数秒。

| 手段 | 典型改善 | 说明 |
|---|---|---|
| 懒加载 pandas/pyarrow | 不需要数据的调用省 0.3–1s | 收益最大，优先做 |
| 预编译 pyc | 只省首次编译，约几十 ms | PyInstaller 已自带 pyc |
| 一次性预热进程 | 冷启动从数秒降到亚秒 | 只改善首次调用（文件缓存和 AV 扫描），不改善稳态 |

**何时改成常驻 worker**
- 热启动 p50 超过约 1s，或启动开销超过任务耗时的 30%；
- 或者单个会话累计启动开销超过约 10s。

**常驻 worker 会破坏的假设**（我推测 A-lite 是“每次调用一个独立进程”，请确认）
- 调用之间状态互不泄漏（全局变量、缓存、`sys.modules` 被 monkeypatch）。
- 每次重新设置 cwd、env 和权限。
- 超时直接 kill，不影响其他调用。
- 内存不会随时间累积。

**最小替代方案**
- 每个会话一个 worker，通过 stdin/stdout 走 JSON-lines，不开 socket。
- 绑定父进程 PID，父进程退出则 worker 退出。
- 每个请求显式传入 cwd/env。
- 每 N 次调用或空闲超时后回收重启。
- 超时 kill 后重新拉起。
- 保留一次性模式作为回退开关。

## 3. 桌面端

| 方面 | Electron | Tauri |
|---|---|---|
| sidecar 打包 | onedir 目录放进 `extraResources`，不能放进 asar | `externalBin` 只适合单文件，onedir 要放进 `resources`，用完整路径 spawn |
| 启动 | 从主进程 spawn，渲染进程关闭 nodeIntegration | 在 capabilities 里白名单命令和参数 |

**通用注意点**

| 方面 | 要点 |
|---|---|
| 启动 | 按需启动；应用退出时连带杀掉子进程（Windows 用 Job Object） |
| 路径 | 安装目录只读，可写数据放用户数据目录；参数用数组传，不走 shell，以免 Unicode 和空格出问题 |
| 权限 | 不要求管理员权限，安装到用户级目录 |
| 更新 | sidecar 和壳一起整包更新；启动时用 `--version` 握手，检查协议版本是否匹配 |
| 签名 | 理想情况下壳、sidecar 和其中 DLL 都签名；macOS 公证要求逐个签名 .so，没有开发者账号就无法公证 |

**exe 还是嵌入式 Python**：选 PyInstaller onedir exe。嵌入式 Python 只在需要用户自带脚本或插件时才考虑。

**能否共用发布物**：能。同一个 `dq_core/` onedir 目录，CLI 用户直接拿 zip，桌面端把它原样放进 resources。前提是 CLI 的 JSON 协议保持稳定。

## 4. 分阶段方案

| 阶段 | 运行形态 | 锁文件 | CI matrix | smoke test |
|---|---|---|---|---|
| 现在（Pi 未接入） | conda 开发环境 | `environment.yml` + `pip` 锁文件 | ubuntu、windows × 1 个 Python 版本 | pytest + `self-check` |
| 接入 Pi 后 | 独立 venv 从源码运行 | 带 hash 的锁文件 | 同上，加启动基准 | 工具调用契约测试，hyperfine 阈值作为门禁 |
| 第一个可分发包 | onedir Windows x64 zip | 锁文件 + 固定 PyInstaller 版本 | windows-latest 构建，再到干净 runner 测试 | 第 1 节的四步 |
| 论文/最终交付 | 打 tag 冻结 zip（桌面端可选） | 同上，另附 SBOM 和许可证清单 | 再加 macOS（可选） | 中文路径、断网、全新 VM |

## 失败剧本

| 剧本 | 早期信号 | 缓解 |
|---|---|---|
| conda 分发 | 换路径后找不到 DLL，或 prefix 硬编码 | 禁止；只作开发环境 |
| onefile | 每次调用都慢，`%TEMP%` 膨胀，AV 拦截 | 改用 onedir |
| onedir | 文件多、体积大，漏 hook 报 `ModuleNotFoundError` | 加 excludes、补 hook、用 self-check 覆盖可选模块 |
| 中文/空格路径 | 只在用户机器上失败 | CI 固定用中文空格路径测试，路径统一用 `pathlib`，参数不拼 shell |
| 缺 VC++ runtime 或 pyarrow DLL | `DLL load failed` | 确认 `collect_dynamic_libs`；必要时附带 VC++ 可再发行包或在文档写明 |
| A-lite 启动变慢 | hyperfine 基准回归 | 先做懒加载，再做预热，最后才上常驻 worker |

## 需要拍板（按优先级）

1. 第一个分发包是否只支持 Windows x64。
2. pyarrow 选 14.0.1 并约束 `numpy<2`，还是升级到 ≥16。
3. 是否接受“未签名 + SHA256”的交付方式。
4. A-lite 的启动阈值定多少（建议 p50 ≤ 1s）。
5. 桌面端是否进入最终交付范围，以及选 Electron 还是 Tauri。

