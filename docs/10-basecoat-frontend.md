# Basecoat 前端统一工作台（CL-FE-81）

**状态：已通过独立复验（定向验证范围），2026-12-30。** 基线为已合入 M5 的 `main`（`811ee9a`）；本文记录统一工作台当前的界面基线、真实/演示边界、FIX1 与 FIX2 反馈修复及验证限制，不表示新增了 M6/M7 真实后端，也不替代各阶段原有文档。

## 1. 范围与结论

- 统一工作台采用 **Basecoat 1.5.2（Vega）** 作为唯一主组件库，取代此前原型页的 Tabler 方案；`/prototype/`、`/prototype/basecoat/`、`/prototype/tabler/` 路由已移除并返回 404。
- 保留官方黑/白语义令牌，不新增自定义调色板或绿色替换；布局遵循 8pt 节奏并以 4px 做细调，响应式使用 12/8/4 栅格（1512 桌面 12 列、820 平板 8 列、390 移动 4 列）。
- 六步主线与页面统一：`01 放入现有简历` → `02 确认真实经历` → `03 找到并选定目标岗位` → `04 看岗位匹配与证据` → `05 审核逐条改写` → `06 终审、导出并保留版本`。
- **M1–M5 真实后端接线保持真实**：真实账户下的工作台、简历、事实档案、找岗/手贴岗位、岗位匹配与按岗改写继续使用原有 Django 视图、模型、授权、CSRF 与 Provider 边界。
- **M6–M7 明确标注为虚构演示**：`/demo/` 下的终审、审批失效、同版导出内容、版本中心、留存提醒与删除只操作当前浏览器会话里的虚构状态，不调用真实模型、不写入真实简历/岗位/事实/匹配/改写/审批表，也不生成真实服务器 PDF 文件。
- FIX1 的三项反馈修复与 FIX2 的三项 390px 阻断修复均已纳入并通过回归；详细限制见第 6 节。

## 2. 设计系统与本地资源

- 本地 vendored 资源位于 `static/vendor/basecoat/`：
  - `basecoat-vega.cdn.min.css`：Basecoat 1.5.2 Vega 样式包（由 Tailwind CSS 4.3.5 构建）；
  - `all.min.js`：Basecoat 运行时与原生 JS 组件，无外部 JS 依赖；
  - `LICENSE.md`：MIT 许可证，版权归 **© 2025 Ronan Berder**；`README.md` 记录版本、来源与 SHA-256。
- `templates/base.html` 与 `templates/base_public.html` 均先加载 Basecoat CSS，再加载 `static/app.css`；Basecoat JS 与 `static/app.js` 均以 `defer` 加载。页面头部保留 “Basecoat 1.5.2 (Vega), MIT © Ronan Berder” 归属注释。
- `static/app.css` 不覆盖 Basecoat 调色板、字体、圆角或组件外观；仅补充统一 shell、12/8/4 栅格、8pt 间距、旧 M1–M5 页面兼容类名，以及跨文档 View Transitions。视觉全部解析到 Basecoat 官方令牌。
- 不引入第二组件库、外部 CDN 或额外前端框架；图标使用本地内联 SVG。

## 3. 统一六步主线与页面

- `templates/partials/task_header.html` 是六步任务头的唯一模板，真实工作区、演示工作台和 M1–M5 模块共用；步骤选中态由当前请求路由映射决定（`product/context_processors.py` 的 `_DEMO_STEP_BY_ROUTE`），同时保留各步骤的业务状态（例如 02 的 `! 需要处理`）。
- 演示模式（`/demo/`）导航与步骤链接落到对应演示页面；真实模式（登录后）导航指向真实的 M1–M5 页面。前台/登录/注册使用公开 shell，真实账户使用带权限边界的真实 shell。
- 移动端（≤640px）采用抽屉导航，步骤条与岗位列表变为横向滚动器；当前步骤和当前岗位在加载/切换后自动显露，键盘聚焦时整项及焦点环完整进入视口（FIX2 B1/B2）。
- 跨文档页面切换使用纯 CSS View Transitions：`prefers-reduced-motion: no-preference` 下旧页 110ms 淡出、新页 170ms 淡入并轻微上移；`reduce` 下完全不启动过渡，导航与选中态仍正确。

### 真实工作区（M1–M5）

- `/`：登录后显示真实工作区概览，只读取当前账户的 `Resume`、`Job`、`Fact`、`ModelConfig` 等真实数据；未登录时显示公开落地页/演示入口。
- 真实入口保持并接入统一界面：`/resumes/`、`/jobs/`、`/settings/`、`/discover/`、`/facts/`、`/match/`、`/rewrite/`、`/account/`、`/account/password/`。表单字段统一由 `workspace/formstyles.py` 添加 Basecoat 类，CSRF 字段与原有校验不变。
- 真实工作区六步中的第 6 步标注「仅演示」，链接到隔离演示；M6 终审/导出与 M7 留存/删除不在真实账户中写入模拟结果。

### 隔离演示工作台（M6–M7 仅虚构演示）

- `/demo/` 无需登录，使用虚构人物“林舟”、虚构公司/岗位与合成材料；状态保存在当前浏览器会话（`product/demo_state.py`），重置、从头开始、删除等只影响该会话。
- 演示范围覆盖六步主线：简历导入/编辑/版本、事实确认/拆分/选用、找岗意向/来源/岗位与会话 HTML、匹配报告与追问、按岗改写逐条审核、终审审批与失效、同版导出内容预览、版本中心、留存计时/续留/删除影响。
- 演示中的模型配置与“测试连接”只做字段校验与本地模拟，不发起真实网络请求；匹配、改写与审批结果全部为预置/合成逻辑，不调用真实外部模型。
- 演示导出页只提供绑定当前有效审批的只读 HTML 与浏览器打印样式（标注“演示数据 · 虚构”），不生成真实服务器 PDF；演示留存/删除/清空不接触真实账户表。测试 `product/tests.py` 已断言演示操作后真实 `Resume`、`Job`、`Fact` 计数保持为 0。

## 4. 反馈修复记录

### FIX1（独立复验通过的三项）

1. **步骤选中框跟随当前路由**：`/demo/review/a/` 等页面的灰框/选中态不再固定滞留在 02，而由 `_DEMO_STEP_BY_ROUTE` 按实际页面模块驱动；02 的 `! 需要处理` 状态保留。步骤切换采用纯 CSS 跨文档 View Transitions，`reduce` 下不启动。
2. **待处理状态强调**：`/demo/workspace/a/` 的待处理由普通灰字改为 Basecoat primary 黑底白字 badge `! 待处理`（rail 与详情头部一致），rail 头部「待处理 N」加粗；不改整行正文颜色，不引入红色。
3. **原文/建议文本明示对比**：移除 `.diff-after` 无差异语义的 3px 黑色内阴影装饰条；改为显式对照行「原文 / 当前简历内容」（浅灰底 + outline badge）与「建议文本 / 接受后替换原文」（白底 + primary badge + 500 字重）。
   - 附带修复：WebKit 390 在 `/demo/resumes/` 的 stage-head 双按钮导致 2px 横向溢出，调整为仅 discover 单行标题保持 nowrap、其余 stage-head 允许换行。

### FIX2（390px 三项阻断，独立复验通过）

1. **B1 横向滚动器键盘聚焦**：Chrome 390 下 Tab 聚焦步骤 03/05 与岗位 02/04 时曾只露出 3.1%/52.2%/32.5%，焦点环被裁切。移除岗位列表 `scroll-snap`，为滚动器补充 inline padding/`scroll-padding-inline` 与焦点环余量；`app.js` 增加 `focusin` 最小必要横向显露（正向、Shift+Tab 与 reduced-motion 均适用），只改 `scrollLeft`，不触发页面纵向滚动。
2. **B2 岗位列表当前项与详情一致**：390 下原先列表停在 `scrollLeft=0`，当前岗位与详情对应却不可见，C 状态出现“首卡符合、详情不符合”的错位。`app.js` 新增 `syncJobReveal()`，在初始加载、切换目标岗位、resize 与布局变化时把 `aria-current="true"` 的当前岗位显露到列表可视区（保留焦点环余量），首屏完整可见卡与详情同岗位；详情保持可见，业务选中、`aria-current` 与页面纵向位置不变。
3. **B3 WebKit 390 初始当前步骤灰框**：WebKit 有时在 deferred `app.js` 执行时尚未应用样式表，一次性居中计算被夹取为 0，随后不再重算，导致新会话灰框 0%/3.1% 可见。改为事件驱动显隐：立即执行 + 一帧 rAF，并在 `DOMContentLoaded`、`load`、`pageshow`、`resize`、`document.fonts.ready`、样式表 `load/error` 及 `.stepper`/`.job-list` 的 `ResizeObserver` 时重算；不使用固定定时器碰运气。`no-preference` 与 `reduce` 均稳定，View Transitions 规则不变。
   - **非阻断已知事项**：窗口 resize 时若焦点不在步骤条/岗位列表内，`resize` 重算会把横向滚动器重新对回当前步骤/当前岗位；若用户无焦点手动横滚后改变窗口大小，位置可能回到当前项。该行为不影响默认加载、键盘操作或当前项/详情一致性，记录为非阻断限制。

## 5. 验证范围（独立定向复验）

独立复验采用**定向验证范围**，不是全站/全浏览器/全量验收回归：

- 浏览器与视口：真实 Chrome 159.0.8154.113 与 Playwright WebKit 27.2，1512×858、820×1180、390×844，浅色方案。
- 覆盖页面：`/demo/review/a/`、`/demo/workspace/a/`、`/demo/discover/`，以及六步步骤链接对应的 `/demo/resumes/`、`/demo/facts/`、`/demo/discover/`、`/demo/match/a/`、`/demo/workspace/a/`、`/demo/review/a/`。
- FIX1 回归：逐一点击 6 个步骤链接核对 URL、唯一 `.is-current`/`aria-current="step"` 与灰框底色/顶线、02 状态保留；workspace 三条待处理 badge、原文/建议标签、rail 点击与键盘跳转；1512/820/390 溢出 0、axe 0、控制台错误 0；`no-preference` 与 `reduce` 下 View Transition 启停与导航正确。
- FIX2 定向：390 新会话 Chrome 与 WebKit，`no-preference` 与 `reduce`，键盘正向/反向遍历全部 6 步骤 + 5 岗位，可见比例 1 且焦点环完整；B2 的 A 状态（新会话）与 C 状态（从头开始→示例简历→示例岗位）当前卡与详情同岗位、首屏可见、`scrollY=0`、顶栏不遮挡；B3 WebKit 在 review/match/discover × 两种动效偏好下各 12 次新上下文全部当前步骤可见比例 1，并在人为延迟 `app.css` 450ms 时仍通过；Chrome 390 对照重复通过。
- 回归检查：Django `check` 无问题、`makemigrations --check --dry-run` 无迁移变化、SQLite 下 161 项 Django 测试通过；静态资源仅本地加载，无外部请求。

## 6. 限制与未验证项

- 未在真实 iOS Safari / Android 真机上测试；390px 验证使用 Playwright WebKit 桌面引擎与 Chrome，触摸滑动、惯性滚动与真实移动端地址栏变化未模拟。WebKit 在 macOS 桌面默认 Tab 跳过链接，键盘验证使用 Alt+Tab / Shift+Alt+Tab。
- 前端定向验证运行于 SQLite 预览与测试数据库，未运行 PostgreSQL 17，也不声称完成 M1–M8 全站回归或 AC01–AC20 验收；M4/M5 既有 PostgreSQL 16.15 验证记录仍见各自文档，本次前端改动未扩展该范围。
- 未调用真实外部模型或外部网络；演示中的连接测试、匹配、改写与审批均为本地模拟。真实 BYO 模型语义质量、真实岗位来源 AC20、长时队列与生产部署仍按各阶段文档待验证。
- M6 真实终审/版本中心/Chromium 中文 PDF 与 M7 真实留存/提醒/删除传播尚未实现；`/demo/` 只提供虚构演示与浏览器打印预览，不写入真实账户数据表。
- 上述 resize 无焦点手动横滚可能回到当前项为已知非阻断事项；`prefers-reduced-motion: reduce` 下不启动 View Transition，所有焦点显隐直接设置 `scrollLeft`。

## 7. 相关文件

- 界面基线：`static/vendor/basecoat/`、`static/app.css`、`static/app.js`
- 统一 shell 与演示：`product/`、`templates/base.html`、`templates/base_public.html`、`templates/partials/`
- 真实 M1–M5 接线：`config/urls.py`、`config/settings.py`、`workspace/views.py`、`workspace/formstyles.py`、`facts/views.py`、`matching/views.py`、`rewriting/` 模板与既有视图
- 测试：`product/tests.py` 及既有 M1–M5 测试
