# M2 自动找岗与来源核验

本实现保留瑞典公共就业服务局的 JobSearch 样例（只处理 `VIA_JOBPOSTING` 渠道的原始公告），并复用 lvzaixian/jobflow 的实习僧与 BOSS 直聘采集脚本接入国内来源。用户可以在自动找岗里核对筛选依据，在目标岗位 JD 中回看获准快照。手贴 JD 仍可单独建档。自动检索不访问招聘系统后台或发送简历、联系方式等个人资料。是否满足 [AC20](PRD-MVP.md#6-可判定验收场景) 指定的企业官网或 ATS 来源类别仍需评审；M4 已接入统一岗位匹配流程（见 [08-matching.md](08-matching.md)），真实来源的完整 AC20 匹配联测仍待执行。

## 来源记录

2026-12-29 核查 [JobSearch 服务说明](https://data.arbetsformedlingen.se/dataservice/jobsearch/)、[API 1.37.1 及广告许可](https://jobsearch.api.jobtechdev.se/swagger.json)、[公告数据集](https://data.arbetsformedlingen.se/dataset/job-ads/)、[招聘工具的转发流程](https://data.arbetsformedlingen.se/documents/jobposting/DirectTransferredJobPostingAPIdocumentation.pdf#page=3) 与 [CC0 1.0 第 1–4 节](https://creativecommons.org/publicdomain/zero/1.0/legalcode.en)。官方将 JobSearch 标为公开、无需注册或 API Key，明确对广告采用 CC0。招聘工具通过合作方接口转发公告，该接口需要另外注册，本实现只调用公开检索端点。渠道标志取自响应，不据此认证企业或具体 ATS。

| 用途 | 本次结论与限制 |
| --- | --- |
| 搜索 | 获准调用公开的 GET /search。只传固定词表中的主题和条数，主题可省略。无需登录或用户凭据。 |
| 站外展示 | 服务说明支持在应用中展示结果，转发文档说明可通过开放接口取回并展示广告。保留来源编号、公司、标题、原始公告链接和时间。 |
| 快照 | CC0 涵盖复制和数据库再利用。仅存入选广告的纯文本、必要字段和版本，不抓链接目标、标志或单独的联系人对象。原文可能含发布方填写的联系方式，须按账户保护，不能贴到日志、仓库或问题单。 |
| 分析 | CC0 在发布方有权许可的范围内允许改编和任意目的再利用，据此开放本地筛选与读取。未取得第三方个人资料外发许可，未向模型发送真实 JD，也未验证外部 AI 分析。未来外发须另核数据范围、来源限制和用户同意。 |

CC0 没有公布的短期截止日，不代替第三方权利或隐私授权。项目将 2027-03-29（北京时间零点）设为下次复核截止点，届时默认阻断，日期并非官方许可期限。平台、用途或范围变化时提前复核。维护者可在 `workspace/discovery/source.py` 分别关闭 search、display、store、analysis。暂停或遇到访问限制时，`SourceGate.paused` 阻断整个来源。仅在复核通过后由维护者恢复。若后续条款要求清除旧副本，需单独处理库存与备份，停用本身不会删除数据。未核实生产服务费用、吞吐保障或 SLA。

## 运行与恢复

1. 按 [README](../README.md) 装依赖并迁移 PostgreSQL。启动 Web 后，在另一个使用同一虚拟环境和数据库的终端运行 `python manage.py refresh_jobs`。只需一个实例。它启动时及此后每分钟检查一次到期任务。`python manage.py refresh_jobs --once` 只检查一次，不强制提前访问。
2. 在「模型设置」启用兼容端点。打开「自动找岗」，写下意向，例如「想找 Python 工作，优先支持远程的岗位」。确认接收方、用途和范围，再点「解析意向」。只发送用户主动提交的意向文字和固定的解析指令。撤回阻断后续调用，保留本地输入，无法追回先前请求。解析失败可重试或手动填写条件。
3. 核对可编辑草稿。检索词为限定主题；城市按来源披露的工作地比较（国内去除“市”及区县后缀）；最低月薪与薪资币种（CNY/SEK）、周期（monthly/daily）一起保存，只有来源币种与周期都与条件一致时才比较数值，不换算货币，日薪不换算为月薪，币种或周期缺失、不支持或不一致时列为信息不足；出勤只取可直接定位的最低天数（同一句多个最低天数要求冲突时视为未披露）；办公方式依据来源枚举。未识别的限制须人工核对。硬条件有冲突即不符合，其余有未知即信息不足。偏好只按命中数排序。修改条件须重新确认，旧选择仍绑定原 JD 版。
4. 确认后立即尝试首轮，定时任务只刷新各账户最新条件。瑞典样例检查前 10 条；国内采集默认每源最多取 3 条详情，可用 `JOBFLOW_MAX_JOBS` 调整，不保证穷举。每 6 小时重查窗口，按账户、来源与公告编号对比内容，保存来源时间戳及批次计数。原文或来源业务字段（包括国内来源原始出勤要求 `attendance_terms` 与薪资原文）变化才新增版本；单独的时间戳变化只更新进度，仅重新解析派生筛选字段时原位更新该版本的筛选依据，不新增版本，也不使已选事实失效。来源出勤原文变化必须新增 JD 版本，旧版本元数据保持不变。离开窗口不等于下架。明确下架或超过截止日停止选用；超过 24 小时未核验，记录只能作为获准历史查看。
5. 每个来源独立认领、提交和退避。项目自限同源请求间隔至少 10 秒，租期 3 分钟。暂时失败不推进成功批次，退避从 2 分钟开始倍增至 256 分钟。可在到期后手动检查刷新。遇到验证、重定向或 403、429 等限制时暂停，不换线路或身份重试。缓存仅在仍获准且核验有效时用于筛选。暂时失败不影响其他已获准来源。

## 本地接口和迁移

- `workspace.discovery.jobs.get_job_snapshot(user, job_id, jd_version_id)` 按当前账户和具体版本读取。自动来源返回 `feed`、来源及渠道标识、CC0、标题、公司、原文、原链接、来源时间、抓取与核验时间、过期时间和核验状态。手贴返回 `manual`、用户提供／外部未核验，缺失链接及未知时间为 None。跨账户、错配、旧版、超期或缺少可用许可均抛出 Http404。该返回值不构成模型外发授权。
- `available_job_versions(user)` 限制事实选项、写入和选用读取。`permitted_job_history(user)` 可在仍获准时展示历史引用。授权失效的引用仅提示不可用，仍可取消。匹配须重查岗位版与 `get_selected_facts`，仅能消费显式选用的当前确认事实。
- 自动找岗页保存“选此岗位”前，服务端会再次检查 `allowed(source, "analysis")`；仅有 display/store 许可时可以查看岗位但不能写入选用。已保留但失去 analysis 许可的选择显示为“分析未获准，暂不可用”，不豁免 M3 的 `get_job_snapshot` / `get_selected_facts` 复查。
- `workspace.0002_job_discovery` 和 `facts.0001_initial` 分别依赖 `workspace.0001_initial`。已验证空库迁移及先有事实档案再升级，手贴岗位、两版简历和显式选用关系保留。离线验证用 `python manage.py test workspace.discovery facts`，使用合成数据，不访问在线招聘源或模型。

## 国内来源与 JobFlow 复用

国内来源直接复用 [lvzaixian/jobflow](https://github.com/lvzaixian/jobflow)（MIT，提交 `a1c6775`）的浏览器采集脚本及其 Ego 会话机制，不另写采集器，也不迁移 JobFlow 的 SQLite、投递或简历模块。来源文件、提交、原文哈希和修改说明见 `workspace/discovery/vendor/jobflow/NOTICE.md` 与同目录 `LICENSE`。

| 来源 | 脚本与状态 | 许可与用途 | 登录／验证边界 |
| --- | --- | --- | --- |
| 实习僧 `Shixiseng` | `shixiseng_collect.mjs`；真实中文关键词搜索、翻页、详情与 JD 清洗已验证 | `Owner 授权采集（平台条款待复核）`；search、display、store、analysis 至 `2027-01-29` | 搜索和详情可免登录；出现可见登录墙或验证码时暂停来源，不绕验证 |
| BOSS 直聘 `BOSS` | `boss_collect.mjs`；已用真实中文关键词搜索、详情与 JD 清洗验证（需本人 Ego Lite 登录态） | 同上 | 未登录时脚本返回 `auth_expired` 并暂停来源，需本人在同一 Ego Lite 会话登录后重试 |

- 运行依赖：Node.js 22 与 Ego Lite 命令 `ego-browser nodejs`。CareerLoop 通过 `workspace/discovery/jobflow.py` 在 `.private/work/<账户编号>/source-<任务编号>/` 的临时子目录生成私有配置、输出和检查点，调用组装后的上游脚本，再把结果映射为 `external_id`、标题、公司、JD、规范来源链接、城市、薪资原文与解析（含 `currency` 与 `salary_unit`/周期）、来源出勤原文 `attendance_terms` 与派生日数、来源发布时间、抓取时间和来源渠道。M7 起任务退出即清理临时目录，不再保存 stdout、stderr 日志。旧 `.private/jobflow-runs/` 缺少可靠的账户映射，需另行核定归属，见 [M7 清单](12-retention.md)。
- 上游逻辑仅有两处最小兼容修正：`_shared.mjs` 的 `detectRiskOrAuth` 要求风险控件位于视口内、具有实际尺寸且没有 `display:none`、`visibility:hidden` 或 `opacity:0` 祖先，避免实习僧页面上离屏休眠的腾讯验证 iframe 被误判为验证码；`boss_collect.mjs` 的详情读取要求可见节点同时有非空文本，跳过 BOSS 页面中位于公司名前的空文本 `/gongsi/` logo 链接。可见验证、登录墙、风险页和登录态检查均保持不变。
- 国内来源注册位于 `workspace/discovery/source.py`，沿用 `refresh.py` 的租约、同源限速、退避、按账户隔离、版本去重和 M4 读取接口 `get_job_snapshot`。授权记录只表示 Owner 允许本次采集，不代表已取得平台内容许可；平台条款复核前不得扩大用途或移除 `CN_REVIEW_BY` 截止检查。
- 本地模型使用 OpenAI 兼容接口时，`intent.py` 对回环地址发送 `reasoning_effort: "none"`，避免推理模型耗尽 500 token 而拿不到 JSON 草稿；仍只解析用户主动提交的意向文字。
- 离线回归覆盖映射、人民币薪资、授权边界、刷新去重、内容变更与登录／风控暂停：`python manage.py test workspace.discovery facts`。
- 2026-12-29 在国内双源完成历史实测（本轮验收修复未重采真实平台）：中文条件「数据分析 / 上海」经实习僧与 BOSS 分别取回并入库各 3 条岗位（共 6 岗 6 版），第二次真实刷新与本地重放的 `new=0`、`changed=0`，无重复岗位或版本。当前脚本未从 BOSS 详情页提取发布时间，`published` 留空；页面仍保留可见登录与验证边界。
- 尚未验证：平台条款与长期留存许可、当前登录态与岗位实时状态、官网／ATS 门户采集、生产调度进程长时驻留、真实外部模型解析质量，以及真实来源的完整 AC20 匹配联测。M4 的模拟模型与合成岗位匹配验证见 [08-matching.md](08-matching.md)。

## AC20 单一 JobSearch 历史实测（基线 e40f167）

2026-12-29 在 Python 3.12.15、Django 5.2.20、PostgreSQL 16.15 的隔离库验证。本节仅覆盖单一瑞典 JobSearch 来源的历史基线 e40f167，不是国内双源验证，也不单独证明完整 AC20。该历史实现用本机模拟 OpenAI 兼容 HTTP 服务解析上例，手动增加 Göteborg 城市偏好后确认。此前两次测试中断在写入前，成功批次及自动岗位均为零。恢复后记录如下，时间为 UTC。

| 动作 | 起止 | 成功批次 | 岗位 / JD 版 | 新增 / 更新 |
| --- | --- | --- | --- | --- |
| 用户确认，首次真实检索 | 13:26:43–13:26:49 | 1 | 6 / 6 | 6 / 0 |
| APScheduler 触发真实刷新 | 13:27:01–13:27:08 | 2 | 6 / 6 | 0 / 0 |
| 本地重放第二批响应 | 13:27:20 | 3 | 6 / 6 | 0 / 0 |

验证时仅将批次周期缩至 12 秒，保持同源限速，调度器事件为 EVENT_JOB_EXECUTED，重放没有第三次外部请求。两次请求均为 `GET https://jobsearch.api.jobtechdev.se/search?q=python&limit=10`，应用只指定 Accept 为 application/json，无请求正文、账户、简历或经历。两次均 HTTP 200。6 条在未设硬条件时均进入符合组。对照响应逐条检查编号、标题、公司、链接、发布时间和原文完全一致，核验时间不早于抓取时间。

| 公告编号 | 来源发布时间（原值） | 本版抓取 / 核验（UTC） | 正文字符数 | UTF-8 SHA-256 前 16 位 |
| --- | --- | --- | --- | --- |
| [31809946](https://arbetsformedlingen.se/platsbanken/annonser/31809946) | 2026-12-03T11:24:44 | 13:26:49.590169 / 13:26:49.590711 | 3758 | 2c8cf0cc79dc2dc3 |
| [31817904](https://arbetsformedlingen.se/platsbanken/annonser/31817904) | 2026-12-04T17:07:38 | 13:26:49.585445 / 13:26:49.585895 | 1790 | 3bdfe87e3cfdb418 |
| [31838463](https://arbetsformedlingen.se/platsbanken/annonser/31838463) | 2026-12-10T16:30:18 | 13:26:49.588006 / 13:26:49.588324 | 1945 | 0c1e700eea31a730 |
| [31841965](https://arbetsformedlingen.se/platsbanken/annonser/31841965) | 2026-12-11T13:02:25 | 13:26:49.582899 / 13:26:49.583336 | 4341 | f9f79c00fae4c2b7 |
| [31857473](https://arbetsformedlingen.se/platsbanken/annonser/31857473) | 2026-12-16T08:33:54 | 13:26:49.592515 / 13:26:49.592815 | 2227 | 60591bd981a761a5 |
| [31861639](https://arbetsformedlingen.se/platsbanken/annonser/31861639) | 2026-12-16T16:05:16 | 13:26:49.577947 / 13:26:49.580204 | 5020 | 7372f8cd289209a9 |

公告会变化或下架，表中为当次观察。本节记录单一 JobSearch 历史实测；国内实习僧/BOSS 双源历史实测见上文“国内来源与 JobFlow 复用”一节（6 岗 6 版，第二次刷新与本地重放 `new=0`、`changed=0`），两者不要混同。当前交付基线 8b4425f 的修复包未重采真实平台，仅用隔离 PostgreSQL 离线回归与原失败探针复验。未验证 PostgreSQL 17、真实模型解析质量、长时间驻留调度、官网/ATS 门户、真实外部模型分析和真实来源的完整 AC20 匹配链路；M4 已用模拟模型和合成岗位完成本地匹配、失效重跑与追问验证，见 [08-matching.md](08-matching.md)。

## 后续来源对接点

后续新增来源仍需单独评审并按其条款注册。

- 在 `workspace/discovery/source.py` 的 `SOURCES` 中用稳定来源名注册 `Policy(purposes, review_by, search)`。先取得 search、display、store、analysis 各用途的书面依据，再按实际范围启用。当前样例的 CC0 标注和 24 小时缓存规则不能直接沿用到其他来源，新增来源时须同步调整 `jobs.py`、结果卡和详情的许可标注与缓存期限。
- 瑞典 `source.search(topic)` 只接收 `TOPICS` 白名单主题，国内来源经 JobFlow 适配接收 `CN_SUPPORTED` 主题与城市。`source.posting` 与 `jobflow.map_record` 在 metadata 中显式保存 `currency`（CNY/SEK）和 `salary_unit`（monthly/daily/unknown），意向条件保存 `salary_currency` 和 `salary_period`；`jobs.evaluate` 仅在币种与周期都一致时比较月薪数值，不做跨币种换算，缺失或不支持时按信息不足处理，不能把人民币与瑞典克朗直接比较。
- 适配器返回条目列表，每项含 `external_id`、`expires_at` 和 `version`（title、company、link、text、metadata）。metadata 中记录 published、timestamp、channel、currency、salary_unit、attendance_terms 和明确披露的条件。下架用 `external_id` 与 `removed=True`。访问受限抛 `Restricted`，临时错误抛异常，确实无结果才返回空列表。
- `refresh.claim/finish` 按来源限速、检查许可并保护批次写入。`ingest` 用账户、来源和外部编号去重，`same_snapshot` 仅按原始正文和来源业务字段（含 `attendance_terms`）判定版本变化，忽略时间戳和重新解析的派生筛选字段；真实来源原文变化必须新增版本。不要将不同来源的同名岗位合并。模型授权另由 `intent.authorize` 复查，禁止转传给招聘源。
