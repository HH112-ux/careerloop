# CareerLoop 文档索引

[PRD](PRD-MVP.md) 定义范围与验收门槛。[开发路线图](06-development-roadmap.md) 说明当前进度、建议顺序及阶段之间的依赖。

首次使用请先读[完整使用教程](USAGE.md)：内测包与源码启动、模型配置、六步流程、审批失效、自动找岗、隐私与常见问题。项目当前阶段与内测边界见 [README](../README.md#当前状态)。

|文件|标题|状态|日期|核心结论|
|---|---|---|---|---|
|[USAGE.md](USAGE.md)|CareerLoop 使用教程|M8 内测公开文档|2027-01-01|从内测包或源码启动、BYO 模型配置、最小导出路线、逐页操作流程、校验提示、自动找岗、隐私与常见问题。|
|[PRD-MVP.md](PRD-MVP.md)|CareerLoop MVP 产品需求|范围确认基线及更新|2026-12-28（原版）|定义 14 项 P0，补充 J1 来源规划与真实来源验收 AC20。|
|[01-feasibility-job-source-and-ai.md](01-feasibility-job-source-and-ai.md)|岗位来源与按事实改写的可行性|历史调研稿|2026-12-29|保留早期招聘平台接口核查、合成手贴与事实约束实验。|
|[02-feasibility-pdf.md](02-feasibility-pdf.md)|PDF 可行性|历史调研稿|2026-12-29|PDF 导入、文本提取和中文导出需按边界核对。|
|[03-feasibility-version-and-retention.md](03-feasibility-version-and-retention.md)|版本与留存可行性|历史调研稿|2026-12-29|审批绑定、删除传播和备份清理需生产验证。|
|[04-tech-stack-comparison.md](04-tech-stack-comparison.md)|技术栈候选对比|完整候选对比稿|2026-12-29|比较 Django/Python 与 Node/React 两案及成本。|
|[05-tech-stack-and-architecture.md](05-tech-stack-and-architecture.md)|首版技术选型与架构|技术选型已批准；M1–M3 合入主线，M4、M5 已通过独立复验并合入主线，M6 已通过独立复验并合入主线，Basecoat 前端统一工作台已通过独立复验（定向），M7 后端本地验证|2026-12-30|沿用 Django、PostgreSQL 与 BYO 模型，描述 J1 来源适配、M4–M6 授权/匹配/改写/终审/导出边界及 Basecoat 前端基线。|
|[06-development-roadmap.md](06-development-roadmap.md)|全项目开发路线图|M4、M5 已通过独立复验并合入主线，M6 已通过独立复验并合入主线，Basecoat 前端已通过独立复验（定向），M7 后端本地验证，M8 待验收|2026-12-30|映射工程 M1–M8 与 PRD 模块，记录 M4–M6 实际实现、M7 后端与虚构演示边界、Basecoat 前端验证与剩余验收。|
|[07-job-discovery.md](07-job-discovery.md)|自动找岗与来源核验|M2 基础版已合入主线|2026-12-30|JobSearch 与国内实习僧/BOSS 的许可边界、运行方法、迁移契约、版本与币种规则及历史实测证据。|
|[08-matching.md](08-matching.md)|M4 岗位匹配、证据追溯与贡献追问|已通过独立复验并合入主线|2026-12-30|M4 入口、输入绑定、授权、严格校验、失效重跑、追问闭环、渲染表单 CSRF 回归、测试证据与未验证边界。|
|[09-rewriting-review.md](09-rewriting-review.md)|M5 事实约束的按岗改写与逐条审核|已通过独立复验并合入主线|2026-12-30|M5 入口、独立改写授权、最小载荷、四类提案与逐条审核、撤销/幂等、版本隔离、M6 审批接缝及本地模拟验证边界。|
|[10-final-review.md](10-final-review.md)|M6 按岗版本中心、终审与中文 PDF|已通过独立复验并合入主线|2026-12-30|浏览器与字体准备、前端路由、审批和交付复查、合成样本验证及剩余范围。|
|[11-basecoat-frontend.md](11-basecoat-frontend.md)|Basecoat 前端统一工作台|已通过独立复验（定向验证）|2026-12-30|Basecoat 1.5.2 Vega 唯一主组件库与 MIT/本地资源、六步主线、M1–M6 真实接线、M7 虚构演示、FIX1/FIX2 修复与验证限制。|
|[12-retention.md](12-retention.md)|M7 留存、提醒、删除与隔离恢复|后端本地定向验证|2026-12-30|删除矩阵、前端 JSON 契约、管理命令、真实文件与恢复演练及生产边界。|
