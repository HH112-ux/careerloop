# M4 岗位匹配、证据追溯与贡献追问

本阶段在主线 `e168ea70495f5050fcc4bbe6c9d90f06c3dd1447` 之后实现，当前状态为**已实现，已完成隐私过滤分层修复、Provider UTF-8 请求体传输修复与渲染表单 CSRF 定向修复，并通过独立复验、进入阶段 PR**。M4 把 M2 的手贴或自动岗位、M3 的目标简历版本与显式选用的已确认事实，绑定成一次可追溯的分析运行，并支持失效重跑与贡献追问。范围不含 M5 改写提案/审批、M6 导出或投递。

## 入口与闭环

- 导航「岗位匹配」进入 `/match/`；手贴 JD 详情与「自动找岗」当前已选且分析许可有效的岗位也提供同一入口。入口链接携带的 `job_id` 与 `jd_version_id` 会在当前账户可用岗位列表中重新校验并预选；无效、跨账户、撤权、暂停、过期或不匹配的参数安全忽略，不泄漏存在性。仅岗位/JD/简历三者齐备时才进入完整绑定与授权预览。
- 先显式选择岗位 JD 版本与目标简历版本，核对当前已选用的确认事实、来源状态与将发送的最小字段，再对当前接收方、用途、字段和版本授权并运行。
- 报告按「明确要求／硬条件」「加分项」「系统推断」分组，逐项展示 JD 原句、事实版本与来源、简历原句或未体现处、结论、理由、风险和下一步。要求类型可手动纠正，并保留模型原始分类。
- 信息不足条目生成可回答的追问；回答先成为待确认草稿，确认并选用后才进入下一次分析的绑定范围。可逐题或全部跳过，跳过不视为否认。
- 运行页面为 `/match/runs/<pk>/`，重跑端点为 `POST /match/runs/<pk>/retry/`。

## 输入绑定与契约适配

- `matching/inputs.py` 保持交接的 `Selection`、`Binding`、`MatchInputs` 与 `read_inputs` 签名和字段；`matching/samples.py`、`matching/test_inputs.py` 继续可脱离 Django 与数据库运行。
- 读取复用 M2 `workspace.discovery.jobs.get_job_snapshot` 与 `available_job_versions`，以及 M3 `facts.services.current_documents`、`get_selected_facts`。手贴和自动来源都只读取当前服务端版本，事实集合必须与当前显式选用的确认版本完全一致。
- `read_inputs` 保留服务端 `Binding`，可用于迟到结果复核。跨账户、错岗、旧版、过期、核验失效、暂停、撤权或来源许可不足统一转成 `InputUnavailable`，不返回部分内容；数据库等运行错误不被吞成空证据。
- 没有改动 M2/M3 既有模型与迁移。`matching/0001_initial` 依赖 `facts.0001_initial` 与 `workspace.0002_job_discovery`。

## 持久化与运行状态

`matching` 模型保存：

- `MatchConsent`：按账户、四项版本选择、选择哈希与授权范围记录接收方、模型、用途、字段范围、授权/撤回时间。
- `MatchRun`：保存绑定 ID、选择哈希、授权范围、接收方、Provider、Prompt 版本、状态、脱敏错误、风险、下一步与幂等请求令牌。
- `MatchItem` 与 `MatchEvidence`：保存要求分类及模型原始分类、JD 原句、结论、理由、事实版本 ID/外键、关系、简历原句与说明。
- `FollowUpQuestion` 与 `FollowUpAnswer`：保存追问、状态与回答关联的草稿事实/版本。

状态覆盖 `processing`、`succeeded`、`failed`、`invalid`、`expired`、`needs_rerun`。成功结果与条目在同一事务提交；无效或失败输出不写入条目，也不覆盖之前仍有效的运行。相同请求令牌重放返回同一运行且不再次调用模型；显式重跑创建新运行，不复活旧运行。

## 授权、最小化与 Provider 接缝

- `matching/consent.py` 的授权范围是有版本的 HMAC，绑定所有者、岗位、JD、简历、事实版本集合、原文/事实内容哈希、接收方 URL 与模型、用途和字段说明。任一项变化或撤回后，旧范围不再有效，需重新授权。
- 发送前、建连后发送字节前、收到响应后、校验前以及保存事务内都会复查输入、来源许可与授权；迟到结果被丢弃为 `needs_rerun`，不生成条目。撤回与删除分别说明，不声称追回已发送内容。
- `matching/analysis.py` 只构造最小模型载荷：岗位标题、公司、去高置信联系方式片段后的 JD 正文、目标简历正文，以及选用的已确认事实版本号、类别和文本。消息载荷不包含来源编号、原始链接、抓取/核验时间、事实位置、草稿或未选用事实；API Key 仅由 Provider 按用户配置放入发往授权接收方的鉴权头，不进入消息或错误内容。
- 外发净化（`sanitize_for_model`、`sanitize_label`，统一由 `build_model_payload` 调用）只移除高置信私密联系片段；混合行保留其余正文，仅当去除后只剩联系标签/标点或整行只是独立联系字段时丢弃该行。仅含联系方式的事实条目会跳过，JD 去净后为空则拒绝运行。具体规则：
  - 邮箱地址；`http(s)://`、`www.`、`mailto:` 链接。
  - 裸域名：常见通用 TLD（`com/cn/net/org/io/me/top/xyz/co/edu/gov`）直接移除；更广 TLD（含 `dev/app/ai/tech/site/online/blog` 等）仅在带路径/查询/片段、属于已知个人主页/代码托管域名（`github.com`、`github.io`、`gitlab.com`、`gitee.com`、`linkedin.com` 等），或紧跟主页/作品集/网站/官网/博客/链接/网址/简历/`portfolio`/`website`/`homepage`/`blog`/`profile`/`link`/`url`/`site`/`contact` 等上下文时移除。`java.io`、`System.IO`、`ASP.NET`、`VB.NET`、`ADO.NET` 与无上下文/路径的 `Dockerfile.dev`、`name.dev` 保留。
  - 社交/账号字段：GitHub/GitLab/Gitee/LinkedIn 等平台后的 `username`、`user name`、`handle`、`account`、`profile`、`id`、账号/帐号/账户/用户名/用户 ID（冒号后任意值，或无冒号的 ASCII 账号/用户名）；独立 `username:`、`用户名：`、`账号：`/`账户 ID:` 等；通用 `ID:` 仅在值为含字母/下划线的 handle 且前缀不是 `Requirement`/`Project`/`Job`/`Position`/`Student`/`Version`/`Build` 等业务或技术 ID 时移除，因此 `ID: acct-123` 移除而 `Requirement ID: 7`、`ID: 7`、`Student ID: 2024001` 保留。
  - QQ 与微信：`QQ 123456`、`QQ123456`、`QQ号：98765`、`QQ群号：123456`、`QQ群：...`、`QQ ID`/`QQ 账号`/`QQ group` 等（显式 QQ 标签后 1–12 位数字，裸 `QQ` 后数字限 5–12 位）；`微信号：`/`微信号`+ASCII 账号、`WeChat ID`/`username`/`account`/`handle` 加冒号、`微信：`、`vx：`、`wxid_` 等。`微信公众号运营`、`微信小程序`、`WeChat mini program`、`WeChat Pay`、`GitHub Actions`、`GitLab CI`、`Gitee 仓库管理` 保留。
  - 电话：中国 11 位手机（可带 `+86`、空格或连字符分组）、带区号的座机（`010-12345678`、`(010) 12345678`）、`400/800` 服务号、`+` 国际号码（7–15 位数字，允许空格/点/括号/连字符），以及电话/手机/联系电话/`mobile`/`tel`/`phone` 等标签后 5 位以上号码；带值的邮箱/身份证/住址标签字段也会移除。号码规则依赖明确的数字形态或标签上下文，不使用任意 `\d{7,}` 或长数字串规则，因此 `2026-12-30 12:30`、`2026-12-30 12:30:45`、`v1.2.3.4.5.6.7.8.9`、`2026.12.30.12345`、`1.5%`、`12:30`、`192.168.1.1:8080` 与 `项目编号 123456，开始于 2026 年` 保留。
- 页面在授权前展示的载荷预览与真实调用都直接来自同一 `build_model_payload(inputs)` 结果；被过滤字段不会出现在预览、Provider 请求或消息中。
- `matching/providers.py` 复用 BYO `ModelConfig`、加密 API Key 和 `workspace.probe.model_connection`，调用 OpenAI 兼容 `POST {base_url}/chat/completions`：请求正文以严格 UTF-8 bytes 发送，`Content-Type` 声明 `application/json; charset=utf-8`，不自动重试，不回传响应正文或密钥。HTTP 401/403、非 200、无效信封或非 UTF-8 响应、超时和网络错误均归一为脱敏错误码/说明。
- `settings.MATCH_PROVIDER_FACTORY` 与 `start_run(..., provider_factory=...)` 提供替换真实 Provider 的接缝；测试使用该接缝、本地假 Provider 或不经 `model_connection` mock 的本机 `127.0.0.1` 临时 HTTP 服务，不访问外部网络或真实模型。

## 结构化校验

模型返回值必须是严格 JSON 对象，不允许代码块、重复键、额外或缺失顶层字段；校验条目/证据/追问数量上限、字段类型、枚举、必填文本与长度。逐项检查：

- `jd_quote` 必须同时逐字存在于原始 JD 与发送文本；`resume_quote` 必须为 `null` 或逐字存在于原始简历与发送文本。
- 证据只能引用本次实际发送的已确认事实版本，同一条目不能重复引用同一事实；未选用、未确认、已删除或虚构版本被拒绝。
- `experience_not_expressed`/`gap`/`conflict_review` 等结论与证据关系、证据数量必须一致：支持类结论只能引用支持事实，缺口只能引用直接不符事实，矛盾必须引用至少两个不同事实且不得混入支持关系，信息不足必须无证据。
- 每个信息不足条目必须至少有一条追问；所有模型返回文本（`requirement`、`reason`、`explanation`、`question`、`why`、`risks`、`next_steps` 与 `jd_quote`/`resume_quote`）在数字/指标与引用校验之前先经过更严格的 `contains_private_output`：它复用外发净化的高置信模式，并额外拒绝联系字段标签，即使标签后为空、年份/短数字或普通词，例如 `电话：`、`联系电话`、`请拨打电话：联系招聘方`、`请联系电话：2026`、`邮箱：`、`Email:`、`phone number`、`GitHub username:`、`username:`、`用户名：`、`微信号：`、`加微信`、`WeChat ID:`、`QQ群号：`、`QQ ID:`、`github.com/...`、`13800000000` 与 `ID: acct-123`。此检查不因值已出现在合法输入中而跳过；命中时以 `private_output` 拒绝且不保存条目。常见技术/工作表达如 `微信公众号运营`、`手机端开发`、`电话销售`、`电话会议`、`mobile development`、`email protocol`、`Requirement ID: 7`、版本号与时间仍可保留。材料中不存在的数字/指标仍按原规则拒绝。
- 数字校验同时检查阿拉伯数字与常见中文数量/比率表达（如「九成」「三天」「两倍」），但这是文本启发式，不能替代事实语义核对。原始模型文本不落库，只有通过校验的结构化内容会保存。

## 失效、删除与重跑

读取报告时重新验证所有绑定与授权，不满足即隐藏旧报告内容并把状态持久化为对应状态：

- 岗位/来源删除、暂停、来源许可不足或分析不可用：`invalid`；岗位过期或超过核验有效期：`expired`。
- 岗位 JD 或目标简历出现新版本：`needs_rerun`。
- 事实改版、重新确认、撤回确认、取消选用、删除或集合变化：`needs_rerun` 或 `invalid`。
- 模型停用/删除、接收方或范围变化：`invalid`；用户撤回授权：`invalid`。
- 超时未完成的处理中运行会标为失败并提示重试。

失效运行不可继续读取报告、回答追问或纠正条目；重试会重新核对当前版本、来源许可与授权，输入或范围已变化时要求重新选择并授权，不静默复用旧结论。

## 贡献追问

回答保存为关联目标简历版本的手动 `Fact` 与未确认 `FactVersion`，不会进入 `get_selected_facts` 或下一次模型载荷。用户可到个人档案核对修改草稿；确认后产生新的确认事实版本，再显式选用到当前岗位与简历，旧报告立即变为 `needs_rerun`，重新授权后下一次分析才可使用。

## 验证证据（2026-12-30）

环境为 Python 3.12.15、Django 5.2.20；本机 PostgreSQL 为 16.15，未验证 PostgreSQL 17。所有材料为合成数据；模型调用通过假 Provider、mock 的 `model_connection` 或本机回环临时 HTTP 测试服务，未访问在线岗位源、真实外部模型、真实简历或真实密钥。

已在隔离虚拟环境执行并通过：

```sh
.venv/bin/python -B -m unittest matching.test_inputs
.venv/bin/python -B -m matching.samples
DB_ENGINE=sqlite .venv/bin/python manage.py check
DB_ENGINE=sqlite .venv/bin/python manage.py makemigrations --check --dry-run
DB_ENGINE=sqlite .venv/bin/python -B manage.py test matching --noinput
DB_ENGINE=sqlite .venv/bin/python manage.py test workspace.discovery facts matching matching.integration --noinput
```

- 离线输入契约 6 项通过；手贴与模拟自动岗位样本均输出预期绑定。
- SQLite 定向回归共 96 项通过（`matching` 56 项，含 50 项 M4 测试与 6 项离线契约；`matching.integration` 12 项；`facts` 7 项；`workspace.discovery` 21 项）。
- 隔离 PostgreSQL 16.15 迁移、`check`、迁移检查与同一 96 项定向测试通过；本轮未改动模型字段或迁移依赖。
- 新增本机回环 HTTP 回归不经 `model_connection` mock，直接由生产 `OpenAICompatibleProvider` 发送含中文与 emoji 的真实 JSON：断言服务端收到的字节可严格按 UTF-8 解码、`Content-Length` 与字节数一致、JSON 与预期载荷等价、`Content-Type` 带 charset、鉴权头保留、响应能成功解析；并覆盖 401、503、非 UTF-8 与无效信封错误均脱敏且不落库。
- 最终独立复验在固定快照上实际执行并全部通过：原 168 项验收探针（含按 UTF-8 bytes 契约核对的 Provider 传输断言）168/168、扩展 95 项边界探针 95/95、真实本机回环 UTF-8 探针 25/25、独立渲染表单 CSRF 探针 210/210；载荷一致性检查输出 `PREVIEW_EQ_SENT True`、`PREVIEW_HAS_BARE_GITHUB False`、`PREVIEW_HAS_EMAIL False`、`RUN succeeded`。隔离 PostgreSQL 16.15 同时验证空库迁移、`matching.0001_initial` 回退/重放与从主线 `e168ea7` 旧库升级仅应用 `matching.0001_initial` 且保留既有数据。
- 测试覆盖手贴/自动岗位、显式事实与简历绑定、逐项证据、未确认草稿拦截（包括模型尝试引用草稿）、追问确认/选用后重跑、账户隔离、改版/撤权/暂停/过期/删除/取消选用、迟到结果、保存失败、模型 401/无效信封/非法 JSON、Provider 替换接缝、幂等重放、两条入口 GET 预选及不可用参数拒绝；新增公开正反例覆盖带标签 `username`/QQ 群号/微信号/电话/裸域名、混合行保留、`private_output` 端到端拒绝且不落库不污染旧结果、预览与实际 Provider 载荷一致，以及时间戳、长版本号、`Dockerfile.dev`、`Requirement ID: 7` 与技术词保留。

## Provider UTF-8 传输修复

- 根因：`OpenAICompatibleProvider` 曾把 `json.dumps(..., ensure_ascii=False)` 的字符串直接传给 `http.client`；`http.client` 对字符串正文按 Latin-1 编码，含中文/emoji 的真实岗位、简历和事实请求会在发出字节前触发 `UnicodeEncodeError` 并被归为 `network_failed`。旧单测 mock 了 `model_connection`，未覆盖实际编码与字节长度路径。
- 修复：请求正文改为明确的 `.encode("utf-8")` bytes，并声明 `Content-Type: application/json; charset=utf-8`；鉴权头、超时、响应上限、错误脱敏与现有 Provider 接口保持不变。`matching/tests.py` 新增真实回环 HTTP 成功/失败回归（含中文和 emoji、严格 UTF-8 解码、JSON 等价与 401/503/无效响应脱敏），不再绕过传输层。
- 预览验证：移除本地预览设置中的临时 `http.client` monkeypatch 后重启服务，`/match/` 授权运行通过并生成可追溯报告，模拟端点只监听 `127.0.0.1`，未连接外部模型。

## 渲染表单 CSRF 定向修复

- 独立验收在真实表单检查中发现：`matching/templates/matching/report.html` 三处硬条件/加分项/系统推断条目的 `{% include "matching/_item.html" ... only %}` 未显式传入 `csrf_token`，`only` 截断上下文后子模板的 `{% csrf_token %}` 渲染为空，4 个 `correct_item` 保存分类表单缺少 hidden `csrfmiddlewaretoken`，真实浏览器 POST 返回 403，`MatchItem.kind` 不变。
- 修复保留 `only` 的最小上下文，在三处 include 显式传入 `csrf_token=csrf_token`；复核 M4 所有 `include ... only` 与所有状态变更 POST 表单，报告页、入口页、追问表单、重跑/重试/撤权及退出表单均在渲染 HTML 中自带 token。
- `matching/tests.py` 新增 `CsrfFormTests`：使用 `Client(enforce_csrf_checks=True)` 从实际渲染页面解析每个 POST 表单的隐藏字段、选择框与按钮，断言每个表单恰有一个非空 `csrfmiddlewaretoken`；覆盖三组共 4 个 `correct_item` 表单，以及 `run`、`retry`、`revoke`、`answer`、`skip_question`、`skip_all`、`confirm_answer`、`select_answer`。将渲染表单字段原样 POST 断言 302、分类/状态/草稿按预期更新并保留模型原始分类；无 token 或错误 token 的 POST 断言 403 且分类/状态不变。
- 隔离预览验证：重启仅监听 `127.0.0.1:8766` 的预览（隔离 SQLite、合成账户/岗位/简历/事实与仅本地回环模拟 Provider，无临时 `http.client` monkeypatch），经真实登录页取 token 后访问 `/match/runs/1/`，页面全部 14 个 POST 表单与 4 个 `correct_item` 表单均含 token；原样提交一个纠正表单返回 302，页面显示已由用户显式更正，隔离库中 `MatchItem.kind` 由 `hard` 更新为 `bonus`，`model_kind` 保留且 `corrected_at` 已设置。

## 独立验收后的定向修复

- `matching/analysis.py`：将外发净化和模型输出拒绝拆分为共享高置信模式（`contains_private_contact`）与更严格的输出策略（`contains_private_output`）；外发在混合行只替换命中片段，仅丢弃联系标签残留或独立联系字段行，并用数字/分隔符/上下文边界避免误伤时间、长点分版本、`Dockerfile.dev`、业务/技术 `ID:` 与常见技术词；输出侧在数字/指标校验前拒绝电话/邮箱/微信/QQ/username/账号标签（含无标准号码、为空或普通词值），且不再因值在合法输入中出现而放行；引用同样走严格输出检查。预览与真实发送共用 `build_model_payload`。
- `matching/views.py`：GET `/match/?job_id=<岗位>&jd_version_id=<JD版本>` 即使尚无 `resume_version_id`，也会在当前账户可用岗位列表中校验并预选该岗位/JD；三者齐备时继续调用完整 `open_selection`、范围授权与载荷预览；不可用或非法参数不预选、不泄漏存在性。
- `matching/consent.py` 与页面提示：字段范围与预览文案改为“去除高置信联系方式片段”，与实际外发逻辑一致。
- `matching/tests.py`：新增裸域名、GitHub/GitLab/Gitee 账号（含 `username` 形式）、短 QQ/QQ 群号、微信号/WeChat、电话标签与号码的过滤和输出拒绝正反例；新增 `2026-12-30 12:30`、`...12:30:45`、长点分版本、日期版本串、`Dockerfile.dev`、`Requirement ID: 7` 与技术/工作词反例；新增实际 Provider 载荷与预览一致、端到端 `private_output` 不落库且不覆盖旧结果、多条入口 GET 预选及不可用参数拒绝的回归测试。

## 未验证与已知边界

- 多轮独立验收与复验驱动了入口预选、隐私过滤分层、Provider UTF-8 传输与渲染表单 CSRF 修复；本地模拟回归、本机回环 HTTP、离线契约、渲染表单 CSRF 回归与合成断言已复跑，最终独立复验的 168/168、95/95、25/25、210/210 项探针及 SQLite/隔离 PostgreSQL 16.15 的 96 项回归通过，当前进入阶段 PR；真实来源的 AC20 完整匹配联测仍未完成；M2 的真实来源历史证据见 [07-job-discovery.md](07-job-discovery.md)，不能替代 M4 真实 Provider 验证。
- 真实外部 OpenAI 兼容模型的兼容性、中文 JD 结构化质量、语义支持和追问质量未验证；本机回环 HTTP 已覆盖 UTF-8 多字节请求/响应与错误脱敏，但不等于真实供应商协议兼容或模型质量已通过。当前校验保证结构、引用、版本、原文与数字约束，不能证明模型对语义的理解正确。
- 运行在 Web 请求内同步执行，超时/中断由状态兜底；尚未接入独立任务队列或后台 worker。
- 外发与输出过滤是面向本业务的领域高置信启发式，不是泛化 PII 引擎，且两者策略不同：外发尽量保留 JD/简历技术语义（混合行只移除命中片段，独立联系字段行才整行/整条去掉，事实仅含联系方式则跳过），输出拒绝更严格（任何模型字段命中联系字段标签即 `private_output`，即使无标准号码）。残留边界：无路径/上下文/已知主页的裸 `.dev`/`.app` 等域名可能保留（为避免 `Dockerfile.dev` 等误伤）；常见 TLD 的无上下文裸域名也可能误删技术文档域名；无冒号的英文社交标签只匹配 ASCII handle（如 `GitHub username alice`），中文 handle 仅在有冒号时移除；无 `QQ` 标签/手机形态或少于 5 位的裸号码不按电话/QQ 处理；未做真实号码分配校验；`邮箱系统开发`/`联系电话管理系统` 等复合技术词在外发中保留，但含 `联系电话`/`微信号` 等字段标签的生成文本会被更严格的输出策略拒绝；输出数字与中文指标校验同样可能误拒合法改写或漏过不含常见单位的表达。授权前应查看预览，发现误删可改留原文或调整材料后再运行。
- 页面目前允许纠正要求类型并保留模型原始分类；结论/理由的改写需通过纠正事实后重跑完成。追问草稿若在个人档案删除，报告只提示草稿已删除，不会自动复用。
- 不实现 M5 改写审批、M6 终审/PDF、M7 留存删除任务或自动投递；相关阶段仍待后续开发与验收。
