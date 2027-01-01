# CareerLoop

**开源、可自托管的 AI 求职与职业成长工作台：让每一句简历都有事实出处，由你逐项审核，并把审批绑定到具体版本。**

[![阶段：M8 内测预发布](https://img.shields.io/badge/Stage-M8%20Internal%20Beta-111111)][beta-release]
[![状态：非正式发布](https://img.shields.io/badge/Status-Not%20Production-555555)](#当前状态)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![BYO LLM](https://img.shields.io/badge/LLM-BYO%20OpenAI%20Compatible-111111)](docs/USAGE.md#4-配置模型byo)

**直达：** [M8 内测预发布][beta-release] · [完整使用教程](docs/USAGE.md) · [快速开始](#快速开始) · 启动实例后访问 `/demo/` 体验无需登录的合成演示

> **当前是内测预发布，不是正式发布，也不是生产就绪版本。** 演示与内测包只应使用合成资料；不要录入真实简历、联系方式、生产密钥或私人文件。

![CareerLoop 真实工作区（隔离内测实例与合成数据）](docs/assets/readme/01-workspace-dashboard.png)

## CareerLoop 是什么

CareerLoop 面向**已有简历初稿、正在寻找实习或全职工作的求职者**。它帮助回答三个问题：这份 JD 明确要什么？我真实做过的哪些事能证明？简历里哪句话值得改，依据是什么？

- **以真实经历事实为约束**：只把用户核对、确认并显式选用的具体事实版本作为证据，逐项回看 JD 原句、事实原文与简历原句；未确认草稿不会被当作依据，缺口就显示为缺口，不补造职责、成果或数字。
- **由用户自配 OpenAI 兼容 API 或本地模型（BYO）**：统一接入云端 OpenAI 兼容端点，或本机 Ollama 等本地 OpenAI 兼容服务；项目不提供共享额度，模型权重、API Key、费用与服务可用性由用户自行负责。
- **可自托管，账户隔离**：账户、简历、岗位、事实、匹配报告、改写草稿与审批按用户隔离；数据保存在你选择的数据库与私有目录，模型端点由你在页面中配置。
- **人工逐项审核，审批绑定具体版本**：新增、改写、删除与排序都只是待审提案；可接受、编辑后接受、拒绝或撤销。审批绑定正文与顺序、关联 JD 和引用事实版本，相关版本或内容变化后旧审批失效。
- **自动找岗可选，手贴 JD 也能走完整流程**：保留瑞典 JobSearch 样例并适配 JobFlow 的实习僧与 BOSS 直聘；来源受限时可随时改用手贴岗位，不绕过平台限制。

CareerLoop **不自动投递、不联系招聘方、不编造经历、不绕过访问限制，也不预测录取概率**。

## 当前状态

项目已推进到 **M8 内测阶段**。`main` 已合入 **M1–M7 主体和 Basecoat 前端**；M8 通过独立候选分支 `HH112-ux/careerloop-beta` 提供预发布包，**尚未合并到 `main`**，也未发布正式版。

| 范围 | 当前状态 |
| --- | --- |
| M1 账户、BYO 模型设置与连接测试、简历 PDF/文本导入、手贴 JD 与版本 | 已合入 `main` |
| M2 自动找岗基础版：JobSearch 样例与 JobFlow 实习僧/BOSS 适配 | 已合入 `main`；真实来源许可、实时性与生产同源调度仍待验证 |
| M3 事实档案、经历版本、确认与按岗显式选用 | 已合入 `main` |
| M4 岗位匹配、逐条证据、失效重跑与贡献追问 | 已合入 `main`；使用合成材料、本地模拟/回环验证，真实外部模型与来源 AC20 待验 |
| M5 受事实约束的按岗改写、逐条审核与撤销 | 已合入 `main`；本地模拟与定向验证，真实模型语义质量待验 |
| M6 按岗版本中心、终审、版本绑定与中文 PDF 导出 | 已合入 `main`；真实浏览器/PDF 定向验证，正式环境仍需准备依赖 |
| M7 90 天留存、7 天/1 天提醒、删除传播、账户注销与隔离恢复 | 主体与 `/privacy/` 已合入 `main`；生产备份恢复与整体验收待完成 |
| Basecoat 1.5.2（Vega）统一六步工作台 | 已合入 `main`，连接真实 M1–M6 与合成 `/demo/`；定向验证，不是全站全量回归 |
| M8 Internal Beta 候选 | 预发布 `m8-internal-beta.3`：隔离启动、合成账号与跨平台内测包（macOS arm64 离线；Windows x64 原生 cmd/PowerShell），未合并 `main` |

### 内测边界（请先读）

- **真实本机模型“匹配/改写 → 终审 → PDF”的端到端验收尚未通过。** 历史候选中，一次真实本机改写因主张词校验被降级为待核对提示，没有形成可审核提案，也未完成真实终审或 PDF；CLAIM v7 尚未独立验收，本次内测只完成启动、登录、主页面与静态资源冒烟，没有重跑严格独立验收或全量回归；冷启动、长 JD、其他模型及真实本机模型质量均未验证。内测包不包含模型权重或任何密钥。
- **真实自动找岗的同源长期调度与完整 AC20 尚未验证。** 现有记录是历史来源实测；平台条款、当前登录态、岗位实时状态、官网/ATS 来源和生产队列仍未确认。内测包不会自动触发真实外部公告或来源授权。
- **真实中文 PDF 导出依赖尚未随内测包验证。** M6 导出需要固定版本 Chromium `141.0.7390.37` 与预处理 Noto Sans SC 字体；包内不下载 Playwright 浏览器二进制，内测 Web 页面无需额外 Chromium，也未预置字库，不承诺开箱即可导出。`/demo/` 的导出只是浏览器打印预览。
- **生产备份恢复未接入或验证。** M7 只完成本地隔离归档/恢复演练及定向验证；生产环境备份、删除时限证明、长时并发、PostgreSQL 17 与完整 AC01–AC20 均待验收。
- 当前验证以 SQLite、隔离 PostgreSQL 16.15、模拟 Provider、本机回环与合成资料为主，另有 macOS arm64 正式内测包离线启动与 Windows x64 CI 对正式 ZIP 的离线冒烟；不构成生产 SLA、安全加固或全量回归承诺。

详见[内测说明（预发布）][beta-release]、[M6 终审与 PDF](docs/10-final-review.md)、[M7 留存与恢复](docs/12-retention.md)与[完整使用教程](docs/USAGE.md)。

## 快速开始

提供两种上手方式。**只想先看完整界面**：启动实例后打开 `/demo/`，无需登录、模型或真实数据，所有操作只保存在当前浏览器会话中。

### 方式 A：内测包快速开始

从 [GitHub 预发布][beta-release] 下载压缩包和校验文件。

**请只使用 `m8-internal-beta.3`：** 旧候选 `m8-internal-beta.2` 的正式 Windows ZIP 离线依赖缺少 `tzdata`，已停止使用并保留为失败记录，详见[预发布说明][beta-release]。

**前提条件**

- **macOS arm64**：CPython 3.12 可使用包内 `wheelhouse/macos-arm64-cp312/` 离线安装依赖，属于已纳入内测验证的路径。
- **Windows 10/11 x64**：官方 CPython 3.12 x64（`py -3.12 --version` 应显示 `Python 3.12.x`），可直接运行原生 `start-beta.cmd` 或 `start-beta.ps1`，无需 WSL，匹配包内 `wheelhouse/windows-x64-cp312/`。
- **其他平台（如 Linux、非 arm64 macOS）**：可使用 Python 3.12 或更高版本与同一 `./start-beta.sh`；没有匹配的离线 wheel 时会回退到 PyPI 在线安装 [`requirements.txt`](requirements.txt)（如版本不匹配或离线安装失败也会回退）。这些回退路径未纳入本包离线验证。
- 不需要预先安装 PostgreSQL；内测包使用解压目录内独立的 SQLite 与 `.private/`。

**macOS / Linux**

```sh
tar -xzf careerloop-m8-internal-beta.3.tar.gz
cd careerloop-m8-internal-beta.3
./start-beta.sh
```

下载 `.zip` 时改用 `unzip careerloop-m8-internal-beta.3.zip`，其余相同。

**Windows**

在 PowerShell 中解压 ZIP 并启动：

```powershell
Expand-Archive -LiteralPath .\careerloop-m8-internal-beta.3.zip -DestinationPath .
Set-Location .\careerloop-m8-internal-beta.3
.\start-beta.cmd
```

使用 cmd.exe 时，在资源管理器解压 ZIP、进入 `careerloop-m8-internal-beta.3` 文件夹后执行 `start-beta.cmd`；也可在 PowerShell 中直接运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\start-beta.ps1`。32 位、ARM64 Python 或非 3.12 版本不匹配内置 Windows 轮子，请使用官方 CPython 3.12 x64。

首次运行脚本会创建独立 `.venv/`、迁移解压目录内的 SQLite、写入合成账号，并自动从 `18901`–`18940` 选空闲端口。终端会打印：

- 本机地址，例如 `http://127.0.0.1:18901/`；
- 演示入口 `/demo/`；
- 合成账号 `beta.tester` 与首次启动随机生成的密码；
- 凭据文件位置 `.private/beta-credentials.txt`（Unix 权限 600）。

在启动终端按 `Ctrl+C` 停止；Windows cmd 若询问 `Terminate batch job (Y/N)?`，输入 `Y` 回车。如需彻底清理这个独立实例，删除解压目录即可（会一并删除其中的数据库、凭据与密钥）。包内**不包含模型权重或 API Key**；需要真实模型调用时，自行安装并启动模型，再在登录后的“模型与授权”页面配置。内测包只读写解压目录的 `.venv/` 与 `.private/`，不影响现有工作区或数据库。包内不下载 Playwright 浏览器二进制，内测 Web 页面无需额外 Chromium。Windows x64 的正式发布 ZIP 已由 GitHub Actions `windows-latest` 复测：下载并校验 SHA-256 后，分别经 `start-beta.cmd` 与 `start-beta.ps1` 在强制离线模式下完成安装、迁移、合成数据与页面冒烟；实体 Windows 10/11 桌面、其他区域设置、杀毒软件/防火墙与在线回退路径未单独实测。

完整前提、平台命令与故障处理见[使用教程 · 内测包快速开始](docs/USAGE.md#2-内测包快速开始)。

### 方式 B：从源码本地运行

需要 **Python 3.12**，以及 **PostgreSQL 17**（推荐）或用于单机开发的 SQLite。详细步骤见[使用教程 · 从源码本地运行](docs/USAGE.md#3-从源码本地运行)。

macOS / Linux：

```sh
git clone https://github.com/HH112-ux/careerloop.git
cd careerloop
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Windows PowerShell 可用 `.\.venv\Scripts\Activate.ps1` 激活虚拟环境、`Copy-Item .env.example .env` 复制环境模板。

数据库与密钥配置：

```dotenv
# PostgreSQL 17（.env.example 默认值）
DB_ENGINE=postgresql
DB_NAME=careerloop
DB_HOST=
DB_PORT=5432
DB_USER=
DB_PASSWORD=

# 或单机开发用 SQLite（数据保存在 .private/db.sqlite3）
# DB_ENGINE=sqlite

# 可选；留空时首次启动自动生成到 .private/ 下的本地密钥文件
DJANGO_SECRET_KEY=
MODEL_ENCRYPTION_KEY=
```

- **PostgreSQL 17**：启动数据库并在当前用户有建库权限时执行 `createdb careerloop`；使用其他主机/账号时调整 `.env` 中的 `DB_*`。切换数据库后需重新迁移。
- **SQLite 开发说明**：在 `.env` 将 `DB_ENGINE` 设为 `sqlite` 即可单机体验；仅用于本地开发与定向验证，不代表生产配置。
- `.env`、`.private/`、数据库与原始 PDF 不提交版本库；`MODEL_ENCRYPTION_KEY` 丢失后需重新填写已保存的 API Key。

迁移、检查并启动：

```sh
source .venv/bin/activate
python manage.py migrate
python manage.py check
python manage.py runserver 127.0.0.1:8000
```

打开 `http://127.0.0.1:8000/` 注册真实账户，或访问 `http://127.0.0.1:8000/demo/` 查看虚构演示。需要自动找岗定时刷新时，在同一环境运行 `python manage.py refresh_jobs`；需要留存清理时定期运行 `python manage.py retention all`（会真实删除到期资料，先核对数据库与私有目录）。中文 PDF 导出的 Chromium 与字库准备见[使用教程](docs/USAGE.md#613-导出中文-pdf)。

## 模型配置（BYO）

登录后在侧栏点击**模型与授权**进入“模型设置”页面（对应 OpenAI 兼容接口的 `base_url`、`api_key` 与 `model`）：

![CareerLoop 模型设置界面（隔离实例，字段为空）](docs/assets/readme/05-model-settings.png)

| 字段 | 说明 |
| --- | --- |
| 接口地址（Base URL） | 含版本路径的 OpenAI 兼容地址。本机常用 `http://127.0.0.1:11434/v1`；HTTP 只允许回环地址，云端必须使用 HTTPS，不支持凭据/查询参数/片段。 |
| 模型名称 | 填写服务实际提供的模型 ID；`qwen3:8b` 等只是占位示例，不代表项目已安装或提供该模型。 |
| API Key | 可选；本机模型通常可留空。输入后加密保存，页面不回显；留空沿用已保存密钥，更换 Base URL 时需重新输入或勾选清除。 |
| 启用模型 | 意图解析、匹配与改写需要启用配置；关闭后仍可手动测试连接。 |

**本机 Ollama 占位示例**（请先自行安装、拉取并启动模型，模型名以本机为准）：

```text
Base URL：http://127.0.0.1:11434/v1
模型：<你已下载的模型名，例如 qwen3:8b>
API Key：留空；或填写你自己的本机网关测试密钥
```

**云端 OpenAI 兼容接口占位示例**：

```text
Base URL：https://<你的服务商域名>/v1
模型：<你的账户可用模型 ID>
API Key：<你自己的测试密钥>
```

“保存并测试连接”只发送固定 `Hi` 与 `max_tokens=1`，可能产生极少量费用，不会发送简历或 JD。云 API 是否可用、支持何种模型、额度与费用取决于你的账户和服务商；**CareerLoop 不提供共享 API Key 或共享额度**。本地模型需自行准备运行环境与权重，项目不附带模型文件。更多校验与排错见[模型配置说明](docs/USAGE.md#4-配置模型byo)。

## 产品主线与界面

统一工作台将流程组织为六步：**01 放入现有简历 → 02 确认真实经历 → 03 找到并选定目标岗位 → 04 看岗位匹配与证据 → 05 审核逐条改写 → 06 终审、导出并保留版本**。核心链路可概括为：

`导入原稿 / 手贴或自动找岗 → 确认并选用事实 → 匹配证据与追问 → 改写建议逐项审核 → 版本终审 → 中文 PDF`

匹配报告逐项给出 JD 原句、事实版本、简历原句或未体现处，并区分“已体现 / 有经历但没写清 / 明确缺口 / 信息不足 / 材料矛盾待核对”；信息不足时生成可跳过的贡献追问。改写工作台只生成待审提案；编辑后接受、拒绝、撤销与重新授权都有版本和失效保护。

| 岗位匹配证据（隔离演示） | 逐项改写审核（隔离演示） |
| --- | --- |
| [![岗位匹配证据界面](docs/assets/readme/02-matching-evidence.png)](docs/assets/readme/02-matching-evidence.png) | [![逐项改写审核界面](docs/assets/readme/03-rewrite-review.png)](docs/assets/readme/03-rewrite-review.png) |

![版本终审与审批状态（隔离演示）](docs/assets/readme/04-final-export.png)

> 以上三张业务截图来自内测实例的 `/demo/` 合成演示，界面真实但没有调用真实模型或写入真实账户。演示中的“导出同版 PDF”是浏览器打印/另存为样式；真实 M6 的服务器 PDF 导出在自托管实例的“版本与终审”页面完成，并需要准备 Chromium 与字体。

按实际页面顺序的完整步骤——注册/登录、配置模型、导入简历或手贴 JD、自动找岗、确认事实、发起匹配、查看证据与能力差距、补充追问、生成改写建议、逐项人工审核、最终确认、导出中文 PDF、审批失效与错误返回——见[完整使用教程](docs/USAGE.md)。

## 自动岗位获取

- **手贴 JD**：始终可用，链接可空，标记“用户提供／外部未核验”，适合已有目标岗位时快速走完整流程。
- **JobFlow 双来源适配**：复用 MIT 许可的 JobFlow 提交 `a1c6775` 采集脚本，适配**实习僧**与 **BOSS 直聘**。运行依赖 Node.js 22 与 `ego-browser nodejs`；实习僧免登录检索，遇登录墙/验证码暂停；BOSS 需本人在同一 Ego Lite 会话登录，未登录即暂停，不绕过验证。
- **瑞典 JobSearch 样例**：只处理 `VIA_JOBPOSTING` 公开检索结果，按来源披露记录原文、链接、来源时间与核验时间，并设置许可复核截止点。
- **历史证据边界**：2026-12-29 的历史实测中，JobSearch 曾入库 6 条岗位；实习僧/BOSS 以“数据分析 / 上海”各入库 3 条（共 6 岗 6 版），第二次刷新与重放均为 `new=0 / changed=0`。这些是历史观察，不是当前实时可用性或完整 AC20 验收；平台条款与长期留存许可仍待复核，生产级同源调度尚未验证。
- **访问限制**：遇验证码、登录墙、重定向、403/429、来源暂停或权限到期时暂停对应来源；只向岗位来源发送必要搜索条件，不发送简历、经历或联系方式。不要尝试换线路、换身份或绕过平台限制。

来源规则、登录边界和恢复方式见[自动找岗与来源核验](docs/07-job-discovery.md)与[使用教程 · 自动岗位获取](docs/USAGE.md#8-自动岗位获取与调度)。

## 隐私与安全

- **自托管与用户隔离**：数据写入你选择的数据库，原稿与本地归档位于 `.private/`；不同账户的简历、岗位、事实、报告、草稿、审批和设置互相隔离，跨账户访问不返回内容。
- **模型端点由用户配置**：API Key 由你在“模型设置”填写并用本地 `MODEL_ENCRYPTION_KEY` 加密保存，日志和错误脱敏；不共享配额，不上传项目方服务器。请自行保管 `.env`、`.private/` 与备份。
- **授权先于发送**：意向解析、事实分类、岗位匹配和改写建议分别索要用途授权，页面给出接收方、用途、字段与版本范围，可撤回；资料改版、换接收方、授权变化、来源过期或删除会使依赖结果失效。外发会移除高置信联系方式片段，但这属于领域启发式，不是通用 PII 保证。
- **内测只用合成资料**：`/demo/` 是当前浏览器会话中的虚构演示；内测包使用独立 SQLite 和合成账户 `beta.tester`。不要在演示、内测或 Issue 中放入真实简历、联系电话/邮箱、证件、生产密钥、Cookie 或完整日志。
- **不自动外发**：MVP 不自动投递、不联系招聘方、不绕过平台限制，也不预测录取概率。
- **留存与删除（M7）**：每份原稿、经历和按岗版本按 90 天独立计时，主动编辑、明确复用或续留才重算；到期前 7 天与 1 天生成站内提醒。`/privacy/` 支持查看影响、确认删除与账户注销。当前仅完成本地隔离归档与恢复演练，**生产备份恢复、长期调度与生产安全加固未验证**，不提供生产 SLA。

详见[使用教程 · 隐私与安全](docs/USAGE.md#9-隐私与安全)与[M7 留存、删除与隔离恢复](docs/12-retention.md)。

## 常见问题

**模型连接失败或超时怎么办？**
检查 Base URL 是否包含正确版本路径（本机 Ollama 如 `http://127.0.0.1:11434/v1`）、模型名是否与服务一致、本地模型是否已安装并启动、云端是否使用 HTTPS、API Key 与启用状态是否正确，以及账户额度/限流。点“保存并测试连接”验证；匹配与改写不会自动重试，失败也不会覆盖旧有效内容。排错详见[常见问题](docs/USAGE.md#10-常见问题)。

**为什么终审被拦？**
通常是因为仍有未处理/待复核提案、正文段落缺少已确认并选用的事实依据、匹配报告存在待核对事实冲突、有未保存编辑，或岗位/简历/事实/授权已失效。没有提案时还必须有当前范围内“确实无需修改”的有效理由，失败、超时或空结果不能冒充。按阻断卡片返回工作台、经历档案或匹配处理后重新终审。

**为什么修改后审批失效？**
审批绑定具体版本的正文与顺序、JD 版本与哈希、引用事实版本与指纹。编辑正文、接受/撤销提案、换 JD 或简历版本、事实改版/撤回/取消选用、删除依赖、撤权或重跑匹配都会使受影响审批失效；旧审批和旧下载链接不能继续导出。重新核对并终审确认即可。

**PDF 导出依赖什么？**
真实 M6 导出需要固定 Playwright/Chromium（`python -m playwright install chromium --only-shell`，Chromium `141.0.7390.37`）与按 [M6 文档](docs/10-final-review.md#安装)准备到 `.private/review.ttf` 的 Noto Sans SC 字体；缺字或渲染校验失败不会交付文件，失败后有效审批可重试。`/demo/` 仅提供浏览器打印预览；内测包不预置也不承诺已验证真实导出。

**内测包首次启动有什么依赖？**
Python 3.12+（Windows 需 64 位 CPython 3.12 x64）、平台对应的解压与启动脚本（macOS/Linux 为 `./start-beta.sh`，Windows 为 `start-beta.cmd` / `start-beta.ps1`）、可写解压目录；若离线 wheel 不匹配则需在线安装 requirements。首次启动会创建独立 `.venv/`、SQLite 与 `.private/beta-credentials.txt`，自动选择 18901–18940 端口；不包含模型权重或 API Key，也不下载 Playwright 浏览器二进制。

**演示账号的模型怎么配？**
`/demo/` 里的模型配置只做演示与本地模拟，不发真实网络请求；它不能连接你的真实 Ollama 或云 API。要测试真实模型，请登录内测包合成账号 `beta.tester` 或自己的本地账户，在“模型与授权”中填写并测试自己的端点，全程仍只使用合成资料。

**如何反馈问题？**
请使用 [GitHub Issues](https://github.com/HH112-ux/careerloop/issues) 提交问题、复现步骤与建议。请附版本标识/提交 SHA、页面路径、操作步骤、期望与实际结果和脱敏截图；不要粘贴真实个人资料、API Key、Cookie、`.env`、`.private/` 内容或完整日志。项目不创建外部群组或其他联系方式。

## 文档导航

- [README](README.md)
- [完整使用教程](docs/USAGE.md)
- [PRD · 第一版产品需求](docs/PRD-MVP.md)
- [技术选型与架构](docs/05-tech-stack-and-architecture.md)
- [开发路线图与阶段验收](docs/06-development-roadmap.md)
- [自动岗位获取与来源核验](docs/07-job-discovery.md)
- [岗位匹配、证据追溯与贡献追问](docs/08-matching.md)
- [按岗改写与逐项审核](docs/09-rewriting-review.md)
- [终审、版本中心与中文 PDF](docs/10-final-review.md)
- [Basecoat 1.5.2 统一前端工作台](docs/11-basecoat-frontend.md)
- [留存、删除与回滚/恢复演练](docs/12-retention.md#运行和恢复演练)
- [隐私、授权与安全说明](docs/USAGE.md#9-隐私与安全)
- [文档索引](docs/README.md)
- [贡献指南](CONTRIBUTING.md)
- [MIT License](LICENSE)

<!-- 版本入口：发布新候选包时更新此链接与全文候选版本号。 -->
[beta-release]: https://github.com/HH112-ux/careerloop/releases/tag/m8-internal-beta.3
