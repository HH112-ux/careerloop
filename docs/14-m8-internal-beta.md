# CareerLoop M8 内测说明（`careerloop-m8-internal-beta.3`）

**状态：内测候选，不是正式发布。** 本文面向由 Owner 邀请的内测者；请只使用合成资料，不要录入真实简历、联系方式、账号密码或生产密钥。

> **重要：请勿使用 `m8-internal-beta.2`。** beta.2 的正式 Windows ZIP 在离线复测中缺少 Windows 条件依赖 `tzdata`（GitHub Actions run `53096331137`），该版本已由 `m8-internal-beta.3` 取代并保留作失败记录。请只下载 beta.3 资产。

## 版本与来源

- 版本标识：`careerloop-m8-internal-beta.3`，Git 标签 `m8-internal-beta.3`。
- 预发布页：<https://github.com/HH112-ux/careerloop/releases/tag/m8-internal-beta.3>。
- 分支：`HH112-ux/careerloop-beta`。发布提交和 GitHub 预发布见标签 `m8-internal-beta.3`。
- 来源：`HH112-ux/careerloop` 主线 `0a83c0a900b86d5f1da3809677033a13697cfeeb` + `relcopy93` 候选 + CLAIM v7 候选（`docs/13-m8-local-model.md`、`rewriting/analysis.py`、`rewriting/tests.py` 三处相对差异）。
- 本次 beta.3 只修复内测 Windows 离线轮子闭包（显式纳入并校验 `tzdata`）并更新启动器、打包/验证脚本、说明和版本标识，不改变产品核心逻辑，也不合并 `main`。`m8-internal-beta.1` 标签和资产保持原样、不可变；`m8-internal-beta.2` 保留为失败记录，不再用于内测。

## 进入方式

### 临时 HTTPS 入口（若 Owner 已发放）

Owner 会私下提供一次性 HTTPS 地址、入口口令和合成测试账号。入口有两层基础访问控制：

1. 浏览器先弹出 HTTP Basic 鉴权，输入 Owner 私下提供的入口口令；
2. 再使用合成测试账号登录，或打开 `/demo/` 查看无需账户登录的虚构演示。

临时入口按短时资源管理，默认按 72 小时有效期说明，具体截止时间以 Owner 的邀请通知为准。Owner 可在工作区执行 `./release/beta/stop-hosted.sh` 停止临时入口；停止后原地址失效。若临时入口因隧道配额或网络不可用，请改用下方自包含内测包。

### 自包含内测包（macOS / Linux / Windows）

请只下载以下 beta.3 资产及其校验文件：

- `careerloop-m8-internal-beta.3.tar.gz`
- `careerloop-m8-internal-beta.3.zip`
- `careerloop-m8-internal-beta.3.sha256`

内测包包含跨平台 Python 启动器 `start-beta.py` 与各平台入口：

- Windows：`start-beta.cmd`（推荐）和 `start-beta.ps1`；
- macOS / Linux：`start-beta.sh`；
- 离线依赖按平台隔离：`wheelhouse/windows-x64-cp312/` 对应 CPython 3.12 Windows x64（含 `tzdata` 在内共 24 个 wheel），`wheelhouse/macos-arm64-cp312/` 对应 CPython 3.12 macOS arm64（23 个 wheel）。启动器根据实际虚拟环境 Python 的平台、位数和版本选择；无法匹配或离线安装失败时会回退到 PyPI 在线安装公开依赖，并在失败时打印明确错误。

包内 `LICENSE` 为 MIT 许可证；`INVITE.md` 为本说明。Windows 入口使用 CRLF 换行，Python 与 shell 脚本使用 LF 换行。首次运行会在解压目录建立独立 `.venv`、独立 SQLite 数据库和合成资料，不连接试测数据库或生产数据库，也不会安装系统级服务。

#### Windows 10/11 x64（原生路径，无需 WSL）

前提：安装官方 **CPython 3.12 x64**（建议从 <https://www.python.org/downloads/windows/> 安装，并保留 Python Launcher；或在 `PATH` 中已有 64 位 Python 3.12）。在 PowerShell 或 cmd 中确认：

```powershell
py -3.12 --version
```

应看到 `Python 3.12.x`。如果本机没有 `py` 启动器、但已有 64 位 Python 3.12 在 `PATH` 中，也可以运行 `python --version` 确认版本为 `3.12.x`；两个 Windows 入口都会按顺序查找 `py -3.12`、64 位 `python` 和 `python3.12`，并校验确切的 3.12 版本与 64 位架构。32 位 Python、ARM64 Python 或 Python 3.13 不匹配本包内置 Windows 轮子，请安装 3.12 x64。

在 PowerShell 中解压并从解压目录启动：

```powershell
Expand-Archive -LiteralPath .\careerloop-m8-internal-beta.3.zip -DestinationPath .
Set-Location .\careerloop-m8-internal-beta.3
.\start-beta.cmd
```

如果使用 cmd.exe：先用资源管理器解压 ZIP，进入 `careerloop-m8-internal-beta.3` 文件夹，在地址栏输入 `cmd` 回车，然后执行：

```bat
start-beta.cmd
```

在其他目录使用 cmd 时，先切换到解压目录，例如 `cd /d "<解压目录>\careerloop-m8-internal-beta.3"`，再执行 `start-beta.cmd`。如需直接验证 PowerShell 包装脚本（绕过执行策略限制）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-beta.ps1
```

首次启动会创建 `.venv`（Windows 下解释器为 `.venv\Scripts\python.exe`），优先从 `wheelhouse\windows-x64-cp312\` 离线安装依赖（包含 `tzdata`），执行 SQLite 迁移并写入合成数据，然后在 `127.0.0.1` 上启动服务。终端会打印：

- 本机地址，默认 `http://127.0.0.1:18901/`（端口冲突时自动尝试 18901–18940）；
- 演示入口，默认 `http://127.0.0.1:18901/demo/`；
- 合成测试账号 `beta.tester` 和本次自动生成的随机测试密码；
- 凭据文件位置：解压目录下的 `.private\beta-credentials.txt`。密码只在该文件不存在时生成并保存，不会预置进发布包；请勿把该文件发给他人。

停止：在该终端按 `Ctrl+C`。若 cmd 在停止时询问 `Terminate batch job (Y/N)?`，输入 `Y` 回车；PowerShell 入口同样以 `Ctrl+C` 停止。关闭终端窗口也会结束本机服务进程。删除整个解压目录即可同时清除独立 `.venv`、SQLite 数据库、运行时生成的密钥和凭据文件。

Python 3.12 x64 不必联网即可完成依赖安装（Windows 轮子已随包提供）；若使用不匹配的 Python 版本、离线轮子缺失或离线安装失败，启动器会回退到 PyPI 在线安装公开依赖。若网络、代理或防火墙导致在线安装失败，请检查 `https://pypi.org/simple/` 的可访问性及 `HTTP_PROXY`/`HTTPS_PROXY` 设置，终端会显示错误信息。`playwright` 的浏览器二进制不随包下载，本内测的 Web 页面无需额外安装 Chromium 即可使用。

#### macOS / Linux

需要 Python 3.12 或更高版本；macOS arm64 搭配 CPython 3.12 时可使用包内离线轮子。解压后执行：

```sh
tar -xzf careerloop-m8-internal-beta.3.tar.gz
cd careerloop-m8-internal-beta.3
./start-beta.sh
```

使用 ZIP 时先解压到当前目录并进入解压目录，再执行 `./start-beta.sh`；若文件系统未保留可执行位，可改用 `sh start-beta.sh`。`start-beta.sh` 会调用跨平台 `start-beta.py`，其凭据、数据目录、端口回退和停止方式与 Windows 相同（凭据位于 `.private/beta-credentials.txt`，按 `Ctrl+C` 停止）。

## 测试账号与合成资料

- 账号：`beta.tester`。临时 HTTPS 入口的密码由 Owner 私下提供；自包含内测包首次运行自动生成随机密码，打印在终端并保存在解压目录 `.private/beta-credentials.txt`。
- 预置合成资料：虚构人物“林舟”的简历初稿；虚构公司“虚构星河”的岗位“数据分析实习生（合成）”；一条已确认并选用的合成事实“使用 SQL 完成校园社团活动数据统计。”。
- 演示入口：`/demo/` 使用虚构人物“林舟”和 A–D 岗位，状态只保存在当前浏览器会话；临时入口仍受最外层 HTTP Basic 保护。

## 建议体验步骤

1. 进入入口并登录合成账号，确认工作台显示预置简历、岗位和已确认事实；也可以先直接打开 `/demo/` 核对演示页。
2. 依次打开“简历初稿”“经历档案”“目标岗位 JD”“自动找岗”“岗位匹配”“按岗改写”“版本与终审”“模型与授权”“数据与隐私”，核对导航和页面基本样式。
3. 打开 `/demo/` 体验六步流程及异常演练；演示数据不写入真实账户。
4. 如需体验模型能力，在“模型与授权”填写自己的 OpenAI 兼容 API。临时 HTTPS 实例由服务器端调用模型地址，因此无法访问内测者本机的 Ollama；要在本机使用 Ollama，请运行自包含内测包，并填写 `http://127.0.0.1:11434/v1`（模型名以本机实际安装为准）。
5. 只使用合成或故意虚构的材料做操作；完成后把问题和反馈交给 Owner。

## 故障排查

- **找不到 Python 3.12 或入口直接退出**：运行 `py -3.12 --version`；若仍提示找不到，重新运行 python.org 的 Python 3.12 x64 安装程序并勾选 Python Launcher / 将 Python 加入 PATH。也可用 `python -c "import struct,sys; print(sys.version, struct.calcsize('P') * 8)"` 确认显示 3.12 与 64。本内测不需要 WSL，不要用 Microsoft Store 的占位别名代替正式 Python。
- **PowerShell 拒绝运行 `start-beta.ps1`**：直接使用 `start-beta.cmd`（不受 PowerShell 执行策略限制），或执行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\start-beta.ps1`。
- **离线安装失败或提示缺少 wheel**：确认 Python 为 CPython 3.12 Windows x64，且 `wheelhouse\windows-x64-cp312\` 未被删除；不要设置 `PIP_NO_INDEX=1`，除非是在做离线验证。beta.2 曾因该目录漏掉 `tzdata; sys_platform == "win32"` 在离线环境失败，beta.3 已修复；若下载到 beta.2 请改下 beta.3。在线回退需能访问 `https://pypi.org/simple/`，必要时配置 `HTTP_PROXY`/`HTTPS_PROXY`。
- **检测到不完整或来自其他系统的 `.venv`**：删除解压目录下的 `.venv` 后重新运行；这会重新安装依赖，但不会删除 `.private` 中的本地数据。不要把其他电脑或操作系统的 `.venv` 复制进内测包。
- **端口或停止问题**：默认从 `127.0.0.1:18901` 开始尝试 18901–18940；按 `Ctrl+C` 停止，cmd 询问 `Terminate batch job (Y/N)?` 时输入 `Y`。若 Windows 防火墙或杀毒软件拦截本机 Python，允许本地回环访问或换用受控目录重试。
- **验证包完整性**：使用 PowerShell `Get-FileHash .\careerloop-m8-internal-beta.3.zip -Algorithm SHA256` 与 `careerloop-m8-internal-beta.3.sha256` 中对应行比对。

## 已实测与未实测范围

### 已实测

- **macOS arm64 正式资产**：解压 `careerloop-m8-internal-beta.3.tar.gz` 与 `.zip` 后在全新目录运行 `./start-beta.sh` / `start-beta.py`，在禁用 pip 索引与缓存的条件下验证独立 `.venv`、内置 macOS arm64 轮子、SQLite 迁移、合成数据、随机密码写入与打印、服务启动和 `Ctrl+C` 退出；`smoke_beta.py` 检查登录页、匿名 `/demo/`、登录后 14 个主流程/详情页面、静态资源和匿名访问保护。
- **Windows x64 正式资产**：工作流 `.github/workflows/beta-windows-verify.yml` 在 `windows-latest` 上从已发布的 beta.3 ZIP 下载并校验 SHA-256，确认 `wheelhouse\windows-x64-cp312\` 含 `tzdata`，再分别实际通过 `cmd.exe` 的 `start-beta.cmd` 与 Windows PowerShell 的 `start-beta.ps1` 启动内测包；强制离线模式（`PIP_NO_INDEX=1`）验证独立 `.venv`、SQLite 迁移、合成数据、凭据生成/打印以及登录页、匿名演示页、关键页面和静态资源冒烟。具体运行链接与结果记录在 GitHub beta.3 预发布说明中。
- **依赖闭包与包审计**：审查 `requirements.txt` 基础运行时依赖元数据，Windows 条件运行时依赖为 `tzdata`（来自 Django、psycopg 与 tzlocal），beta.3 的 Windows wheelhouse 显式包含并校验 `tzdata==2026.6`。发布前扫描确认不含仓库 `.private/`、本地 `.venv/`、SQLite/日志/密钥文件、本机绝对路径或已知本地密钥；校验和文件覆盖 `.tar.gz` 与 `.zip`。

### 未实测与限制

- Windows 验证运行于 GitHub Actions 的 `windows-latest` x64 Windows Server 环境，**未在实体 Windows 10/11 桌面、中文/其他区域设置、杀毒软件或 Windows 防火墙弹窗环境中人工实测**；Windows 10/11 的命令与 PowerShell 路径依据标准 CPython 3.12 x64 行为提供。
- 未实测 Windows 32 位、ARM64、Python 3.13 或其他 Python 发行版，也未在 Windows 上单独验证 PyPI 在线回退路径（Windows 主路径使用随包离线轮子并在 CI 中强制离线）。
- **CLAIM v7 尚未独立验收。** 本次仅完成启动、登录、演示/主页面与静态资源的冒烟；没有重跑严格独立验收，也没有做全量回归。
- **改写至 PDF 的端到端验收未通过。** 既有 `relcopy93` 独立验收中，一次实发本机改写把“改进”命中原主张校验后降级为待核提示，没有可审核提案，也没有完成真实终审或 PDF 下载；许可已耗尽，本内测未重发。
- **真实本机模型质量未保证。** 本机 Qwen 的改写、匹配仅覆盖历史合成样本和热缓存，冷启动、长 JD、其他模型和负载下表现未验证。临时 HTTPS 实例不共享 Owner 的 Ollama、API 地址或密钥。
- **终审与 PDF 仍属未尽验证路径。** 需要另行准备 Chromium 和 Noto Sans SC 字体；本内测包没有预置这些环境，也不承诺本次可直接导出中文 PDF。
- **留存、删除、归档与恢复未做全面验收。** 临时实例只适合合成资料体验，不应作为长期存储或生产服务。
- **自动找岗真实来源未验证。** JobSearch、实习僧、BOSS 等来源的许可、登录态、可用性与稳定性仍未确认；本内测不触发对外公告或真实来源授权。
- **临时入口是短时受控体验环境。** 使用开发服务器、SQLite 和临时隧道，无生产级 SLA、备份或高可用；外层 Basic 鉴权加账户登录只是基础访问控制。

## 反馈方式

请通过 Owner 招募你的私人渠道反馈，不要公开发布或联系外部测试者。反馈请附：

- 版本标识 `careerloop-m8-internal-beta.3`（内测包另附 `VERSION.txt` 中的提交 SHA）以及运行平台（例如 Windows 11 x64 / Python 3.12.x）；
- 页面路径、操作步骤、期望结果与实际结果；
- 如方便，附脱敏截图或浏览器控制台报错。

**不要附真实简历、个人资料、API Key、Cookie 或完整服务器日志。**

## 停止与清理

- 自包含内测包（Windows）：在启动终端按 `Ctrl+C`；若 cmd 提示 `Terminate batch job (Y/N)?` 输入 `Y`；删除解压目录即可清掉其中的独立数据库、密钥、虚拟环境和凭据。
- 自包含内测包（macOS / Linux）：在启动终端按 `Ctrl+C`；删除解压目录即可清掉其中的独立数据库、密钥、虚拟环境和凭据。
- 临时 HTTPS 入口：Owner 在工作区执行 `./release/beta/stop-hosted.sh`，只停止 `.private/hosted-beta/` 记录的本地 Django、Nginx 与隧道进程，原 HTTPS 地址随即失效。
