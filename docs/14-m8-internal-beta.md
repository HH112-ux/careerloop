# CareerLoop M8 内测说明（`careerloop-m8-internal-beta.4`）

**状态：内测候选，不是正式发布。** 本文面向由 Owner 邀请的内测者；请只使用合成资料，不要录入真实简历、联系方式、账号密码或生产密钥。

> **重要：请只下载 `m8-internal-beta.4`。**
>
> - `m8-internal-beta.3` 已由 beta.4 取代：其标签和资产保持原样作为历史记录，但不包含动态模型列表、服务端 `/settings/models/` 安全检查、reasoning-only 连接判定与 `max_tokens=32` 等本版修复。
> - **请勿使用 `m8-internal-beta.2`。** 其正式 Windows ZIP 离线复测缺少 Windows 条件依赖 `tzdata`，该版本已停用并保留作失败记录。
> - `m8-internal-beta.1` 仅作历史记录保留，同样不再用于内测。

## 版本与来源

- 版本标识：`careerloop-m8-internal-beta.4`，Git 标签 `m8-internal-beta.4`。
- 预发布页：<https://github.com/HH112-ux/careerloop/releases/tag/m8-internal-beta.4>。
- 分支：`HH112-ux/careerloop-beta`。本次发布提交、标签和带校验和的正式资产保存在 GitHub 预发布页；包内 `VERSION.txt` 记录版本、标签、提交 SHA 与基线。
- 来源：主线基线 `0a83c0a900b86d5f1da3809677033a13697cfeeb` + 既有内测整合（`relcopy93`、CLAIM v7、跨平台离线包）+ 动态模型发现与连接探测修复（`fa5f404` 的产品文件，不包含其 README 改动）+ beta.4 自有版本、说明与验证更新。
- 历史版本：`m8-internal-beta.1`、`m8-internal-beta.2`、`m8-internal-beta.3` 的标签与资产保持原样、不可变；beta.4 不合并 `main`，也不修改公开 `main` 文档。
- 本次版本更新范围：
  - **动态模型选择**：在“模型与授权/模型设置”页填写 Base URL 与可选 API Key 后，可点击“获取模型列表”，从 `GET {base_url}/models` 返回的模型 ID 下拉选择，也可继续手动填写模型名称。列表失败、为空或超时会给出脱敏提示，不阻止手动保存。
  - **服务端安全边界**：列表请求由同源 `POST /settings/models/` 发起并要求登录会话与 CSRF；只读取当前登录用户自己的模型配置。已保存的加密 API Key 仅在提交的接口地址与已保存地址一致时复用；更换接口地址必须重新输入对应 Key 或勾选清除，旧 Key 不会发往新地址，也不会因“获取列表”而写入或改动配置。仅允许 `https://` 与回环地址 `http://`；连接前校验解析结果并阻止远端私有/回环/组播地址，不跟随重定向，超时 12 秒，模型列表响应上限 256 KiB，最多返回 500 个模型 ID。错误响应只包含服务端固定说明与 HTTP 状态，不回传上游响应原文或密钥；目标模型 ID 中若出现当前密钥也会过滤。
  - **下拉渲染与回退**：前端使用 `textContent`/DOM 选项创建模型项，过滤控制字符与双向控制字符并限制长度，不把上游内容当作 HTML 插入；手动“模型名称”输入始终保留。重新获取失败、返回空列表或更换 Base URL 时会清空过期的下拉选项，同时保留当前手动输入。
  - **DeepSeek 连接探测修复**：`保存并测试连接` 对 `POST {base_url}/chat/completions` 发送固定的 `Hi` 与 `max_tokens=32`，规范化 Base URL 末尾斜杠；接受普通 `content`、reasoning-only 的 `reasoning_content` 以及 `tool_calls`/`function_call` 响应；401/403/400/402/404/429/5xx 均返回脱敏且可操作的排查提示。HTTPS 连接使用正确默认端口、TLS 证书校验与 SNI，并保留正确 `Host` 头。
  - **离线包延续**：保留 beta.3 的 Windows x64 CPython 3.12 离线轮子闭包（24 个 wheel，显式包含 `tzdata==2026.6`）和 macOS arm64 CPython 3.12 离线轮子路径，以及跨平台启动器、独立 `.venv`、SQLite 与合成数据。

## 进入方式

### 临时 HTTPS 入口（若 Owner 已发放）

Owner 会私下提供一次性 HTTPS 地址、入口口令和合成测试账号。入口有两层基础访问控制：

1. 浏览器先弹出 HTTP Basic 鉴权，输入 Owner 私下提供的入口口令；
2. 再使用合成测试账号登录，或打开 `/demo/` 查看无需账户登录的虚构演示。

临时入口按短时资源管理，默认按 72 小时有效期说明，具体截止时间以 Owner 的邀请通知为准。Owner 可在工作区执行 `./release/beta/stop-hosted.sh` 停止临时入口；停止后原地址失效。若临时入口因隧道配额或网络不可用，请改用下方自包含内测包。

### 自包含内测包（macOS / Linux / Windows）

请只下载以下 beta.4 资产及其校验文件：

- `careerloop-m8-internal-beta.4.tar.gz`
- `careerloop-m8-internal-beta.4.zip`
- `careerloop-m8-internal-beta.4.sha256`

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
Expand-Archive -LiteralPath .\careerloop-m8-internal-beta.4.zip -DestinationPath .
Set-Location .\careerloop-m8-internal-beta.4
.\start-beta.cmd
```

如果使用 cmd.exe：先用资源管理器解压 ZIP，进入 `careerloop-m8-internal-beta.4` 文件夹，在地址栏输入 `cmd` 回车，然后执行：

```bat
start-beta.cmd
```

在其他目录使用 cmd 时，先切换到解压目录，例如 `cd /d "<解压目录>\careerloop-m8-internal-beta.4"`，再执行 `start-beta.cmd`。如需直接验证 PowerShell 包装脚本（绕过执行策略限制）：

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
tar -xzf careerloop-m8-internal-beta.4.tar.gz
cd careerloop-m8-internal-beta.4
./start-beta.sh
```

使用 ZIP 时先解压到当前目录并进入解压目录，再执行 `./start-beta.sh`；若文件系统未保留可执行位，可改用 `sh start-beta.sh`。`start-beta.sh` 会调用跨平台 `start-beta.py`，其凭据、数据目录、端口回退和停止方式与 Windows 相同（凭据位于 `.private/beta-credentials.txt`，按 `Ctrl+C` 停止）。

## 测试账号与合成资料

- 账号：`beta.tester`。临时 HTTPS 入口的密码由 Owner 私下提供；自包含内测包首次运行自动生成随机密码，打印在终端并保存在解压目录 `.private/beta-credentials.txt`。
- 预置合成资料：虚构人物“林舟”的简历初稿；虚构公司“虚构星河”的岗位“数据分析实习生（合成）”；一条已确认并选用的合成事实“使用 SQL 完成校园社团活动数据统计。”。
- 演示入口：`/demo/` 使用虚构人物“林舟”和 A–D 岗位，状态只保存在当前浏览器会话；临时入口仍受最外层 HTTP Basic 保护。

## 建议体验步骤

1. 进入入口并登录合成账号，确认工作台显示预置简历、岗位和已确认事实；也可以先直接打开 `/demo/` 核对演示页。
2. 打开“模型与授权/模型设置”，填写兼容 OpenAI 的 Base URL 与可选 API Key，点击“获取模型列表”：
   - 列表成功时从下拉框选择实际模型；下拉框不会覆盖仍可手动编辑的“模型名称”输入。
   - 服务不提供 `/models`、返回错误或超时时，可按提示直接在“模型名称”中手动填写。
   - 已保存密钥时，只有 Base URL 不变才会复用该密钥；修改接口地址时必须重新输入新地址对应的 Key，或勾选清除已保存的密钥。
   - 点击“保存并测试连接”会发送固定的 `Hi` 与 `max_tokens=32`，可能产生少量费用；reasoning-only 响应也视为连接成功。测试响应不会回显 API Key 或上游原始错误正文。
   - 本机自包含包可连接本机服务，例如 `http://127.0.0.1:11434/v1`（模型名以实际安装为准）；云端服务请使用 `https://`。临时远端 HTTPS 实例由服务器端出站，不能访问内测者本机的 Ollama。
3. 依次打开“简历初稿”“经历档案”“目标岗位 JD”“自动找岗”“岗位匹配”“按岗改写”“版本与终审”“数据与隐私”，核对导航和页面基本样式。
4. 打开 `/demo/` 体验六步流程及异常演练；演示数据不写入真实账户。
5. 只使用合成或故意虚构的材料、合成 API Key 或本机假服务做操作；不要在内测入口填入真实服务密钥。完成后把问题和反馈交给 Owner。

## 故障排查

- **找不到 Python 3.12 或入口直接退出**：运行 `py -3.12 --version`；若仍提示找不到，重新运行 python.org 的 Python 3.12 x64 安装程序并勾选 Python Launcher / 将 Python 加入 PATH。也可用 `python -c "import struct,sys; print(sys.version, struct.calcsize('P') * 8)"` 确认显示 3.12 与 64。本内测不需要 WSL，不要用 Microsoft Store 的占位别名代替正式 Python。
- **PowerShell 拒绝运行 `start-beta.ps1`**：直接使用 `start-beta.cmd`（不受 PowerShell 执行策略限制），或执行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\start-beta.ps1`。
- **获取模型列表失败**：优先检查 Base URL 是否包含正确版本路径（例如 `https://api.deepseek.com` 或 `https://api.deepseek.com/v1`）、Key 是否有模型权限、服务是否实现 OpenAI 的 `GET /models`。列表不可用不影响在“模型名称”手动填写后保存并测试。更换 Base URL 后如提示需要密钥，请重新输入或勾选清除旧的已保存密钥；旧密钥不会被发送到新地址。HTTPS 私有局域网地址与公网明文 HTTP 地址会被拒绝。
- **离线安装失败或提示缺少 wheel**：确认 Python 为 CPython 3.12 Windows x64，且 `wheelhouse\windows-x64-cp312\` 未被删除；不要设置 `PIP_NO_INDEX=1`，除非是在做离线验证。beta.2 曾因该目录漏掉 `tzdata` 在离线环境失败，beta.3 已修复并延续到 beta.4；若下载到旧版本请改用 beta.4。在线回退需能访问 `https://pypi.org/simple/`，必要时配置 `HTTP_PROXY`/`HTTPS_PROXY`。
- **检测到不完整或来自其他系统的 `.venv`**：删除解压目录下的 `.venv` 后重新运行；这会重新安装依赖，但不会删除 `.private` 中的本地数据。不要把其他电脑或操作系统的 `.venv` 复制进内测包。
- **端口或停止问题**：默认从 `127.0.0.1:18901` 开始尝试 18901–18940；按 `Ctrl+C` 停止，cmd 询问 `Terminate batch job (Y/N)?` 时输入 `Y`。若 Windows 防火墙或杀毒软件拦截本机 Python，允许本地回环访问或换用受控目录重试。
- **验证包完整性**：使用 PowerShell `Get-FileHash .\careerloop-m8-internal-beta.4.zip -Algorithm SHA256` 与 `careerloop-m8-internal-beta.4.sha256` 中对应行比对；macOS 可用 `shasum -a 256 -c careerloop-m8-internal-beta.4.sha256`。

## 已实测与未实测范围

### 已实测（发布前定向验证与正式资产复核）

- **新增与相关回归测试**：在合成密钥与 SQLite 内存测试库下运行新增 `workspace.tests`、既有本机 Qwen 路径与连接回归测试（`matching.test_local_qwen`、`matching.test_local_wait` 等），覆盖 `/models` 当前用户隔离、POST+登录+CSRF、无 Key 请求不带 Authorization、改址不复用/不发送旧 Key、重定向不跟随、协议与私网限制、响应上限、超时脱敏、HTTPS Host/SNI 与 `max_tokens=32`/reasoning-only 解析。所有上游均由本机假 OpenAI 服务提供，未访问公网模型服务。
- **macOS arm64 正式资产**：在全新目录解压发布的 `careerloop-m8-internal-beta.4.tar.gz` 与 `.zip`，校验 SHA-256 后设置 `PIP_NO_INDEX=1` 使用包内 `macos-arm64-cp312` 轮子离线创建独立 `.venv`、迁移 SQLite、写入合成资料、启动并执行 `smoke_beta.py`，确认设置页包含“获取模型列表”控件（`data-discover-models`、`data-model-select`），并以 `Ctrl+C`/SIGINT 干净停止。另以真实 Chromium 正常表单连接本机假 OpenAI 服务，验证填写 Base URL/合成 API Key→获取列表→下拉选择→保存并测试，以及用户隔离、无 Key 请求和改址不发旧 Key。具体结果与正式资产 SHA-256 记录在 GitHub `m8-internal-beta.4` 预发布说明。
- **Windows x64 正式资产**：发布后由 GitHub Actions 工作流 `.github/workflows/beta-windows-verify.yml` 在 `windows-latest`（Windows Server x64 + Python 3.12 x64）从 `m8-internal-beta.4` 预发布下载正式 ZIP 与校验文件，核对 SHA-256、确认 `wheelhouse\windows-x64-cp312\` 含 `tzdata`，设置 `PIP_NO_INDEX=1`，分别通过 `cmd.exe` 的 `start-beta.cmd` 与 Windows PowerShell 的 `start-beta.ps1` 验证离线安装、SQLite 迁移、合成数据、凭据生成/打印、服务启动与页面/控件冒烟。运行链接与结果记录在 GitHub `m8-internal-beta.4` 预发布说明。
- **依赖闭包与包审计**：Windows wheelhouse 为 24 个 wheel（显式包含 `tzdata==2026.6`），macOS arm64 wheelhouse 为 23 个 wheel；打包脚本扫描确认发布包不含仓库 `.private/`、本地 `.venv/`、SQLite/日志/私钥文件、本机绝对路径或已知本地密钥；校验和文件覆盖 `.tar.gz` 与 `.zip`。`start-beta.cmd`/`start-beta.ps1` 为 CRLF，Python 与 shell 脚本为 LF；`VERSION.txt` 与版本/标签/提交一致。

### 未实测与限制

- **未使用 Caspian 的真实 DeepSeek API Key 实发请求**，也未向真实 DeepSeek 或其他公网模型服务发起外联；连接探测与模型列表仅由本机假 OpenAI 服务和合成密钥验证。真实服务的配额、账号权限、模型名称变化和网络环境需内测者自行用自己的配置核对。
- **未在实体 Windows 10/11 桌面人工实测**：Windows 验证运行于 GitHub Actions 的 `windows-latest` x64 Windows Server 环境，未覆盖中文/其他区域设置、实体桌面浏览器、杀毒软件或 Windows 防火墙弹窗；Windows 10/11 命令与 PowerShell 路径依据标准 CPython 3.12 x64 行为提供。未实测 Windows 32 位、ARM64、Python 3.13 或其他 Python 发行版，也未在 Windows 上单独验证 PyPI 在线回退路径。
- **HTTPS Host/SNI 与证书校验**由代码审阅和自动化测试的 socket/上下文断言验证，未连接公网真实 TLS 服务实发；模型列表或探测的 12 秒超时为连接/TLS/读写单次阻塞超时，不是覆盖慢 DNS 解析或逐字节慢速响应的硬总时限。模型列表接口也不保证所有 OpenAI 兼容服务都提供，因此界面始终保留手动填写模型名称的回退路径。
- **既有内测未尽路径**：CLAIM v7 尚未独立验收；改写至 PDF 的端到端验收未通过，Chromium 与中文字体不随包提供；真实本机模型质量、冷启动、长 JD、自动找岗真实来源、留存/删除/归档与恢复未做全面验收。本版本只适合合成资料和短时体验，不提供生产级 SLA、备份或安全加固。
- **临时入口（若使用）是短时受控体验环境**。使用开发服务器、SQLite 和临时隧道，无生产级 SLA、备份或高可用；外层 Basic 鉴权加账户登录只是基础访问控制。

## 反馈方式

请通过 Owner 招募你的私人渠道反馈，不要公开发布或联系外部测试者。反馈请附：

- 版本标识 `careerloop-m8-internal-beta.4`（内测包另附 `VERSION.txt` 中的提交 SHA）以及运行平台（例如 Windows 11 x64 / Python 3.12.x）；
- 页面路径、操作步骤、期望结果与实际结果；
- 如方便，附脱敏截图或浏览器控制台报错；
- 获取模型列表失败时，请说明错误提示与 Base URL 的域名/路径（不要发送 API Key）。

**不要附真实简历、个人资料、API Key、Cookie 或完整服务器日志。**

## 停止与清理

- 自包含内测包（Windows）：在启动终端按 `Ctrl+C`；若 cmd 提示 `Terminate batch job (Y/N)?` 输入 `Y`；删除解压目录即可清掉其中的独立数据库、密钥、虚拟环境和凭据。
- 自包含内测包（macOS / Linux）：在启动终端按 `Ctrl+C`；删除解压目录即可清掉其中的独立数据库、密钥、虚拟环境和凭据。
- 临时 HTTPS 入口：Owner 在工作区执行 `./release/beta/stop-hosted.sh`，只停止 `.private/hosted-beta/` 记录的本地 Django、Nginx 与隧道进程，原 HTTPS 地址随即失效。
