from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, ParseConsent
from facts.services import current_versions
from workspace.discovery.jobs import freshness, visible_jobs
from workspace.models import ModelConfig, Resume, ResumeVersion

from .contracts import (
    AccountView,
    ConsentView,
    Metric,
    NextStep,
    WorkItem,
    WorkspaceProvider,
    WorkspaceSummary,
)


REAL_MODULES = [
    {"label": "账户与模型", "description": "注册、登录、BYO 模型与连接测试", "status": "真实可用"},
    {"label": "简历初稿", "description": "文本 PDF 或粘贴导入、原稿与版本", "status": "真实可用"},
    {"label": "事实档案", "description": "逐项提取、修正、确认与按岗选用", "status": "真实可用"},
    {"label": "手贴 JD", "description": "原文、版本与外部未核验标识", "status": "真实可用"},
    {"label": "找岗 · 匹配", "description": "意向条件、三态筛选、证据报告与追问", "status": "真实可用"},
    {"label": "按岗改写", "description": "岗位草稿、逐项审核与版本记录", "status": "真实可用"},
    {"label": "终审 · 导出", "description": "按岗版本中心、终审绑定与单栏中文 PDF", "status": "真实可用"},
    {"label": "留存 · 删除", "description": "90 天计时、提醒、影响说明、清理与注销", "status": "真实可用"},
]


class RealWorkspaceProvider:
    def __init__(self, user):
        self.user = user

    def summary(self) -> WorkspaceSummary:
        resumes = list(
            Resume.objects.filter(user=self.user, erased=False)
            .prefetch_related("versions")[:4]
        )
        jobs = list(
            visible_jobs(self.user)
            .prefetch_related("versions")[:4]
        )
        facts = list(current_versions(self.user).defer("fact__source__text")[:4])
        resume_count = Resume.objects.filter(user=self.user, erased=False).count()
        job_count = visible_jobs(self.user).count()
        fact_count = current_versions(self.user).count()
        confirmed_count = current_versions(self.user).filter(confirmed_at__isnull=False).count()
        config = ModelConfig.objects.filter(user=self.user).first()
        model_ready = bool(config and config.enabled and config.base_url and config.model)

        resume_items = []
        for resume in resumes:
            version = resume.versions.all().first()
            resume_items.append(
                WorkItem(
                    title=resume.title,
                    subtitle="PDF 原稿" if resume.original else "粘贴文本",
                    meta=f"第 {version.number} 版 · {resume.updated_at:%Y-%m-%d %H:%M}" if version else "尚未保存版本",
                    url=reverse("resume", args=[resume.pk]) if version else reverse("edit_resume", args=[resume.pk]),
                    status="真实数据",
                    status_tone="success",
                )
            )

        job_items = []
        for job in jobs:
            version = job.versions.all().first()
            if not version:
                continue
            job_items.append(
                WorkItem(
                    title=f"{version.title} · {version.company}",
                    subtitle=f"{job.source or '用户提供'}／{freshness(job)}",
                    meta=f"第 {version.number} 版 · {job.updated_at:%Y-%m-%d %H:%M}",
                    url=reverse("job", args=[job.pk]),
                    status="真实数据",
                    status_tone="success",
                )
            )

        fact_items = []
        for version in facts:
            source = version.fact.source
            fact_items.append(
                WorkItem(
                    title=version.text,
                    subtitle=f"{version.get_category_display()} · {version.fact.get_origin_display()}",
                    meta=(
                        f"{source.record.title} · 简历第 {source.number} 版"
                        + (f" · 第 {version.fact.line} 行" if version.fact.line else "")
                    ),
                    url=reverse("facts:detail", args=[version.fact_id]),
                    status="已确认" if version.confirmed_at else "待确认",
                    status_tone="success" if version.confirmed_at else "warning",
                )
            )

        if not resume_count:
            next_step = NextStep(
                eyebrow="下一步 · 01",
                title="导入第一份简历初稿",
                description="上传文本型 PDF 或粘贴已有初稿。原稿只读保留，后续修正会另存版本。",
                label="导入简历初稿",
                url=reverse("new_resume"),
                secondary_label="先看完整流程演示",
                secondary_url=reverse("demo_dashboard"),
            )
        elif not model_ready:
            next_step = NextStep(
                eyebrow="下一步 · 02",
                title="配置并测试你的模型",
                description="CareerLoop 使用你自己的 OpenAI 兼容接口。保存后可用固定短消息测试连接，不会发送简历或 JD。",
                label="前往模型设置",
                url=reverse("settings"),
                secondary_label="继续整理简历",
                secondary_url=reverse("facts:index"),
            )
        elif not job_count:
            next_step = NextStep(
                eyebrow="下一步 · 03",
                title="添加一个目标岗位 JD",
                description="手贴岗位名称、公司和原文，链接可空。保存后保留为“用户提供／外部未核验”。",
                label="新建目标岗位",
                url=reverse("new_job"),
                secondary_label="查看经历档案",
                secondary_url=reverse("facts:index"),
            )
        else:
            next_step = NextStep(
                eyebrow="下一步 · 04",
                title="核对事实并匹配岗位",
                description="选用已确认的事实，核对岗位和简历版本，授权后生成匹配报告。",
                label="查看经历档案",
                url=reverse("facts:index"),
                secondary_label="岗位匹配",
                secondary_url=reverse("matching:index"),
            )

        return WorkspaceSummary(
            mode="real",
            account_name=self.user.get_username(),
            headline="真实工作区",
            next_step=next_step,
            metrics=[
                Metric(str(resume_count), "简历初稿", "原稿与可回看版本"),
                Metric(str(confirmed_count), "已确认事实", f"共 {fact_count} 项当前事实"),
                Metric(str(job_count), "目标岗位", "手贴 JD 与来源快照"),
                Metric("已配置" if model_ready else "未就绪", "BYO 模型", "仅当前账户可见"),
            ],
            resumes=resume_items,
            jobs=job_items,
            facts=fact_items,
            modules=REAL_MODULES,
            boundary_note="当前页面只读取当前登录账户的真实数据。M1–M6 与 M7 留存、提醒、删除及账户注销均由真实后端提供；到期状态、删除影响与回执统一在「数据与隐私」核对和确认，不展示模拟数据或执行模拟删除。",
        )

    def account(self) -> AccountView:
        resume_count = Resume.objects.filter(user=self.user, erased=False).count()
        resume_versions = ResumeVersion.objects.filter(
            record__user=self.user, record__erased=False
        ).count()
        job_count = visible_jobs(self.user).count()
        fact_count = current_versions(self.user).count()
        config = ModelConfig.objects.filter(user=self.user).first()
        consents = (
            ParseConsent.objects.filter(source__record__user=self.user)
            .select_related("source__record")
            .order_by("-granted_at")
        )
        consent_views = []
        for consent in consents:
            lines = consent.lines if isinstance(consent.lines, list) else []
            line_text = "、".join(str(line) for line in lines[:6])
            if len(lines) > 6:
                line_text += f" 等 {len(lines)} 行"
            consent_views.append(
                ConsentView(
                    id=str(consent.pk),
                    receiver="当前 BYO 模型配置",
                    purpose="事实分类（M3）",
                    scope=f"{consent.source.record.title} · 第 {consent.source.number} 版 · 第 {line_text or '—'} 行",
                    status="有效",
                    status_tone="success",
                    granted_at=timezone.localtime(consent.granted_at).strftime("%Y-%m-%d %H:%M"),
                    manage_url=reverse("facts:source", args=[consent.source_id]),
                    action_label="前往核对或撤回",
                )
            )
        joined = timezone.localtime(self.user.date_joined).strftime("%Y-%m-%d")
        return AccountView(
            mode="real",
            account_name=self.user.get_username(),
            headline="真实账户",
            email=self.user.email or "未填写邮箱",
            joined_at=joined,
            metrics=[
                Metric(str(resume_count), "简历初稿", f"共 {resume_versions} 个版本"),
                Metric(str(fact_count), "当前事实", "仅本人可访问"),
                Metric(str(job_count), "目标岗位", "仅本人可访问"),
                Metric("已配置" if config else "未配置", "BYO 模型", "密钥加密保存"),
            ],
            consent_items=consent_views,
            model_configured=bool(config),
            model_note=(
                f"接收方 {config.base_url} · {config.model}"
                if config
                else "尚未配置模型。可随时前往模型设置填写。"
            ),
            deletion_note="自动留存、到期提醒、删除影响确认与账户注销统一在「数据与隐私」页面处理，直接读取真实留存状态与回执。",
            settings_url=reverse("settings"),
        )


class DemoWorkspaceProvider:
    def __init__(self, state):
        self.state = state

    def summary(self) -> WorkspaceSummary:
        from .demo_state import todo_items

        account = self.state["account"]
        todos = todo_items(self.state)
        progress = self.state["progress"]
        approved = sum(
            1
            for item in progress.values()
            if (item.get("approval") or {}).get("status") == "valid"
        )
        needs_review = sum(1 for item in progress.values() if item.get("status") == "needs_review")
        pending_facts = sum(1 for fact in self.state["facts"] if fact["status"] == "pending")
        pending_proposals = 0
        for item in progress.values():
            pending_proposals += sum(
                1
                for proposal in item.get("proposals", [])
                if proposal["status"] in ("pending", "needs_review")
            )
        first_todo = todos[0] if todos else None
        next_step = NextStep(
            eyebrow="推荐下一步",
            title=first_todo["title"] if first_todo else "整套 MVP 流程已完成",
            description=(
                first_todo["description"]
                if first_todo
                else "可以回到版本中心检查各岗位独立版本，或重置演示数据重新走一遍。"
            ),
            label=first_todo["action"] if first_todo else "查看版本中心",
            url=first_todo["url"] if first_todo else reverse("demo_versions"),
            secondary_label="查看版本中心",
            secondary_url=reverse("demo_versions"),
        )
        return WorkspaceSummary(
            mode="demo",
            account_name=account["name"],
            headline="全站流程演示",
            next_step=next_step,
            metrics=[
                Metric(str(len(todos)), "待办与提醒", "按当前演示状态实时计算"),
                Metric(str(pending_facts), "待确认事实", "确认后才可被引用"),
                Metric(str(pending_proposals), "待处理提案", "建议不会自动写入正文"),
                Metric(str(approved), "有效终审版本", f"{needs_review} 个版本需复核"),
            ],
            resumes=[],
            jobs=[],
            facts=[],
            modules=REAL_MODULES,
            boundary_note="演示数据全部为虚构内容，仅保存在当前浏览器会话（session）。不会写入真实简历、事实、岗位或审批表。",
        )

    def account(self) -> AccountView:
        from django.urls import reverse

        account = self.state["account"]
        consent_views = [
            ConsentView(
                id=item["id"],
                receiver=item["receiver"],
                purpose=item["purpose"],
                scope=item["fields"],
                status=item["status_label"],
                status_tone=item["status_tone"],
                granted_at=item["granted_at"],
                manage_url="",
                action_label=item["action_label"],
            )
            for item in self.state["consents"]
        ]
        return AccountView(
            mode="demo",
            account_name=account["name"],
            headline=account["headline"],
            email=account["email"],
            joined_at="2026-12-27",
            metrics=[
                Metric(str(len(self.state["resumes"])), "示例原稿", "虚构人物林舟"),
                Metric(str(len(self.state["facts"])), "经历事实", "含待确认草稿"),
                Metric(str(len(self.state["jobs"])), "演示岗位", "A / B / C / D 岗"),
                Metric("演示模式", "BYO 模型", "不发起真实网络请求"),
            ],
            consent_items=consent_views,
            model_configured=account["model"]["enabled"],
            model_note=f"{account['model']['base_url']} · {account['model']['model']}（演示端点）",
            deletion_note="账户级删除在本演示中只清除当前浏览器会话里的虚构状态，不会接触真实账户。真实账户的留存、删除与注销请在登录后的「数据与隐私」页面处理。",
            settings_url=reverse("demo_account"),
            demo_account=True,
        )
