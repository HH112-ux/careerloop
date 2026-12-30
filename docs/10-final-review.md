# M6 按岗版本中心、终审与中文 PDF

基于 M5 主线 `811ee9a`，已通过独立复验并合入主线（PR #5，`c93df23`）。沿用 Django 模板、原生 JS 与 `rewriting`。本阶段不投递、不把正文交给远程 PDF 服务，也不执行 M7 删除传播和留存任务。

## 安装

在独立环境按根 README 准备数据库和依赖。以下命令下载公开工具与字体，无需提供简历或模型密钥。若已离线准备同版文件，可跳过下载。Playwright 使用环境默认的浏览器缓存，若设置 `PLAYWRIGHT_BROWSERS_PATH`，安装和运行应使用同一绝对路径。

```sh
python -m pip install -r requirements.txt
python manage.py migrate
python -m playwright install chromium --only-shell
base='https://cdn.jsdelivr.net/gh/google/fonts@2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc'
curl -fLsS "$base/OFL.txt" -o .private/OFL.txt
curl -fLsS "$base/NotoSansSC%5Bwght%5D.ttf" -o .private/NotoSansSC.ttf
python manage.py prepare_review_font .private/NotoSansSC.ttf
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test rewriting.test_final_review
```

Playwright 1.56.0 对应 Chromium Headless Shell 141.0.7390.37，版本不符或沙箱启动失败时拒绝交付。字体来源为 [Noto Sans SC](https://github.com/google/fonts/tree/2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc)，保留 [OFL 1.1](https://raw.githubusercontent.com/google/fonts/2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc/OFL.txt)。命令校验源文件 SHA-256，使用 fontTools 4.60.1 固定字重 400，去除与统一汉字共字形的部首别名，改名 CareerLoop SC，写入私有目录 `review.ttf`。浏览器、字体、样稿和数据库不入库。缺字体时真实渲染测试会跳过，不能作为 PDF 验收通过。

## 页面与前端交接

|入口|行为|
|---|---|
|`GET /rewrite/versions/` · `rewriting:versions`|从「按岗改写」进入。仅本人，按岗位分组，显示原稿、JD、版本编号、正文修订号、状态、更新时间和可用操作。|
|`GET /rewrite/versions/<pk>/` · `rewriting:final`|工作台的「核对正文与终审」。pk 是按岗草稿 ID。显示已保存全文、原稿、JD、依据、冲突及原因。失效或撤权时隐藏不可读内容。|
|同页 POST|复用模板中的 CSRF、snapshot、approval 和 body。保存用 action=save，终审用 action=confirm、confirm=yes，存在硬条件冲突时另需 acknowledge=yes。冲突或过期返回 409，成功重定向。|
|`POST /rewrite/versions/<pk>/pdf/<approval_id>/` · `rewriting:download`|仅从当前有效审批的表单提交，带 CSRF、snapshot 与正文。通过后返回私有、不可缓存的附件。失败回到终审页说明原因。GET 不下载，跨账户草稿返回 404。|

- 草稿表示仍有未满足项。待终审表示当前满足条件。已确认仅用于有效的本人终审。需复核用于旧审批失效、依据变化、授权或输入不可用。需复核时若已消除阻断，可再次终审。显示名变更不改正文或审批。
- 提案必须处理完。可选补充、资料不足不单独阻断。材料矛盾应核对后重新匹配。M4 硬要求的明确缺口和 M2 当前硬条件不符须单独确认知情。无提案时要求当前范围内最近一次成功生成明确给出无需改动的理由，失败、超时或单纯空结果均不通过。
- 保留的经历段落须能对应显式选用的当前确认事实原文。对 M3 拆分的同一来源行，只有同一来源行的全部片段均为当前确认且显式选用的事实、按来源行顺序逐字拼回且与当前段落完全相等时才采信，并把各片段版本一并写入审批；缺项、未确认、改写、漏字、调换段内顺序或无法逐字覆盖仍阻断。单独的常见章节标题、邮箱或手机行只按原稿非主张行的实际存在与次数沿用，不按标题外观免审；移动标题后仍必须重新终审，混有主张的联系方式行仍须事实依据。对已接受改写复用 M5 词法校验，对照已选版本及原段确认依据。无法定位时提示段落号。词法检查不证明语义正确，用户仍须核对全部主张。
- 有提案且已处理后，可排序、删除或按已选确认事实原文调整。新表述应回到 M5 编辑后接受。未保存编辑与已保存正文分开，保存会使审批失效。服务端仅渲染数据库中的已确认正文，提交的 body 只用于检查未保存差异或显式保存。
- 模型输出、提案、草稿块、终审预览、表单、审批哈希与 PDF 统一使用 LF 换行。CRLF 或单 CR 在这些边界只做换行规范化，不去除 NUL 或其他字符，也不忽略正文与顺序差异。旧版留下的含 CRLF 草稿若原正文、块和哈希仍自洽，在首次终审读取时规范化为 LF、重算内容/正文/顺序哈希并立即使既有审批失效；不自洽的旧数据仍阻断。确认与下载仅在换行规范化后要求提交正文逐字等于已保存正文，旧表单与旧审批链接继续被拒绝。
- 迁移 `rewriting/0003_final_review` 为 M5 审批追加终审摘要和冲突知情标记。已有 M5 审批没有摘要，无法下载。核对账户、草稿、岗位、JD、正文及顺序、报告、授权代次、生成、提案决定、冲突和所引事实版本。旧审批不能复用新审批链接。未引用事实变更只在既有终审快照仍一致且没有报告缺口或矛盾时保留该审批，失效报告不能签发新审批。
- 服务在每次读取、确认、渲染前与交付时复查。数据库中的失效状态依 M5 变更操作或下次复查写回。PostgreSQL 锁定账户和相关写入行，事务外渲染，交付前重新读取并比对同一审批。SQLite 仅供本地体验。浏览器收到文件后的本地副本不在撤销范围内。

## PDF 验证与边界

独立 Python 子进程以标准输入接收与审批绑定的同一 LF 正文，限制 45 秒，独立临时目录，关闭页面外部访问，按纯文本写入固定模板，单栏 A4 自然分页。字体缺字、渲染异常、提取文字或顺序不符、越界均不交付。pypdf 与 pdfplumber 核对非空白字符，后者另检查字符坐标。单纯渲染失败保留审批可重试。导出不套用导入的 5 MiB / 5 页限制。

### FIX1 独立定向复验已通过

使用合成材料、模拟 Provider 和固定 Chromium 141.0.7390.37。以下三例均通过真实浏览器表单完成终审并下载同版 PDF。逐例核对已保存预览、表单正文与审批正文哈希，PDF 提取的非空白文字及顺序与终审版一致。

| 修复的误拒 | 仍须拦截的情况 |
| --- | --- |
| 将原稿独立标题「项目经历」移到首行后重新终审 | 新增无依据标题，或把含经历主张的混合行当成联系方式免审 |
| 同一来源行拆分出的已选确认事实按原顺序逐字拼回，审批绑定各片段版本 | 缺少确认、漏字、改字或段内调序 |
| 直接接受含 CRLF 的多行建议，按 LF 保存、终审和导出 | 实质内容变化或行序变化后沿用旧审批 |

旧审批、旧下载链接和跨账户请求仍无法取得文件。校验失败时不交付 PDF。

### 开发验证与未覆盖范围

- 修复前在 SQLite 和隔离 PostgreSQL 16.15 上验证了空库迁移、从 M5 升级、重复终审、旧表单、账户隔离、事实与岗位变更、撤权、冲突、失败重试、缺字及超过五页的导出。双连接并发验证对应修复前版本。
- FIX1 后通过 18 项 M6 定向测试和 21 项 M5 校验、操作与审批测试。提交前在 SQLite 上复查从 M5 升级并通过全部 156 项测试，含真实 PDF 渲染。未重跑完整 PostgreSQL 套件。
- 未验证真实外部 BYO 模型、真实岗位来源的完整 AC20、PostgreSQL 17、生产资源上限或长时并发。未覆盖任意剪贴板空白、所有字库或平台。M7 留存清删和整体 AC01–AC20 验收不在本阶段范围内。
