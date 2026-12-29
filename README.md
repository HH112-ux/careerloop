# CareerLoop

CareerLoop 是面向已有简历初稿的实习与全职求职者的开源 AI 求职与职业成长助手，以**真实经历约束生成内容、逐条人工审核、用户自配大模型**为设计原则。

## 核心特性与原则

- **自配大模型（BYO）**。可配置自有 API 或本地模型，统一接入 OpenAI 兼容接口。M1 已支持账户内配置和连接测试。
- **真实经历是改写依据**。计划让每条建议引用用户确认的经历或事实。材料不足时向用户追问，禁止补造职责、成果或数字。
- **人工审核绑定具体版本**。计划逐条审核，并把审批绑定到具体简历正文、岗位描述和引用事实的版本。依赖变更后，相关审批失效，需重新审核才能导出。
- **按账户隔离个人数据**。简历、岗位与模型设置仅本人可访问。解析意向与档案时，发送前须核对接收方、用途和字段范围，并取得用户授权。
- **从求职意向找岗位**。J1 用自配模型把自然语言意向解析为可确认的硬条件和偏好，无需手填 JSON。当前保留瑞典 JobSearch 样例，并通过 JobFlow 适配国内实习僧、BOSS 直聘：实习僧可直接检索，BOSS 需本人在 Ego Lite 登录后检索，遇到登录墙或验证会暂停该来源。支持定时刷新和本地筛选，简历匹配待 M4 联测。已有目标岗位时可直接手贴 JD。

## 当前进度与路线图

下表使用工程阶段 M1–M8。PRD 的模块 M1–M6 用于归类功能需求。阶段与需求的映射、开发契约、依赖和验收见[开发路线图](docs/06-development-roadmap.md)。

| 阶段 | 状态 | 交付范围 |
| --- | --- | --- |
| M1 | 已完成 | 本地账户、BYO 模型配置及连接测试、简历 PDF 导入或文本录入、简历初稿版本、手贴 JD 和岗位版本 |
| M2 | 基础版待审 | [瑞典 JobSearch 样例、国内 JobFlow 适配、增量刷新和入库证据](docs/07-job-discovery.md) |
| M3 | 已接入 | 事实档案、独立经历库、原文与事实版本核对 |
| M4 | 待 M2 与 M3 汇合 | 把选定 JD 版本与简历及已确认事实匹配，补充贡献追问 |
| M5 | 规划 | 受事实约束的改写、逐项审核、变更后的审批失效 |
| M6 | 规划 | 按岗版本中心、终审与同版中文 PDF 导出 |
| M7 | 规划 | 留存、提醒、删除传播及恢复验证 |
| M8 | 待验收 | 汇总 AC01–AC20，验证生产部署并提交发布决策 |

## 技术栈与架构

Python 3.12、Django 5.2 LTS、Django 模板与原生 JavaScript、PostgreSQL 17（psycopg 3）。M1 使用 `pypdf` 和 `pdfplumber` 预检和提取 PDF 文本。中文 PDF 导出计划使用 Chromium。

实线表示当前工作台路径，虚线表示规划路径。

```mermaid
flowchart LR
    User["求职者"] --> Web["Django Web · 模板与原生 JS"]
    Web --> DB[("PostgreSQL 17 · 账户与版本")]
    Web --> Import["pypdf / pdfplumber · PDF 预检与提取"]
    Web --> Files["私有文件存储 · 简历原稿"]
    Web --> BYO["OpenAI 兼容接口 · 连接测试及授权解析"]
    BYO --> Model["用户自有 API 或本地模型"]
    Web --> Manual["J2 手贴 JD"]
    Manual --> DB
    Web --> Intent["J1 自然语言意向与确认"]
    Intent --> BYO
    Intent --> Refresh["APScheduler · 定时增量"]
    Refresh --> Sources["瑞典 JobSearch · 国内实习僧 / BOSS"]
    Sources --> DB
    DB --> Filter["三态筛选"]
    Filter -.-> Review
    Web -.-> Review["计划 · 事实匹配与版本审核"]
    Review -.-> Export["计划 · Chromium 中文 PDF 导出"]
    Export -.-> User
```

## 本地快速开始

### 1. 获取代码并安装依赖

新环境需准备 Python 3.12 和已启动的 PostgreSQL 17。先克隆项目，再在项目根目录执行以下命令。已有虚拟环境和本地配置的工作区可直接进入第 3 步。

```sh
git clone https://github.com/HH112-ux/careerloop.git
cd careerloop
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

也可用 `uv venv --python 3.12` 创建虚拟环境，激活后用 `uv pip install -r requirements.txt` 安装依赖。

### 2. 配置数据库

默认用当前系统用户连接本机 PostgreSQL。在 PostgreSQL 已启动且当前用户具备建库权限时，执行 `createdb careerloop`。使用现有数据库时，在 `.env` 中按实际情况填写 `DB_NAME`、`DB_HOST`、`DB_PORT`、`DB_USER`、`DB_PASSWORD`。

本机暂无 PostgreSQL 时，可在 `.env` 中将 `DB_ENGINE` 设为 `sqlite` 做单机体验。切换数据库后需重新迁移，原有数据保留在原数据库中。

### 3. 迁移、检查并启动

```sh
source .venv/bin/activate
python manage.py migrate
python manage.py check
python manage.py runserver 127.0.0.1:8000
```

打开 [本地工作台](http://127.0.0.1:8000/)，选择「注册新账户」。开发服务器仅供本机体验，按 Ctrl+C 停止。

### 4. 体验 M1

1. 注册后自动登录。退出后可用用户名和密码重新登录。
2. 在「模型设置」填写含版本路径的 Base URL、实际模型名称和可选 API Key。例如，本机 Ollama 的 Base URL 可填 `http://127.0.0.1:11434/v1`。也可使用 LM Studio、vLLM 或公网 HTTPS 服务。支持回环地址和公网服务，局域网私有地址受限。
3. 「保存并测试连接」先保存配置，再向 `POST {base_url}/chat/completions` 发送固定的 `Hi` 和 `max_tokens=1`。测试可能计费，关闭启用开关后仍可手动测试。可跳过模型配置，直接体验简历导入和岗位建档。
4. 在「简历初稿」导入非加密文本 PDF（扩展名 `.pdf`、MIME 类型 `application/pdf`，最多 5 MiB 即 5,242,880 字节、最多 5 页，均含边界），或粘贴「使用 SQL 完成校园社团活动数据统计。」。下载原 PDF 对照，通过「修正初稿」保存第 2 版，再切回第 1 版查看原文。扫描件、解析失败或疑似乱码会在保存前被拒绝，可改用粘贴文本。多栏顺序或字体映射需人工核对。
5. 在「目标岗位 JD」新建虚构的「星河公司 / 数据分析实习生」，粘贴「要求 SQL，每周至少四天。」，链接可空。查看「用户提供／外部未核验」标识。编辑后可回看第 1 版，删除前会确认整个岗位及其所有版本。
6. 在另一浏览器会话注册第二个账户，核对记录列表、模型设置和原稿下载权限。直接访问他人的记录会返回 404。

### 5. 体验自动找岗与事实档案

1. 在「自动找岗」输入「想找 Python 工作，优先支持远程的岗位」，核对接收方并授权解析。也可直接填写筛选条件。确认后尝试首轮检索，点击岗位查看来源、公告和历史版本。
2. 在同一环境和数据库的另一终端运行 `python manage.py refresh_jobs`，每分钟检查当前条件的到期任务。按 Ctrl+C 停止。详见[运行步骤、许可和证据](docs/07-job-discovery.md)。
3. 在「个人档案」选择原稿，提取或手动补充，核对后确认，再为明确的简历和岗位版本选用。受限或过期的来源不能继续选用。

## 安全与隐私

- 会话和业务数据保存在所选数据库。原 PDF 以随机文件名保存在本机私有存储中，仅在通过本人身份验证后可下载。部署静态资源时应仅发布静态资源目录。
- 首次启动时，应用为 Django 和凭据加密生成独立的本地密钥文件。也可分别通过 `DJANGO_SECRET_KEY` 和 `MODEL_ENCRYPTION_KEY` 提供，后者须为有效的 Fernet 密钥。请妥善分开保存备份，丢失加密密钥后需重新填写 API Key。
- API Key 加密入库，页面隐藏原值。留空可沿用已存密钥，勾选清除可删除。更换接口时需重新填写或清除密钥。连接测试仅发送固定短消息，测试结果隐藏服务错误正文。
- J1 仅向岗位来源发送必要搜索条件，禁止传送简历、经历或联系方式。复用登录态须同时获得用户明确授权和平台许可。遇到验证、访问限制或许可失效时暂停该来源并提示。
- 本地体验和问题复现请使用合成材料。提交代码及问题报告时，请勿附上真实简历、个人数据、凭据或本地配置文件。

## 文档

- [文档索引](docs/README.md)
- [01 岗位来源与按事实改写的可行性](docs/01-feasibility-job-source-and-ai.md)
- [02 PDF 导入与导出的可行性](docs/02-feasibility-pdf.md)
- [03 版本、审批与留存的可行性](docs/03-feasibility-version-and-retention.md)
- [04 技术栈候选对比](docs/04-tech-stack-comparison.md)
- [05 首版技术选型与架构](docs/05-tech-stack-and-architecture.md)
- [06 开发路线图与阶段验收](docs/06-development-roadmap.md)
- [MVP 产品需求与验收场景](docs/PRD-MVP.md)

## 贡献与许可

欢迎通过 GitHub Issues 提交问题和建议，或发送 Pull Request。开发和提交约定见[贡献指南](CONTRIBUTING.md)。

项目采用 [MIT 协议](LICENSE)。
