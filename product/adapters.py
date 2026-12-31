"""Demo view adapters.

Templates render only the dictionaries returned here. When real M2/M4/M5/M6
services land, replace these builder methods (or swap the provider in views)
without rewriting the templates or interactions.
"""
from copy import deepcopy

from django.urls import reverse

from . import demo_state as ds
from .demo_fixture import DEMO_NOW
from .providers import DemoWorkspaceProvider


STATUS_LABELS = {
    "draft": "草稿",
    "pending_review": "待终审",
    "approved": "已确认",
    "needs_review": "需复核",
}
STATUS_TONES = {
    "draft": "neutral",
    "pending_review": "info",
    "approved": "success",
    "needs_review": "danger",
}
MATCH_LABELS = {
    "complete": "报告最新",
    "stale": "报告已失效",
    "not_started": "尚未分析",
    "error": "分析失败",
}
MATCH_TONES = {
    "complete": "success",
    "stale": "danger",
    "not_started": "neutral",
    "error": "danger",
}
PROPOSAL_LABELS = {
    "pending": "待处理",
    "accepted": "已接受",
    "rejected": "已拒绝",
    "needs_review": "需复核",
}
PROPOSAL_TONES = {
    "pending": "warning",
    "accepted": "success",
    "rejected": "neutral",
    "needs_review": "danger",
}
KIND_TONES = {"明确要求": "accent", "加分项": "info", "系统推断": "neutral"}


def _job_href(job_id, route="demo_workspace"):
    return reverse(route, kwargs={"job_id": job_id})


def _job_links(job_id):
    return {
        "job_url": _job_href(job_id, "demo_job"),
        "match_url": _job_href(job_id, "demo_match"),
        "workspace_url": _job_href(job_id, "demo_workspace"),
        "review_url": _job_href(job_id, "demo_review"),
        "preview_url": _job_href(job_id, "demo_preview"),
        "export_url": reverse("demo_export", kwargs={"job_id": job_id}),
        "select_url": _job_href(job_id, "demo_job_select"),
        "analyze_url": _job_href(job_id, "demo_match_analyze"),
        "approve_url": _job_href(job_id, "demo_review_approve"),
        "invalidate_url": _job_href(job_id, "demo_review_invalidate"),
        "new_version_url": _job_href(job_id, "demo_job_new_version"),
    }


def _approval_view(progress):
    approval = (progress or {}).get("approval")
    if not approval:
        return {
            "exists": False,
            "status": "none",
            "status_label": "尚未终审",
            "status_tone": "neutral",
        }
    view = deepcopy(approval)
    valid = approval.get("status") == "valid"
    view.update(
        {
            "exists": True,
            "status_label": "审批有效" if valid else "审批已失效",
            "status_tone": "success" if valid else "danger",
            "valid": valid,
        }
    )
    return view


def _status_badge(status):
    return STATUS_LABELS.get(status, status), STATUS_TONES.get(status, "neutral")


def _fact_status(fact):
    return ("已确认", "success") if fact["status"] == "confirmed" else ("待确认", "warning")


def _job_brief(state, job):
    progress = state.get("progress", {}).get(job["id"])
    match = state.get("match", {}).get(job["id"], {})
    status_label, status_tone = _status_badge(progress.get("status")) if progress else ("无按岗版本", "neutral")
    approval = _approval_view(progress)
    return {
        "id": job["id"],
        "name": job["name"],
        "title": job["title"],
        "company": job["company"],
        "status_label": status_label,
        "status_tone": status_tone,
        "approval": approval,
        "match_label": MATCH_LABELS.get(match.get("status", "not_started"), "尚未分析"),
        "match_tone": MATCH_TONES.get(match.get("status", "not_started"), "neutral"),
        "resume_title": (progress or {}).get("resume_title", ""),
        "saved_version": (progress or {}).get("saved_version", 1),
        **_job_links(job["id"]),
    }


class DemoAdapter:
    def __init__(self, state):
        self.state = state

    # -- task overview -----------------------------------------------------
    def task_overview(self, job_id=None):
        state = self.state
        resumes = [r for r in state.get("resumes", []) if not r.get("deleted")]
        facts = state.get("facts", [])
        pending_plain = [
            f for f in facts if f["status"] != "confirmed" and not f.get("conflict_with")
        ]
        pending_conflict = [
            f for f in facts if f["status"] != "confirmed" and f.get("conflict_with")
        ]
        confirmed_facts = [f for f in facts if f["status"] == "confirmed"]
        jobs = [j for j in state.get("jobs", []) if not j.get("deleted")]
        jid = job_id or state.get("selected_job")
        job = ds.job_by_id(state, jid) if jid else None
        jid = job["id"] if job else None
        selected = bool(job and state.get("selected_job") == job["id"])
        progress = state.get("progress", {}).get(jid) if jid else None
        match = state.get("match", {}).get(jid, {}) if jid else {}
        match_status = match.get("status", "not_started") if jid else "not_started"
        approval = (
            _approval_view(progress)
            if progress
            else {
                "exists": False,
                "valid": False,
                "status": "none",
                "status_label": "尚未终审",
                "status_tone": "neutral",
            }
        )
        pending_props = [
            p
            for p in (progress or {}).get("proposals", [])
            if p["status"] in ("pending", "needs_review")
        ]
        needs_review_props = [p for p in pending_props if p["status"] == "needs_review"]
        dirty = bool(progress and progress.get("dirty"))
        resume = resumes[-1] if resumes else None
        resume_version = resume["current_version"] if resume else 1
        if resume and progress and progress.get("saved_version"):
            resume_version = max(resume_version, progress.get("saved_version", 1))
        resume_label = (
            f"{resume['title']} · 第 {resume_version} 版"
            if resume
            else "尚未放入简历"
        )
        job_label = f"{job['title']} · {job['company']}" if job else "尚未选定岗位"
        match_url = _job_href(jid, "demo_match") if jid else reverse("demo_discover")
        workspace_url = _job_href(jid, "demo_workspace") if jid else reverse("demo_discover")
        review_url = _job_href(jid, "demo_review") if jid else reverse("demo_discover")

        steps = []

        def add_step(key, label, status, summary, url):
            status_labels = {
                "done": "已完成",
                "current": "进行中",
                "needs": "需要处理",
                "todo": "未开始",
            }
            steps.append(
                {
                    "key": key,
                    "number": f"0{len(steps) + 1}",
                    "label": label,
                    "status": status,
                    "status_label": status_labels[status],
                    "summary": summary,
                    "url": url,
                    "is_current": False,
                    "done": status == "done",
                }
            )

        # 1. resume
        if resume:
            add_step(
                "resume",
                "放入现有简历",
                "done",
                f"已放入 · {resume['current_version']} 个版本",
                reverse("demo_resumes"),
            )
        else:
            add_step(
                "resume",
                "放入现有简历",
                "current",
                "还没有简历；可粘贴正文、上传 PDF，或先载入示例简历",
                reverse("demo_resumes"),
            )

        # 2. facts
        if not resume:
            add_step(
                "facts",
                "确认真实经历",
                "todo",
                "先放入简历，系统会生成待确认的经历草稿",
                reverse("demo_facts"),
            )
        elif not facts:
            add_step(
                "facts",
                "确认真实经历",
                "current",
                "还没有经历事实，可手动补充一条真实做过的事",
                reverse("demo_facts"),
            )
        elif pending_plain:
            status = "needs" if confirmed_facts else "current"
            summary = f"{len(pending_plain)} 项待你确认"
            if confirmed_facts:
                summary = f"已确认 {len(confirmed_facts)} 项 · 还有 {len(pending_plain)} 项待确认"
            add_step("facts", "确认真实经历", status, summary, reverse("demo_facts"))
        elif not confirmed_facts:
            add_step(
                "facts",
                "确认真实经历",
                "needs",
                "请至少确认一项真实经历",
                reverse("demo_facts"),
            )
        else:
            summary = f"已确认 {len(confirmed_facts)} 项"
            if pending_conflict:
                summary += f" · 另有 {len(pending_conflict)} 项矛盾草稿在异常演练"
            add_step("facts", "确认真实经历", "done", summary, reverse("demo_facts"))

        # 3. target job
        if steps[1]["status"] != "done":
            add_step(
                "job",
                "找到并选定目标岗位",
                "todo",
                "先完成经历确认，再挑选一个目标岗位",
                reverse("demo_discover"),
            )
        elif not jobs:
            add_step(
                "job",
                "找到并选定目标岗位",
                "current",
                "还没有岗位；可载入示例岗位或手贴一份 JD",
                reverse("demo_discover"),
            )
        elif not selected:
            add_step(
                "job",
                "找到并选定目标岗位",
                "current",
                f"已有 {len(jobs)} 个岗位，尚未选定目标岗位",
                reverse("demo_discover"),
            )
        else:
            add_step(
                "job",
                "找到并选定目标岗位",
                "done",
                f"{job['title']} · {job['company']}",
                reverse("demo_discover"),
            )

        # 4. match
        if not selected:
            add_step(
                "match",
                "看岗位匹配与证据",
                "todo",
                "选定目标岗位后开始匹配",
                reverse("demo_discover"),
            )
        elif match_status == "complete":
            items = match.get("items", [])
            gaps = sum(
                1
                for item in items
                if item.get("conclusion") in ("有经历但没写清", "明确缺口", "信息不足")
            )
            summary = "报告最新"
            if items:
                summary = f"报告最新 · {len(items)} 条要求，{gaps} 条待补证据或核对"
            add_step("match", "看岗位匹配与证据", "done", summary, match_url)
        elif match_status in ("stale", "error"):
            reason = match.get("stale_reason") or match.get("last_error") or "内容有变化"
            add_step(
                "match",
                "看岗位匹配与证据",
                "needs",
                f"需要重新分析 · {reason[:38]}",
                match_url,
            )
        else:
            add_step(
                "match",
                "看岗位匹配与证据",
                "current",
                "尚未分析这份简历与岗位的匹配",
                match_url,
            )

        # 5. rewrite review
        if steps[3]["status"] != "done":
            add_step(
                "workspace",
                "审核逐条改写",
                "todo",
                "完成岗位匹配后，再审核逐条改写",
                workspace_url,
            )
        elif progress is None:
            add_step(
                "workspace",
                "审核逐条改写",
                "current",
                "查看这份岗位是否需要逐条改写",
                workspace_url,
            )
        elif pending_props:
            status = "needs" if needs_review_props else "current"
            summary = f"{len(pending_props)} 条改写待你审核"
            if needs_review_props:
                summary += f" · 其中 {len(needs_review_props)} 条需复核"
            add_step("workspace", "审核逐条改写", status, summary, workspace_url)
        elif dirty:
            add_step(
                "workspace",
                "审核逐条改写",
                "current",
                "有未保存的修改，保存后才会形成新版本",
                workspace_url,
            )
        else:
            proposals = progress.get("proposals", [])
            if proposals:
                add_step(
                    "workspace",
                    "审核逐条改写",
                    "done",
                    f"已处理 {len(proposals)} 条改写 · 正文已保存为 v{progress.get('saved_version', 1)}",
                    workspace_url,
                )
            else:
                add_step(
                    "workspace",
                    "审核逐条改写",
                    "done",
                    "无需改写，当前正文可直接终审",
                    workspace_url,
                )

        # 6. final review & export
        if steps[4]["status"] != "done":
            add_step(
                "review",
                "终审、导出并保留版本",
                "todo",
                "先完成逐条改写审核并保存",
                review_url,
            )
        elif approval.get("valid") and not dirty:
            add_step(
                "review",
                "终审、导出并保留版本",
                "done",
                f"审批 {approval['id']} 有效 · 可导出同版 PDF",
                review_url,
            )
        elif approval.get("exists") and not approval.get("valid"):
            add_step(
                "review",
                "终审、导出并保留版本",
                "needs",
                "旧审批已失效，需要重新终审",
                review_url,
            )
        else:
            add_step(
                "review",
                "终审、导出并保留版本",
                "current",
                "核对后终审，审批有效即可导出同版 PDF",
                review_url,
            )

        outcomes = {
            "resume": "放入后可回看原稿、修正并保留版本。",
            "facts": "确认真实经历后，才能在目标岗位中显式选用为证据。",
            "job": "选定一个目标岗位后，就能按它的 JD 看匹配与证据缺口。",
            "match": "匹配会逐条对照 JD、已确认事实与当前正文，指出哪里已体现、哪里需要补证据。",
            "workspace": "逐条接受、编辑或拒绝改写，保存后才会形成可终审的新版本。",
            "review": "终审绑定正文、JD 与事实版本；审批有效后可导出同版 PDF。",
        }
        primary_by_step = {
            "resume": ("放入现有简历", reverse("demo_resumes")),
            "facts": (
                (f"确认 {len(pending_plain)} 项经历" if pending_plain else "核对经历"),
                reverse("demo_facts"),
            ),
            "job": (
                ("选定目标岗位" if jobs else "找目标岗位"),
                reverse("demo_discover"),
            ),
            "match": (
                (
                    "查看匹配结果"
                    if match_status == "complete"
                    else ("重新分析匹配" if match_status in ("stale", "error") else "运行匹配分析")
                ),
                match_url,
            ),
            "workspace": (
                (
                    f"审核 {len(pending_props)} 条改写"
                    if pending_props
                    else ("保存修改" if dirty else "查看逐条改写")
                ),
                workspace_url,
            ),
            "review": (
                ("重新终审" if approval.get("exists") and not approval.get("valid") else "终审并导出"),
                review_url,
            ),
        }

        current = next(
            (step for step in steps if step["status"] in ("needs", "current")), None
        )
        all_done = current is None
        if current:
            current["is_current"] = True
            label, url = primary_by_step[current["key"]]
            primary = {"label": label, "url": url, "step_key": current["key"]}
            outcome = outcomes[current["key"]]
            current_step = current
        else:
            primary = {
                "label": "导出同版 PDF",
                "url": reverse("demo_export", kwargs={"job_id": jid}) if jid else reverse("demo_dashboard"),
                "step_key": "review",
            }
            outcome = "任务已完成：审批有效，可导出同版 PDF 或保留当前版本。"
            current_step = steps[-1]

        if approval.get("valid"):
            recent_change = (
                f"审批 {approval['id']} 于 {approval.get('approved_at', '')} 生效"
                f" · 绑定正文第 {approval.get('resume_version', 1)} 版"
            )
        elif progress:
            recent_change = (
                f"按岗版本 v{progress.get('saved_version', 1)} 保存于 "
                f"{progress.get('saved_at', '')}"
            )
            if dirty:
                recent_change += " · 当前草稿有未保存修改"
        elif resume:
            recent_change = f"简历更新于 {resume.get('updated', '')}"
        else:
            recent_change = "尚无变化记录"

        return {
            "task": {
                "has_resume": bool(resume),
                "has_jobs": bool(jobs),
                "has_selected_job": selected,
                "resume_label": resume_label,
                "job_label": job_label,
                "job_id": jid,
                "selected_job": job,
                "completed": sum(1 for step in steps if step["status"] == "done"),
                "total": len(steps),
                "all_done": all_done,
                "facts_pending": len(pending_plain),
                "facts_conflict": len(pending_conflict),
                "pending_proposals": len(pending_props),
                "step_key": current_step["key"] if current_step else "resume",
            },
            "steps": steps,
            "current_step": current_step,
            "primary": primary,
            "outcome": outcome,
            "recent_change": recent_change,
            "jobs_count": len(jobs),
            "facts_count": len(facts),
        }

    # -- dashboard ---------------------------------------------------------
    def dashboard(self):
        overview = self.task_overview()
        overview.update(
            {
                "demo_note": "所有人物、公司、岗位与时间均为虚构演示数据；操作只改变当前浏览器会话，不写入真实账户。",
                "scenarios_url": reverse("demo_scenarios"),
                "start_fresh_url": reverse("demo_start_fresh"),
                "load_resume_url": reverse("demo_load_sample_resume"),
                "load_jobs_url": reverse("demo_load_sample_jobs"),
                "reset_url": reverse("demo_reset"),
                "todos_url": reverse("demo_todos"),
                "retention_url": reverse("demo_retention"),
                "account_url": reverse("demo_account"),
            }
        )
        return overview

    # -- resumes -----------------------------------------------------------
    def resumes(self):
        items = []
        for resume in self.state.get("resumes", []):
            if resume.get("deleted"):
                continue
            preview = resume["versions"][-1]["text"] if resume.get("versions") else ""
            items.append(
                {
                    **deepcopy(resume),
                    "version_count": len(resume.get("versions", [])),
                    "preview": preview[:120],
                    "facts_count": sum(
                        1
                        for fact in self.state["facts"]
                        if fact.get("source_resume") == resume["id"]
                    ),
                    "url": reverse("demo_resume", kwargs={"resume_id": resume["id"]}),
                    "edit_url": reverse("demo_resume_edit", kwargs={"resume_id": resume["id"]}),
                    "original_url": reverse(
                        "demo_resume_original", kwargs={"resume_id": resume["id"]}
                    ),
                    "delete_url": reverse(
                        "demo_delete", kwargs={"kind": "resume", "target_id": resume["id"]}
                    ),
                }
            )
        return {"resumes": items}

    def resume(self, resume_id):
        resume = ds.resume_by_id(self.state, resume_id)
        if not resume or resume.get("deleted"):
            return None
        versions = sorted(resume.get("versions", []), key=lambda v: -v["number"])
        facts = [
            self._fact_card(fact)
            for fact in self.state["facts"]
            if fact.get("source_resume") == resume_id
        ]
        return {
            "resume": deepcopy(resume),
            "versions": versions,
            "current_text": resume["versions"][-1]["text"],
            "facts": facts,
            "edit_url": reverse("demo_resume_edit", kwargs={"resume_id": resume_id}),
            "original_url": reverse(
                "demo_resume_original", kwargs={"resume_id": resume_id}
            ),
            "delete_url": reverse(
                "demo_delete", kwargs={"kind": "resume", "target_id": resume_id}
            ),
        }

    def resume_import(self):
        return {"max_bytes": 5_242_880, "max_pages": 5}

    def resume_edit(self, resume_id):
        resume = ds.resume_by_id(self.state, resume_id)
        if not resume or resume.get("deleted"):
            return None
        latest = resume["versions"][-1]
        return {
            "resume": deepcopy(resume),
            "text": latest["text"],
            "current_version": resume["current_version"],
            "back_url": reverse("demo_resume", kwargs={"resume_id": resume_id}),
        }

    def resume_original(self, resume_id):
        resume = ds.resume_by_id(self.state, resume_id)
        if not resume or resume.get("deleted"):
            return None
        original = resume["versions"][0]
        lines = [
            {"number": i, "text": line}
            for i, line in enumerate(original["text"].splitlines(), 1)
        ]
        return {
            "resume": deepcopy(resume),
            "lines": lines,
            "original_name": resume.get("original_name", ""),
            "back_url": reverse("demo_resume", kwargs={"resume_id": resume_id}),
        }

    # -- facts -------------------------------------------------------------
    def _fact_card(self, fact):
        status_label, status_tone = _fact_status(fact)
        source = ds.resume_by_id(self.state, fact.get("source_resume")) if fact.get("source_resume") else None
        selected_names = [
            ds.job_by_id(self.state, jid)["name"]
            for jid in fact.get("selected_for", [])
            if ds.job_by_id(self.state, jid)
        ]
        conflict = None
        if fact.get("conflict_with"):
            other = ds.fact_by_id(self.state, fact["conflict_with"])
            conflict = {
                "code": other["code"] if other else fact["conflict_with"],
                "text": other["text"] if other else "",
                "confirmed": bool(other and other["status"] == "confirmed"),
                "note": fact.get("conflict_note", ""),
            }
        return {
            **deepcopy(fact),
            "status_label": status_label,
            "status_tone": status_tone,
            "source_title": source["title"] if source else None,
            "selected_names": selected_names,
            "conflict": conflict,
            "url": reverse("demo_fact", kwargs={"fact_id": fact["id"]}),
        }

    def facts(self, category=""):
        facts = self.state["facts"]
        if category and category in ds.CATEGORIES:
            facts = [f for f in facts if f["category"] == category]
        cards = [self._fact_card(f) for f in facts]
        selection_rows = []
        for job in self.state["jobs"]:
            selected = [f["code"] for f in self.state["facts"] if job["id"] in f.get("selected_for", [])]
            selection_rows.append(
                {
                    "job": job,
                    "selected": selected,
                    "url": _job_href(job["id"], "demo_match"),
                }
            )
        return {
            "facts": cards,
            "categories": ds.CATEGORIES,
            "category": category if category in ds.CATEGORIES else "",
            "counts": {
                "total": len(self.state["facts"]),
                "confirmed": sum(1 for f in self.state["facts"] if f["status"] == "confirmed"),
                "pending": sum(1 for f in self.state["facts"] if f["status"] == "pending"),
                "conflict": sum(
                    1
                    for f in self.state["facts"]
                    if f.get("conflict_with") and f["status"] == "pending"
                ),
            },
            "selection_rows": selection_rows,
            "add_url": reverse("demo_fact_add"),
            "jobs": [{"id": j["id"], "name": j["name"], "title": j["title"]} for j in self.state["jobs"]],
        }

    def fact(self, fact_id):
        fact = ds.fact_by_id(self.state, fact_id)
        if not fact:
            return None
        card = self._fact_card(fact)
        source = ds.resume_by_id(self.state, fact.get("source_resume")) if fact.get("source_resume") else None
        source_url = (
            reverse("demo_resume", kwargs={"resume_id": source["id"]}) if source else ""
        )
        selection_jobs = []
        for job in self.state["jobs"]:
            selection_jobs.append(
                {
                    "id": job["id"],
                    "name": job["name"],
                    "title": job["title"],
                    "company": job["company"],
                    "selected": job["id"] in fact.get("selected_for", []),
                }
            )
        impact = ds.fact_impact(self.state, fact_id)
        proposals = []
        for job in self.state["jobs"]:
            progress = self.state.get("progress", {}).get(job["id"])
            if not progress:
                continue
            for proposal in progress.get("proposals", []):
                if fact_id in (proposal.get("fact_refs") or []):
                    proposals.append(
                        {
                            "job_name": job["name"],
                            "title": proposal["title"],
                            "status_label": PROPOSAL_LABELS.get(proposal["status"], proposal["status"]),
                            "status_tone": PROPOSAL_TONES.get(proposal["status"], "neutral"),
                            "status_note": proposal.get("status_note", ""),
                            "url": _job_href(job["id"], "demo_workspace"),
                        }
                    )
        confirm_block = ""
        if fact["status"] == "pending" and fact.get("conflict_with"):
            other = ds.fact_by_id(self.state, fact["conflict_with"])
            if other and other["status"] == "confirmed":
                confirm_block = (
                    f"与已确认 {other['code']} 矛盾，澄清前不采信为肯定或否定依据；"
                    "请先修正或删除草稿。"
                )
        history = sorted(fact.get("history", []), key=lambda h: -h.get("number", 0))
        return {
            "fact": card,
            "source": source,
            "source_url": source_url,
            "selection_jobs": selection_jobs,
            "impact": {
                "versions": impact["versions"] if impact else [],
                "retention": impact["retention"] if impact else False,
            },
            "proposals": proposals,
            "confirm_block": confirm_block,
            "history": history,
            "categories": ds.CATEGORIES,
            "action_url": reverse("demo_fact_action", kwargs={"fact_id": fact_id}),
            "delete_url": reverse(
                "demo_delete", kwargs={"kind": "fact", "target_id": fact_id}
            ),
            "back_url": reverse("demo_facts"),
        }

    def fact_add(self):
        return {
            "categories": ds.CATEGORIES,
            "back_url": reverse("demo_facts"),
        }

    # -- discovery / jobs --------------------------------------------------
    def discover(self, focus_job_id=None):
        state = self.state
        intent = deepcopy(state["intent"])
        conditions = []
        for condition in intent.get("conditions", []):
            level = condition["level"]
            conditions.append(
                {
                    **condition,
                    "level_label": {"hard": "硬条件", "preference": "偏好", "off": "不参与"}.get(
                        level, level
                    ),
                }
            )
        active = [c for c in intent.get("conditions", []) if c["level"] != "off"]
        hard = [c for c in active if c["level"] == "hard"]
        groups_raw = ds.search_groups(state)
        groups = []
        group_meta = {
            "符合": ("全部硬条件符合", "success"),
            "信息不足": ("无明确冲突，但有未知项；不伪造结论", "warning"),
            "不符合": ("存在明确硬条件冲突，偏好不能抵消", "danger"),
        }
        for label in ("符合", "信息不足", "不符合"):
            items = []
            for result in groups_raw[label]:
                job = deepcopy(result["job"])
                checks = result["checks"]
                duplicates = []
                for other in result.get("duplicates", []):
                    duplicates.append(
                        {
                            "id": other["id"],
                            "name": other["name"],
                            "source_type": other["source_type"],
                            "source_id": other["source_id"],
                            "link": other["link"],
                            "salary": other["salary"],
                            "mode": other["mode"],
                            "url": _job_href(other["id"], "demo_job"),
                        }
                    )
                items.append(
                    {
                        "job": job,
                        "checks": checks,
                        "preference_hits": result["preference_hits"],
                        "duplicates": duplicates,
                        "selected": state.get("selected_job") == job["id"],
                        "job_url": _job_href(job["id"], "demo_job"),
                        "match_url": _job_href(job["id"], "demo_match"),
                        "select_url": _job_href(job["id"], "demo_job_select"),
                        "workspace_url": _job_href(job["id"], "demo_workspace"),
                    }
                )
            note, tone = group_meta[label]
            groups.append(
                {
                    "label": label,
                    "note": note,
                    "tone": tone,
                    "open": label != "不符合",
                    "items": items,
                }
            )
        sources = []
        for source in state.get("sources", []):
            sources.append(
                {
                    **deepcopy(source),
                    "action_url": reverse(
                        "demo_source_action", kwargs={"source_id": source["id"]}
                    ),
                }
            )
        selected_job = ds.job_by_id(state, state.get("selected_job", "a"))
        all_items = []
        discover_url = reverse("demo_discover")
        for group in groups:
            for item in group["items"]:
                item["group_label"] = group["label"]
                item["group_tone"] = group["tone"]
                item["focus_url"] = f"{discover_url}?job={item['job']['id']}"
                item["is_selected"] = state.get("selected_job") == item["job"]["id"]
                all_items.append(item)
        focus = None
        if focus_job_id:
            focus = next((i for i in all_items if i["job"]["id"] == focus_job_id), None)
        if focus is None and selected_job:
            focus = next((i for i in all_items if i["job"]["id"] == selected_job["id"]), None)
        if focus is None:
            focus = next((i for i in all_items if i["job"]["id"] == "a"), None)
        if focus is None and all_items:
            focus = all_items[0]
        return {
            "intent": intent,
            "conditions": conditions,
            "has_hard": bool(hard),
            "hard_count": len(hard),
            "pref_count": len(active) - len(hard),
            "consent_active": ds.consent_active(state, "intent"),
            "confirmed": bool(intent.get("confirmed")),
            "sources": sources,
            "groups": groups,
            "all_items": all_items,
            "focus": focus,
            "manual_job_url": reverse("demo_job_new"),
            "sample_jobs_url": reverse("demo_load_sample_jobs"),
            "parse_url": reverse("demo_discover_parse"),
            "confirm_url": reverse("demo_discover_confirm"),
            "selected_job": {
                "id": selected_job["id"],
                "name": selected_job["name"],
                "title": selected_job["title"],
                "company": selected_job["company"],
                "match_url": _job_href(selected_job["id"], "demo_match"),
                "job_url": _job_href(selected_job["id"], "demo_job"),
            }
            if selected_job
            else None,
            "total_jobs": sum(len(group["items"]) for group in groups),
        }

    def job(self, job_id, version=None):
        job = ds.job_by_id(self.state, job_id)
        if not job:
            return None
        job_copy = deepcopy(job)
        versions = sorted(job["jd_versions"], key=lambda v: -v["number"])
        latest = versions[0]
        viewing = latest
        if version:
            found = next((v for v in versions if str(v["number"]) == str(version)), None)
            if not found:
                return None
            viewing = found
        is_latest = viewing["number"] == latest["number"]
        parsed_source = (
            job.get("parsed", [])
            if is_latest
            else job.get("parsed_by_version", {}).get(str(viewing["number"]), [])
        )
        parsed_items = []
        for item in deepcopy(parsed_source):
            parsed_items.append(
                {
                    **item,
                    "kind_tone": KIND_TONES.get(item["kind"], "neutral"),
                    "can_promote": item.get("original_kind") != "系统推断",
                    "edit_url": reverse(
                        "demo_job_parse_edit",
                        kwargs={"job_id": job_id, "item_id": item["id"]},
                    ),
                }
            )
        evaluation = ds.evaluate_job(self.state, job)
        progress = self.state.get("progress", {}).get(job_id)
        match = self.state.get("match", {}).get(job_id, {})
        return {
            "job": job_copy,
            "versions": [
                {
                    **deepcopy(v),
                    "is_current": v["number"] == latest["number"],
                    "viewing": v["number"] == viewing["number"],
                    "url": reverse("demo_job", kwargs={"job_id": job_id})
                    + f"?version={v['number']}",
                }
                for v in versions
            ],
            "viewing": deepcopy(viewing),
            "latest_number": latest["number"],
            "is_latest": is_latest,
            "parsed_items": parsed_items,
            "evaluation": self._evaluation_view(evaluation),
            "is_selected": self.state.get("selected_job") == job_id,
            "match": {
                "status": match.get("status", "not_started"),
                "status_label": MATCH_LABELS.get(match.get("status", "not_started"), "尚未分析"),
                "status_tone": MATCH_TONES.get(match.get("status", "not_started"), "neutral"),
                "stale_reason": match.get("stale_reason", ""),
                "last_error": match.get("last_error", ""),
            },
            "has_progress": progress is not None,
            "approval": _approval_view(progress),
            "status_label": _status_badge(progress.get("status"))[0] if progress else "尚无按岗版本",
            "status_tone": _status_badge(progress.get("status"))[1] if progress else "neutral",
            "back_url": reverse("demo_discover"),
            **_job_links(job_id),
        }

    def _evaluation_view(self, evaluation):
        checks = []
        for check in evaluation["checks"]:
            tone = check.get("tone")
            if check["state"] == "偏好命中":
                tone = "success"
            elif check["state"] == "偏好未知":
                tone = "neutral"
            elif check["state"] == "偏好未命中":
                tone = "neutral"
            checks.append({**check, "tone": tone})
        # Include preference conditions that evaluate_job skipped (e.g. days preference).
        seen = {check["id"] for check in checks}
        for condition in self.state["intent"].get("conditions", []):
            if condition["level"] == "preference" and condition["id"] not in seen:
                checks.append(
                    {
                        "id": condition["id"],
                        "label": condition["label"],
                        "value": condition["value"],
                        "state": "偏好项",
                        "tone": "neutral",
                        "evidence": "偏好只影响排序，不抵消硬条件冲突。",
                        "job_quote": "按偏好排序",
                    }
                )
        return {
            "group": evaluation["group"],
            "group_tone": {"符合": "success", "信息不足": "warning", "不符合": "danger"}.get(
                evaluation["group"], "neutral"
            ),
            "preference_hits": evaluation["preference_hits"],
            "no_hard": evaluation["no_hard"],
            "hard_count": evaluation["hard_count"],
            "checks": checks,
        }

    def job_new(self):
        return {"back_url": reverse("demo_discover")}

    # -- match -------------------------------------------------------------
    def match(self, job_id):
        job = ds.job_by_id(self.state, job_id)
        if not job:
            return None
        progress = ds.ensure_progress(self.state, job_id)
        match = self.state["match"].setdefault(
            job_id,
            {
                "status": "not_started",
                "run": 0,
                "ran_at": "",
                "stale_reason": "",
                "last_error": "",
                "items": [],
                "binding": ds._binding_for(self.state, job_id, job["jd_versions"][0]["number"]),
            },
        )
        if match.get("status") == "complete" and not match.get("items"):
            match["items"] = ds.build_match_items(self.state, job_id)
        evaluation = ds.evaluate_job(self.state, job)
        groups = []
        counts = {"已体现": 0, "有经历但没写清": 0, "明确缺口": 0, "信息不足": 0, "待核对": 0}
        items = match.get("items", [])
        for item in items:
            counts[item["conclusion"]] = counts.get(item["conclusion"], 0) + 1
        for kind in ds.JOB_KINDS:
            group_items = []
            for item in items:
                if item.get("kind") != kind:
                    continue
                fact = ds.fact_by_id(self.state, item.get("fact_id")) if item.get("fact_id") else None
                group_items.append(
                    {
                        **deepcopy(item),
                        "fact": {
                            "exists": True,
                            "code": fact["code"],
                            "status_label": _fact_status(fact)[0],
                            "status_tone": _fact_status(fact)[1],
                            "selected": job_id in fact.get("selected_for", []),
                            "url": reverse("demo_fact", kwargs={"fact_id": fact["id"]}),
                        }
                        if fact
                        else None,
                    }
                )
            groups.append(
                {
                    "kind": kind,
                    "tone": KIND_TONES.get(kind, "neutral"),
                    "items": group_items,
                    "note": {
                        "明确要求": "逐项关联 JD 原句，再看已确认事实与当前正文。",
                        "加分项": "加分项不升格为硬要求；没有依据时保持信息不足。",
                        "系统推断": "推断独立标注，可纠正，不能升格为硬要求。",
                    }[kind],
                }
            )
        questions = []
        for question in self.state.get("questions", {}).get(job_id, []):
            draft = (
                ds.fact_by_id(self.state, question.get("draft_fact_id"))
                if question.get("draft_fact_id")
                else None
            )
            status = question.get("status", "open")
            if status == "answered":
                status_label, status_tone = "已回答 · 待确认草稿", "warning"
            elif status == "skipped":
                status_label, status_tone = "已跳过 · 不视为否认", "neutral"
            else:
                status_label, status_tone = "待回答（可跳过）", "info"
            questions.append(
                {
                    **deepcopy(question),
                    "status_label": status_label,
                    "status_tone": status_tone,
                    "draft": {
                        "code": draft["code"],
                        "status_label": _fact_status(draft)[0],
                        "status_tone": _fact_status(draft)[1],
                        "text": draft["text"],
                        "url": reverse("demo_fact", kwargs={"fact_id": draft["id"]}),
                    }
                    if draft
                    else None,
                    "action_url": reverse(
                        "demo_question_action",
                        kwargs={"job_id": job_id, "question_id": question["id"]},
                    ),
                }
            )
        binding = ds._binding_for(self.state, job_id, job["jd_versions"][0]["number"])
        selected_facts = [
            ds.fact_by_id(self.state, ref["id"]) for ref in binding["selected_facts"]
        ]
        job_proposals = progress.get("proposals", [])
        pending_props = [
            p for p in job_proposals if p["status"] in ("pending", "needs_review")
        ]
        available_facts = []
        for fact in self.state.get("facts", []):
            if fact["status"] != "confirmed":
                continue
            available_facts.append(
                {
                    "id": fact["id"],
                    "code": fact["code"],
                    "category": fact["category"],
                    "text": fact["text"],
                    "version": fact["version"],
                    "selected": job_id in fact.get("selected_for", []),
                    "action_url": reverse(
                        "demo_fact_action", kwargs={"fact_id": fact["id"]}
                    ),
                }
            )
        return {
            "job": deepcopy(job),
            "jobs": [self._job_switcher(j) for j in self.state["jobs"]],
            "match": {
                "status": match.get("status", "not_started"),
                "status_label": MATCH_LABELS.get(match.get("status", "not_started"), "尚未分析"),
                "status_tone": MATCH_TONES.get(match.get("status", "not_started"), "neutral"),
                "run": match.get("run", 0),
                "ran_at": match.get("ran_at", ""),
                "stale_reason": match.get("stale_reason", ""),
                "last_error": match.get("last_error", ""),
                "complete": match.get("status") == "complete",
            },
            "evaluation": self._evaluation_view(evaluation),
            "groups": groups,
            "counts": counts,
            "total_items": len(items),
            "questions": questions,
            "available_facts": available_facts,
            "confirmed_fact_count": len(available_facts),
            "selected_fact_count": sum(1 for f in available_facts if f["selected"]),
            "pending_proposals": len(pending_props),
            "has_proposals": bool(job_proposals),
            "consent_active": ds.consent_active(self.state, "match"),
            "binding": {
                **binding,
                "fact_objects": [
                    {
                        "code": fact["code"],
                        "version": fact["version"],
                        "text": fact["text"],
                        "status_label": _fact_status(fact)[0],
                        "selected": job_id in fact.get("selected_for", []),
                    }
                    for fact in selected_facts
                    if fact
                ],
            },
            "resume_target": {
                "title": progress.get("resume_title", ""),
                "saved_version": progress.get("saved_version", 1),
                "has_draft": bool(progress.get("dirty")),
            },
            "has_jd_requirements": bool(job.get("parsed")),
            "analyze_url": reverse("demo_match_analyze", kwargs={"job_id": job_id}),
            "workspace_url": _job_href(job_id, "demo_workspace"),
            "job_url": _job_href(job_id, "demo_job"),
            "review_url": _job_href(job_id, "demo_review"),
            "facts_url": reverse("demo_facts"),
            "account_url": reverse("demo_account"),
            "select_url": _job_href(job_id, "demo_job_select"),
        }

    def _job_switcher(self, job):
        return {
            "id": job["id"],
            "name": job["name"],
            "title": job["title"],
            "company": job["company"],
            "selected": self.state.get("selected_job") == job["id"],
            "match_url": _job_href(job["id"], "demo_match"),
        }

    # -- workspace ---------------------------------------------------------
    def workspace(self, job_id, active_id=None):
        job = ds.job_by_id(self.state, job_id)
        if not job:
            return None
        progress = ds.ensure_progress(self.state, job_id)
        ds.sync_approval(self.state, job_id)
        proposals_view = []
        last_undo_id = (
            progress["undo_stack"][-1]["proposal_id"]
            if progress.get("undo_stack")
            else None
        )
        for proposal in progress.get("proposals", []):
            block_reason = ""
            if proposal["status"] in ("pending", "needs_review"):
                block_reason = ds.proposal_block_reason(self.state, job_id, proposal)
            fact_refs = []
            for fact_id in proposal.get("fact_refs") or []:
                fact = ds.fact_by_id(self.state, fact_id)
                if fact:
                    fact_refs.append(
                        {
                            "code": fact["code"],
                            "version": fact["version"],
                            "text": fact["text"],
                            "status_label": _fact_status(fact)[0],
                            "status_tone": _fact_status(fact)[1],
                            "selected": job_id in fact.get("selected_for", []),
                            "url": reverse("demo_fact", kwargs={"fact_id": fact["id"]}),
                        }
                    )
                else:
                    fact_refs.append(
                        {
                            "code": fact_id.upper(),
                            "version": "?",
                            "text": "事实已删除",
                            "status_label": "不可用",
                            "status_tone": "danger",
                            "selected": False,
                            "url": "",
                        }
                    )
            dep = (
                ds._proposal_by_id(progress, proposal["depends_on"])
                if proposal.get("depends_on")
                else None
            )
            view = {
                **deepcopy(proposal),
                "status_label": PROPOSAL_LABELS.get(proposal["status"], proposal["status"]),
                "status_tone": PROPOSAL_TONES.get(proposal["status"], "neutral"),
                "block_reason": block_reason,
                "can_accept": proposal["status"] in ("pending", "needs_review")
                and not block_reason,
                "can_edit": proposal["status"] in ("pending", "needs_review")
                and proposal.get("type") in ("新增", "改写")
                and not block_reason,
                "can_reject": proposal["status"] in ("pending", "needs_review"),
                "fact_refs": fact_refs,
                "depends_label": dep["title"] if dep else "",
                "is_undo_target": last_undo_id == proposal["id"],
                "action_url": reverse(
                    "demo_workspace_action", kwargs={"job_id": job_id}
                ),
            }
            proposals_view.append(view)
        pending = [p for p in proposals_view if p["status"] in ("pending", "needs_review")]
        accepted = [p for p in proposals_view if p["status"] == "accepted"]
        rejected = [p for p in proposals_view if p["status"] == "rejected"]
        advisories = []
        if any(item.get("id") == "bonus_python" for item in ds.build_match_items(self.state, job_id)):
            advisories.append("Python 为加分项且没有已确认事实支持：保持信息不足，不生成含 Python 的提案。")
        advisories.append("收益数字、节省时间或提升幅度：没有已确认事实时不生成提案，也不在编辑后接受时放行。")
        for item in ds.build_match_items(self.state, job_id):
            if item["conclusion"] == "信息不足" and item.get("kind") == "明确要求" and item.get("source_ref") == "无可用事实":
                advisories.append(
                    f"「{item['item_label']}」缺少可核实事实：只提示核对或补充，不生成无依据提案。"
                )
        undo_stack = progress.get("undo_stack", [])
        approval = _approval_view(progress)
        base_workspace_url = reverse("demo_workspace", kwargs={"job_id": job_id})
        active_index = 0
        if proposals_view:
            if active_id:
                found_index = next(
                    (
                        index
                        for index, proposal in enumerate(proposals_view)
                        if proposal["id"] == active_id
                    ),
                    None,
                )
                if found_index is not None:
                    active_index = found_index
            else:
                pending_index = next(
                    (
                        index
                        for index, proposal in enumerate(proposals_view)
                        if proposal["status"] in ("pending", "needs_review")
                    ),
                    None,
                )
                if pending_index is not None:
                    active_index = pending_index
            for index, proposal in enumerate(proposals_view):
                proposal["detail_url"] = f"{base_workspace_url}?p={proposal['id']}"
                proposal["is_active"] = index == active_index
            active_proposal = proposals_view[active_index]
            active_proposal["prev_id"] = (
                proposals_view[active_index - 1]["id"] if active_index > 0 else ""
            )
            active_proposal["next_id"] = (
                proposals_view[active_index + 1]["id"]
                if active_index < len(proposals_view) - 1
                else ""
            )
        else:
            active_proposal = None
        return {
            "job": deepcopy(job),
            "jobs": [self._job_switcher(j) for j in self.state["jobs"]],
            "progress": {
                "resume_title": progress["resume_title"],
                "status": progress["status"],
                "status_label": _status_badge(progress["status"])[0],
                "status_tone": _status_badge(progress["status"])[1],
                "saved_version": progress["saved_version"],
                "saved_at": progress["saved_at"],
                "dirty": progress.get("dirty", False),
                "approval": approval,
            },
            "lines": [
                {"number": index, "text": line}
                for index, line in enumerate(progress.get("lines", []), 1)
            ],
            "saved_lines": [
                {"number": index, "text": line}
                for index, line in enumerate(progress.get("saved_lines", []), 1)
            ],
            "proposals": proposals_view,
            "active_proposal": active_proposal,
            "base_workspace_url": base_workspace_url,
            "pending_count": len(pending),
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "total_count": len(proposals_view),
            "undo": {
                "available": bool(undo_stack),
                "count": len(undo_stack),
                "label": undo_stack[-1]["title"] if undo_stack else "",
                "url": reverse("demo_workspace_action", kwargs={"job_id": job_id}),
            },
            "approval": approval,
            "advisories": advisories[:4],
            "match_status": MATCH_LABELS.get(
                self.state.get("match", {}).get(job_id, {}).get("status", "not_started"),
                "尚未分析",
            ),
            "match_url": _job_href(job_id, "demo_match"),
            "review_url": _job_href(job_id, "demo_review"),
            "job_url": _job_href(job_id, "demo_job"),
            "facts_url": reverse("demo_facts"),
            "preview_url": _job_href(job_id, "demo_preview"),
            "action_url": reverse("demo_workspace_action", kwargs={"job_id": job_id}),
            "no_proposals": not proposals_view,
        }

    # -- review / export ---------------------------------------------------
    def review(self, job_id):
        job = ds.job_by_id(self.state, job_id)
        if not job:
            return None
        progress = ds.ensure_progress(self.state, job_id)
        ds.sync_approval(self.state, job_id)
        blockers = []
        for blocker in ds.review_blockers(self.state, job_id):
            if blocker["url_kind"] == "match":
                url = _job_href(job_id, "demo_match")
                label = "去重新分析"
            elif blocker["url_kind"] == "workspace":
                url = _job_href(job_id, "demo_workspace")
                label = "去改写审核"
            else:
                fact = ds.fact_by_id(self.state, blocker.get("fact_id"))
                url = (
                    reverse("demo_fact", kwargs={"fact_id": fact["id"]})
                    if fact
                    else reverse("demo_facts")
                )
                label = "去核对事实"
            blockers.append({**blocker, "url": url, "label": label})
        conflicts = ds.job_conflicts(self.state, job_id)
        approval = _approval_view(progress)
        allowed, reason_or_approval = ds.export_allowed(self.state, job_id)
        fact_refs = ds.current_fact_refs(self.state, job_id)
        accepted = [
            p for p in progress.get("proposals", []) if p["status"] == "accepted"
        ]
        match = self.state.get("match", {}).get(job_id, {})
        no_change_reason = ""
        if not blockers and not accepted:
            item_gap = any(
                item["conclusion"] == "有经历但没写清"
                for item in match.get("items", [])
            )
            if progress.get("proposals") and all(
                p["status"] == "rejected" for p in progress["proposals"]
            ):
                no_change_reason = (
                    "全部提案已由你拒绝，当前正文保持不变；"
                    + ("匹配报告中的表达缺口未写入正文，未采用的未知项不阻断终审。" if item_gap else "匹配报告未发现需要改写的已确认事实表达缺口。")
                )
            elif not progress.get("proposals"):
                no_change_reason = (
                    "分析成功且当前正文已准确表达已确认事实，无需修改；可按原文终审。"
                    + ("（加分项或未知项仅为信息不足，不阻断。）" if item_gap else "")
                )
        history = []
        for entry in progress.get("approval_history", []):
            history.append(
                {
                    **deepcopy(entry),
                    "status_label": "有效" if entry.get("status") == "valid" else "已失效",
                    "status_tone": "success" if entry.get("status") == "valid" else "danger",
                }
            )
        return {
            "job": deepcopy(job),
            "jobs": [self._job_switcher(j) for j in self.state["jobs"]],
            "progress": {
                "resume_title": progress["resume_title"],
                "status": progress["status"],
                "status_label": _status_badge(progress["status"])[0],
                "status_tone": _status_badge(progress["status"])[1],
                "saved_version": progress["saved_version"],
                "saved_at": progress["saved_at"],
                "dirty": progress.get("dirty", False),
            },
            "blockers": blockers,
            "can_approve": not blockers,
            "conflicts": conflicts,
            "approval": approval,
            "approval_history": history,
            "dependencies": {
                "job": {
                    "name": job["name"],
                    "title": job["title"],
                    "company": job["company"],
                    "jd_version": job["jd_versions"][0]["number"],
                    "source_type": job["source_type"],
                    "source_status": job["status"],
                    "link": job.get("link", ""),
                },
                "resume": {
                    "title": progress["resume_title"],
                    "saved_version": progress["saved_version"],
                    "saved_at": progress["saved_at"],
                    "dirty": progress.get("dirty", False),
                },
                "facts": [
                    {
                        **ref,
                        "status_label": "已确认",
                        "status_tone": "success",
                    }
                    for ref in fact_refs
                ],
                "match": {
                    "status_label": MATCH_LABELS.get(match.get("status", "not_started"), "尚未分析"),
                    "status_tone": MATCH_TONES.get(match.get("status", "not_started"), "neutral"),
                    "ran_at": match.get("ran_at", ""),
                    "run": match.get("run", 0),
                },
            },
            "lines": [
                {"number": index, "text": line}
                for index, line in enumerate(progress.get("saved_lines", []), 1)
            ],
            "draft_lines": [
                {"number": index, "text": line}
                for index, line in enumerate(progress.get("lines", []), 1)
            ],
            "allowed": allowed,
            "export_reason": reason_or_approval if not allowed else "",
            "export_url": reverse("demo_export", kwargs={"job_id": job_id}),
            "preview_url": _job_href(job_id, "demo_preview"),
            "workspace_url": _job_href(job_id, "demo_workspace"),
            "match_url": _job_href(job_id, "demo_match"),
            "job_url": _job_href(job_id, "demo_job"),
            "approve_url": _job_href(job_id, "demo_review_approve"),
            "invalidate_url": _job_href(job_id, "demo_review_invalidate"),
            "facts_url": reverse("demo_facts"),
            "no_change_reason": no_change_reason,
            "any_proposals": bool(progress.get("proposals")),
        }

    def preview(self, job_id):
        job = ds.job_by_id(self.state, job_id)
        if not job:
            return None
        progress = ds.ensure_progress(self.state, job_id)
        ds.sync_approval(self.state, job_id)
        lines = progress.get("lines" if progress.get("dirty") else "saved_lines", [])
        return {
            "job": deepcopy(job),
            "resume_title": progress["resume_title"],
            "lines": [{"number": i, "text": line} for i, line in enumerate(lines, 1)],
            "dirty": progress.get("dirty", False),
            "approval": _approval_view(progress),
            "binding": {
                "jd_version": job["jd_versions"][0]["number"],
                "resume_version": progress["saved_version"],
                "facts": ds.current_fact_refs(self.state, job_id),
            },
            "back_url": _job_href(job_id, "demo_workspace"),
            "review_url": _job_href(job_id, "demo_review"),
            "export_url": reverse("demo_export", kwargs={"job_id": job_id}),
        }

    def export(self, job_id):
        job = ds.job_by_id(self.state, job_id)
        progress = ds.progress_by_job(self.state, job_id) if job else None
        if not job or not progress:
            return None
        allowed, approval_or_reason = ds.export_allowed(self.state, job_id)
        if not allowed:
            return {"allowed": False, "reason": approval_or_reason, "job": deepcopy(job)}
        approval = approval_or_reason
        return {
            "allowed": True,
            "job": deepcopy(job),
            "approval": approval,
            "resume_title": progress["resume_title"],
            "lines": [
                {"number": i, "text": line}
                for i, line in enumerate(approval["lines"], 1)
            ],
            "facts": approval.get("fact_versions", []),
            "back_url": _job_href(job_id, "demo_review"),
        }

    # -- scenario drill / anomaly index ------------------------------------
    def scenarios(self):
        state = self.state
        items = []
        job_b = ds.job_by_id(state, "b")
        if job_b:
            items.append(
                {
                    "title": "已通过终审、可直接导出",
                    "detail": "运营分析（全职）· 远帆公司（虚构）：审批 AP-B-001 有效，正文第 1 版。",
                    "tone": "ok",
                    "label": "查看有效审批",
                    "url": _job_href("b", "demo_review"),
                }
            )
        job_c = ds.job_by_id(state, "c")
        if job_c:
            items.append(
                {
                    "title": "JD 换版导致报告与审批失效",
                    "detail": "数据助理实习生 · 云杉实验室（虚构）：JD 已升到第 2 版，旧匹配报告与审批失效，需要重新分析并终审。",
                    "tone": "warn",
                    "label": "查看失效与恢复路径",
                    "url": _job_href("c", "demo_review"),
                }
            )
        conflict_fact = next(
            (f for f in state.get("facts", []) if f.get("conflict_with")), None
        )
        if conflict_fact:
            items.append(
                {
                    "title": "两项经历说法矛盾，不能确认",
                    "detail": f"「{conflict_fact['text']}」与已确认事实冲突；系统不替你选一个，需修正或删除草稿。",
                    "tone": "warn",
                    "label": "核对矛盾草稿",
                    "url": reverse("demo_fact", kwargs={"fact_id": conflict_fact["id"]}),
                }
            )
        due_items = [
            item
            for item in state.get("retention", [])
            if item.get("status") == "due" and item.get("status") != "deleted"
        ]
        if due_items:
            items.append(
                {
                    "title": f"{len(due_items)} 项留存进入到期提醒",
                    "detail": "查看不重置 90 天计时；仍需保留时主动续留，否则到期删除在线副本并使引用审批失效。",
                    "tone": "warn",
                    "label": "去续留或删除",
                    "url": reverse("demo_retention"),
                }
            )
        job_c2 = ds.job_by_id(state, "c2")
        if job_c2:
            items.append(
                {
                    "title": "重复岗位与缓存来源",
                    "detail": "同一公司的数据助理实习生来自高校就业网缓存；来源检索已暂停，仅展示缓存内容，不代表已重新核验。",
                    "tone": "note",
                    "label": "查看岗位详情",
                    "url": _job_href("c2", "demo_job"),
                }
            )
        job_d = ds.job_by_id(state, "d")
        if job_d:
            items.append(
                {
                    "title": "无需改写，直接进入终审",
                    "detail": "商业数据实习生 · 青禾数据（虚构）：匹配完成但没有可写入的改写提案，当前正文可直接终审。",
                    "tone": "note",
                    "label": "打开改写工作台",
                    "url": _job_href("d", "demo_workspace"),
                }
            )
        if state.get("resumes"):
            items.append(
                {
                    "title": "删除影响预览",
                    "detail": "删除整份原稿前先列出衍生的经历事实、受影响的按岗版本与失效审批；确认后才会执行。",
                    "tone": "warn",
                    "label": "查看删除影响",
                    "url": reverse("demo_delete", kwargs={"kind": "resume", "target_id": "r1"}),
                }
            )
        return {
            "items": items,
            "retention_url": reverse("demo_retention"),
            "todos_url": reverse("demo_todos"),
            "versions_url": reverse("demo_versions"),
            "account_url": reverse("demo_account"),
            "reset_url": reverse("demo_reset"),
        }

    # -- versions / todos --------------------------------------------------
    def versions(self):
        rows = []
        for job in self.state["jobs"]:
            progress = self.state.get("progress", {}).get(job["id"])
            if not progress:
                continue
            ds.sync_approval(self.state, job["id"])
            progress = self.state["progress"][job["id"]]
            ds._ensure_progress_defaults(progress)
            status_label, status_tone = _status_badge(progress["status"])
            approval = _approval_view(progress)
            pending = sum(
                1
                for p in progress.get("proposals", [])
                if p["status"] in ("pending", "needs_review")
            )
            match = self.state.get("match", {}).get(job["id"], {})
            history = sorted(
                deepcopy(progress.get("version_history", [])),
                key=lambda v: v.get("saved_at", ""),
                reverse=True,
            )
            for entry in history:
                entry["status_label"] = STATUS_LABELS.get(entry.get("status", "draft"), entry.get("status", ""))
                entry["status_tone"] = STATUS_TONES.get(entry.get("status", "draft"), "neutral")
            rows.append(
                {
                    "job": deepcopy(job),
                    "resume_title": progress["resume_title"],
                    "status": progress["status"],
                    "status_label": status_label,
                    "status_tone": status_tone,
                    "saved_version": progress["saved_version"],
                    "saved_at": progress["saved_at"],
                    "dirty": progress.get("dirty", False),
                    "approval": approval,
                    "approval_history": [
                        {
                            **deepcopy(entry),
                            "status_label": "有效" if entry.get("status") == "valid" else "已失效",
                            "status_tone": "success" if entry.get("status") == "valid" else "danger",
                        }
                        for entry in progress.get("approval_history", [])
                    ],
                    "pending": pending,
                    "match_label": MATCH_LABELS.get(match.get("status", "not_started"), "尚未分析"),
                    "match_tone": MATCH_TONES.get(match.get("status", "not_started"), "neutral"),
                    "version_history": history,
                    **_job_links(job["id"]),
                    "delete_url": reverse(
                        "demo_delete", kwargs={"kind": "version", "target_id": job["id"]}
                    ),
                }
            )
        jobs_without = [
            job for job in self.state["jobs"] if job["id"] not in self.state.get("progress", {})
        ]
        counts = {
            "total": len(rows),
            "approved": sum(1 for row in rows if row["status_tone"] == "success"),
            "needs_review": sum(1 for row in rows if row["status"] == "needs_review"),
        }
        return {
            "rows": rows,
            "jobs_without": [
                {
                    "job": deepcopy(job),
                    "workspace_url": _job_href(job["id"], "demo_workspace"),
                    "match_url": _job_href(job["id"], "demo_match"),
                }
                for job in jobs_without
            ],
            "counts": counts,
        }

    def todos(self):
        items = ds.todo_items(self.state)
        reminders = [item for item in items if item["kind"] == "retention"]
        tasks = [item for item in items if item["kind"] != "retention"]
        return {
            "items": items,
            "reminders": reminders,
            "tasks": tasks,
            "count": len(items),
            "retention_url": reverse("demo_retention"),
        }

    # -- account / retention ----------------------------------------------
    def account(self):
        provider = DemoWorkspaceProvider(self.state)
        view = provider.account()
        consents = []
        for consent in self.state.get("consents", []):
            consents.append(
                {
                    **deepcopy(consent),
                    "active": consent["status"] == "active",
                    "url": reverse(
                        "demo_consent_action", kwargs={"consent_id": consent["id"]}
                    ),
                }
            )
        model = self.state["account"]["model"]
        return {
            "account": view,
            "model": deepcopy(model),
            "model_url": reverse("demo_account_model"),
            "model_test_url": reverse("demo_account_model_test"),
            "consents": consents,
            "consent_log": deepcopy(self.state.get("consent_log", [])),
            "retention_url": reverse("demo_retention"),
            "account_delete_url": reverse(
                "demo_delete", kwargs={"kind": "account", "target_id": "account"}
            ),
        }

    def retention(self):
        items = []
        for item in self.state.get("retention", []):
            target = item.get("target") or {}
            kind = target.get("kind")
            target_id = target.get("id")
            target_url = ""
            target_label = ""
            if kind == "resume" and ds.resume_by_id(self.state, target_id):
                target_url = reverse("demo_resume", kwargs={"resume_id": target_id})
                target_label = "查看原稿"
            elif kind == "fact" and ds.fact_by_id(self.state, target_id):
                target_url = reverse("demo_fact", kwargs={"fact_id": target_id})
                target_label = "查看经历"
            elif kind == "version" and ds.progress_by_job(self.state, target_id):
                target_url = _job_href(target_id, "demo_workspace")
                target_label = "查看按岗版本"
            due = item.get("status") == "due"
            if item.get("days_left") is not None and item["days_left"] <= 1:
                status_label, status_tone = "到期前 1 天提醒", "danger"
            elif item.get("days_left") is not None and item["days_left"] <= 7:
                status_label, status_tone = "到期前 7 天提醒", "warning"
            elif item.get("status") == "deleted":
                status_label, status_tone = "已删除", "neutral"
            else:
                status_label, status_tone = "计时中", "success"
            reminders = []
            for reminder in item.get("reminders", []):
                r_status = reminder.get("status")
                if r_status == "sent":
                    r_label, r_tone = "已发送", "neutral"
                elif r_status == "due":
                    r_label, r_tone = "今日触发", "danger"
                else:
                    r_label, r_tone = "尚未触发", "neutral"
                reminders.append(
                    {**reminder, "status_label": r_label, "status_tone": r_tone}
                )
            items.append(
                {
                    **deepcopy(item),
                    "status_label": status_label,
                    "status_tone": status_tone,
                    "reminders": reminders,
                    "target_url": target_url,
                    "target_label": target_label,
                    "renew_url": reverse(
                        "demo_retention_renew", kwargs={"retention_id": item["id"]}
                    ),
                    "delete_url": reverse(
                        "demo_delete",
                        kwargs={"kind": kind or "fact", "target_id": target_id or ""},
                    )
                    if kind and target_url
                    else "",
                }
            )
        items.sort(key=lambda i: (i.get("days_left") if i.get("days_left") is not None else 999, i["name"]))
        return {
            "items": items,
            "deletions": deepcopy(self.state.get("deletions", [])),
            "due_count": sum(1 for item in items if item["status"] == "due"),
            "account_delete_url": reverse(
                "demo_delete", kwargs={"kind": "account", "target_id": "account"}
            ),
        }

    def delete_impact(self, kind, target_id):
        state = self.state
        if kind == "resume":
            impact = ds.resume_delete_impact(state, target_id)
            if not impact:
                return None
            resume = impact["resume"]
            versions = []
            for version in impact["versions"]:
                approval = version.get("approval")
                versions.append(
                    {
                        "job_id": version["job_id"],
                        "job_name": version["job"]["name"] if version.get("job") else version["job_id"],
                        "resume_title": version["resume_title"],
                        "facts": version["facts"],
                        "removed_lines": version["removed_lines"],
                        "approval_label": (
                            "审批有效 → 将失效"
                            if approval and approval.get("status") == "valid"
                            else ("审批已失效" if approval else "尚未终审")
                        ),
                        "approval_tone": "danger" if approval else "neutral",
                    }
                )
            return {
                "kind": "resume",
                "kind_label": "原稿",
                "name": resume["title"],
                "exists": True,
                "sections": [
                    {
                        "title": f"将删除 {len(impact['facts'])} 项由本原稿衍生的经历事实",
                        "items": [
                            f"{fact['code']} · {fact['category']} · {fact['text']}"
                            for fact in impact["facts"]
                        ],
                        "tone": "danger",
                    },
                    {
                        "title": f"受影响按岗版本 {len(versions)} 个（清除相关内容后保留为待复核草稿）",
                        "items": [
                            f"{v['job_name']} · {v['resume_title']}：清除 {len(v['removed_lines'])} 行"
                            + ("；" + v["approval_label"] if v["approval_label"] != "尚未终审" else "")
                            for v in versions
                        ],
                        "tone": "warning",
                    },
                ],
                "points": [
                    "原稿在线副本立即清除，历史与旧下载地址不再提供内容。",
                    "受影响版本中与本原稿事实相关的内容会被清除，其余内容保留为待复核草稿。",
                    "受影响审批立即失效；未被引用的按岗版本不受影响。",
                ],
                "cancel_url": reverse("demo_resume", kwargs={"resume_id": target_id}),
                "confirm_url": reverse(
                    "demo_delete_confirm", kwargs={"kind": "resume", "target_id": target_id}
                ),
                "confirm_label": "确认删除整份原稿",
            }
        if kind == "fact":
            impact = ds.fact_impact(state, target_id)
            if not impact:
                return None
            fact = impact["fact"]
            sections = []
            if impact["versions"]:
                sections.append(
                    {
                        "title": f"受影响按岗版本 {len(impact['versions'])} 个",
                        "items": [
                            f"{v['job']['name']} · {v['resume_title']}"
                            + ("（已选用本事实）" if v["selected"] else "")
                            + (
                                "：清除 " + "、".join(f"「{line}」" for line in v["removed_lines"])
                                if v["removed_lines"]
                                else "：无匹配正文行"
                            )
                            + (
                                "；审批有效 → 将失效"
                                if v.get("approval") and v["approval"].get("status") == "valid"
                                else ("；审批已失效" if v.get("approval") else "")
                            )
                            + (
                                "；引用提案：" + "、".join(f"「{t}」" for t in v["proposal_refs"])
                                if v["proposal_refs"]
                                else ""
                            )
                            for v in impact["versions"]
                        ],
                        "tone": "warning",
                    }
                )
            else:
                sections.append(
                    {
                        "title": "当前没有按岗版本引用本事实",
                        "items": ["删除不会改变任何正文或审批，但会移除该事实及其留存计时。"],
                        "tone": "neutral",
                    }
                )
            if impact["retention"]:
                sections.append(
                    {
                        "title": "留存计时",
                        "items": ["该事实的 90 天留存记录与提醒将一并移除。"],
                        "tone": "neutral",
                    }
                )
            return {
                "kind": "fact",
                "kind_label": "经历事实",
                "name": f"{fact['code']} · {fact['text']}",
                "exists": True,
                "sections": sections,
                "points": [
                    "受影响版本中与该事实相关的内容会被清除，其余内容保留为待复核草稿。",
                    "受影响审批立即失效；未引用该事实的版本不受影响。",
                    "删除后旧链接与历史不再提供已删内容；演示仅清除当前会话状态。",
                ],
                "cancel_url": reverse("demo_fact", kwargs={"fact_id": target_id}),
                "confirm_url": reverse(
                    "demo_delete_confirm", kwargs={"kind": "fact", "target_id": target_id}
                ),
                "confirm_label": "确认删除该经历事实",
            }
        if kind == "version":
            progress = ds.progress_by_job(state, target_id)
            job = ds.job_by_id(state, target_id)
            if not progress or not job:
                return None
            approval = progress.get("approval")
            pending = [
                p for p in progress.get("proposals", []) if p["status"] in ("pending", "needs_review")
            ]
            items = [
                f"按岗简历《{progress['resume_title']}》第 {progress['saved_version']} 版草稿与全部 "
                f"{len(progress.get('proposals', []))} 条提案决定",
                "岗位与 JD 保留，不会删除岗位原文或其他岗位的版本",
                "跨岗不自动同步正文、提案或审批；其他岗位不受影响",
            ]
            if approval:
                items.append(
                    "当前审批 "
                    + ("有效 → 立即失效" if approval.get("status") == "valid" else "已失效")
                    + "，旧导出入口不可再用"
                )
            return {
                "kind": "version",
                "kind_label": "按岗简历版本",
                "name": progress["resume_title"],
                "exists": True,
                "sections": [
                    {"title": "将删除的内容", "items": items, "tone": "warning"},
                ],
                "points": [
                    "删除后在线副本与草稿立即清除；岗位与 JD 仍可用于重新建立版本。",
                    "当前演示只清除会话状态；真实账户的删除、文件清除与 30 天备份期限请在「数据与隐私」核对回执。",
                ],
                "cancel_url": _job_href(target_id, "demo_workspace"),
                "confirm_url": reverse(
                    "demo_delete_confirm", kwargs={"kind": "version", "target_id": target_id}
                ),
                "confirm_label": "确认删除该按岗版本",
            }
        if kind == "account":
            account = state["account"]
            valid_approvals = sum(
                1
                for p in state.get("progress", {}).values()
                if p.get("approval") and p["approval"].get("status") == "valid"
            )
            items = [
                f"{len(state.get('resumes', []))} 份原稿与全部历史版本",
                f"{len(state.get('facts', []))} 项经历事实与确认版本",
                f"{len(state.get('jobs', []))} 个岗位与 JD 版本",
                f"{len(state.get('progress', {}))} 份按岗简历（其中 {valid_approvals} 个有效审批将失效）",
                f"{len(state.get('consents', []))} 项模型处理授权与日志",
                "全部待办、提醒、留存计时与删除记录",
            ]
            return {
                "kind": "account",
                "kind_label": "演示账户",
                "name": f"{account['name']} · {account['email']}（虚构演示账户）",
                "exists": True,
                "sections": [
                    {"title": "将删除的全部演示数据", "items": items, "tone": "danger"},
                ],
                "points": [
                    "确认后立即清除本次浏览器会话中的全部虚构数据，旧链接不再提供内容。",
                    "真实账户与 M1 数据不在演示中，不会受影响；真实账户请在登录后的「数据与隐私」处理注销。",
                ],
                "cancel_url": reverse("demo_account"),
                "confirm_url": reverse(
                    "demo_delete_confirm", kwargs={"kind": "account", "target_id": "account"}
                ),
                "confirm_label": "确认删除演示账户数据",
            }
        return None

    def deleted(self, kind="account", name=""):
        if kind == "account":
            return {
                "kind": kind,
                "kind_label": "演示账户",
                "name": name or "林舟 · 虚构演示账户",
                "points": [
                    "演示会话中的原稿、事实、岗位、按岗版本、审批、授权与提醒已全部清除。",
                    "旧链接不再展示任何已删内容；重新开始演示会创建一份全新的虚构样本。",
                    "真实账户与真实 M1 数据未受任何影响。",
                ],
            }
        return {
            "kind": kind,
            "kind_label": kind,
            "name": name or "已删除记录",
            "points": ["该内容已删除，旧链接不再提供材料。"],
        }


__all__ = ["DemoAdapter", "DEMO_NOW"]
