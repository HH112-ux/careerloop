from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from workspace.formstyles import style_form_fields
from workspace.pdf import extract_pdf

from . import demo_state as ds
from .adapters import DemoAdapter
from .providers import RealWorkspaceProvider


# ---------------------------------------------------------------------------
# Real workspace (M1–M6 backend integration)
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def home(request):
    if request.user.is_authenticated:
        summary = RealWorkspaceProvider(request.user).summary()
        task = _real_task(summary)
        return render(
            request,
            "product/dashboard_real.html",
            {"summary": summary, "task": task, "kind": "dashboard"},
        )
    state = ds.get_state(request)
    if state.get("account_deleted") and not state.get("jobs"):
        return redirect("demo_deleted")
    return render(request, "product/demo/dashboard.html", DemoAdapter(state).dashboard())


def _real_task(summary):
    steps = []
    has_resume = bool(summary.resumes)
    has_facts = bool(summary.facts)
    has_jobs = bool(summary.jobs)
    steps.append(
        {
            "key": "resume",
            "number": "01",
            "label": "放入现有简历",
            "status": "done" if has_resume else "current",
            "status_label": "已完成" if has_resume else "进行中",
            "summary": (
                f"已放入 {len(summary.resumes)} 份真实简历"
                if has_resume
                else "还没有真实简历；粘贴正文或上传文本型 PDF"
            ),
            "url": reverse("resumes") if has_resume else reverse("new_resume"),
            "is_current": not has_resume,
        }
    )
    steps.append(
        {
            "key": "facts",
            "number": "02",
            "label": "确认真实经历",
            "status": (
                "done"
                if has_facts and any(i.status == "已确认" for i in summary.facts)
                else ("current" if has_resume else "todo")
            )
            if has_facts
            else ("current" if has_resume else "todo"),
            "status_label": "已完成" if (has_facts and any(i.status == "已确认" for i in summary.facts)) else ("进行中" if has_resume else "未开始"),
            "summary": (
                f"已确认 {sum(1 for i in summary.facts if i.status == '已确认')} 项 · 共 {len(summary.facts)} 项"
                if has_facts
                else ("放入简历后逐项提取并确认" if has_resume else "先放入简历")
            ),
            "url": reverse("facts:index"),
            "is_current": has_resume and not has_facts,
        }
    )
    steps.append(
        {
            "key": "job",
            "number": "03",
            "label": "选定目标岗位",
            "status": "done" if has_jobs else ("current" if has_resume else "todo"),
            "status_label": "已完成" if has_jobs else ("进行中" if has_resume else "未开始"),
            "summary": (
                f"已保存 {len(summary.jobs)} 个目标岗位"
                if has_jobs
                else ("手贴一份 JD，链接可留空" if has_resume else "完成简历后添加目标岗位")
            ),
            "url": reverse("jobs") if has_jobs else reverse("new_job"),
            "is_current": has_resume and not has_jobs,
        }
    )
    for number, key, label, route, description in (
        ("04", "match", "看匹配与证据", "matching:index", "核对版本、已选事实与授权，查看匹配报告"),
        ("05", "workspace", "审核逐条改写", "rewriting:index", "从有效匹配报告进入岗位工作台，逐条审核提案"),
        ("06", "review", "终审并导出", "rewriting:versions", "查看按岗版本中心，核对正文并终审、下载同版中文 PDF"),
    ):
        steps.append(
            {
                "key": key,
                "number": number,
                "label": label,
                "status": "todo",
                "status_label": "进入",
                "summary": description,
                "url": reverse(route),
                "is_current": False,
            }
        )
    current_step = next((step for step in steps if step["is_current"]), steps[-1])
    return {
        "steps": steps,
        "current_step": current_step,
        "primary": {
            "label": summary.next_step.label,
            "url": summary.next_step.url,
        },
        "headline": summary.next_step.title,
        "outcome": summary.next_step.description,
        "recent_change": (
            f"最近更新：{summary.next_step.title}"
            if has_resume or has_jobs or has_facts
            else "尚无真实数据；先从第一份简历开始。"
        ),
        "boundary_note": summary.boundary_note,
        "modules": summary.modules,
        "resume_label": summary.resumes[0].title if has_resume else "尚未放入简历",
        "job_label": (
            f"{summary.jobs[0].title}" if has_jobs else "尚未选定目标岗位"
        ),
        "all_done": False,
        "is_real": True,
    }


@never_cache
def account_settings(request):
    account = RealWorkspaceProvider(request.user).account()
    return render(request, "product/account_real.html", {"account": account})


@never_cache
def privacy(request):
    return render(request, "product/privacy.html", {"username": request.user.get_username()})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def password_change(request):
    form = style_form_fields(PasswordChangeForm(request.user, request.POST or None))
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "登录密码已更新。其他已登录会话会在下次验证时失效。")
        return redirect("account_settings")
    return render(request, "product/password_change.html", {"form": form})


# ---------------------------------------------------------------------------
# Demo workspace helpers
# ---------------------------------------------------------------------------


def _demo(request):
    state = ds.get_state(request)
    return state, DemoAdapter(state)


def _save(request, state):
    ds.save_state(request, state)


def _found(value, error="内容不存在或已删除。"):
    if value is None:
        raise Http404(error)
    return value


def _redirect_after_job_select(request, job_id, default="demo_discover"):
    target = request.POST.get("next", "")
    if target == "match":
        return redirect("demo_match", job_id=job_id)
    if target == "workspace":
        return redirect("demo_workspace", job_id=job_id)
    if target == "review":
        return redirect("demo_review", job_id=job_id)
    if target == "job":
        return redirect("demo_job", job_id=job_id)
    return redirect(default)


# ---------------------------------------------------------------------------
# Demo: dashboard, resumes
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_dashboard(request):
    state, adapter = _demo(request)
    if state.get("account_deleted") and not state.get("jobs"):
        return redirect("demo_deleted")
    return render(request, "product/demo/dashboard.html", adapter.dashboard())


@login_not_required
@require_POST
def demo_reset(request):
    state = ds.reset_state(request)
    messages.success(request, "演示数据已重置为初始虚构样本（林舟 / A–D 岗）。")
    return redirect("demo_dashboard")


@login_not_required
@require_POST
def demo_start_fresh(request):
    state = ds.blank_state()
    _save(request, state)
    messages.success(
        request,
        "已从空白工作台开始。先放入一份现有简历，再逐步确认真实经历。",
    )
    return redirect("demo_dashboard")


@login_not_required
@require_POST
def demo_load_sample_resume(request):
    state, _adapter = _demo(request)
    resume, message = ds.load_sample_resume(state)
    _save(request, state)
    if resume:
        messages.success(
            request,
            "示例简历已放入并生成待确认经历草稿。请逐项核对是否真实做过。",
        )
    else:
        messages.error(request, message)
    return redirect("demo_facts")


@login_not_required
@require_POST
def demo_load_sample_jobs(request):
    state, _adapter = _demo(request)
    ok, message = ds.load_sample_jobs(state)
    _save(request, state)
    (messages.success if ok else messages.info)(request, message)
    return redirect("demo_discover")


@login_not_required
@never_cache
def demo_scenarios(request):
    state, adapter = _demo(request)
    context = adapter.scenarios()
    overview = adapter.task_overview()
    context.update(
        {
            "steps": overview["steps"],
            "task": overview["task"],
            "primary": overview["primary"],
            "outcome": overview["outcome"],
        }
    )
    return render(request, "product/demo/scenarios.html", context)


@login_not_required
@never_cache
def demo_resumes(request):
    state, adapter = _demo(request)
    return render(request, "product/demo/resumes.html", adapter.resumes())


@login_not_required
@never_cache
def demo_resume(request, resume_id):
    state, adapter = _demo(request)
    context = _found(adapter.resume(resume_id))
    return render(request, "product/demo/resume_detail.html", context)


@login_not_required
@never_cache
def demo_resume_original(request, resume_id):
    state, adapter = _demo(request)
    context = _found(adapter.resume_original(resume_id))
    return render(request, "product/demo/resume_original.html", context)


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def demo_resume_import(request):
    state, adapter = _demo(request)
    context = adapter.resume_import()
    if request.method == "POST":
        title = request.POST.get("title", "")
        text = request.POST.get("text", "")
        upload = request.FILES.get("pdf")
        error = ""
        if bool(upload) == bool(text.strip()):
            error = "请选择一种导入方式：上传文本型 PDF，或粘贴非空简历文本。"
        if upload:
            try:
                extracted = extract_pdf(upload)
            except ValidationError as exc:
                error = "；".join(exc.messages)
            else:
                if error:
                    extracted = ""
                resume, message = ds.add_resume(
                    state,
                    title,
                    extracted,
                    original_name=upload.name,
                    source_type="PDF 示例原稿（虚构演示）",
                )
                if not resume:
                    error = message
                else:
                    _save(request, state)
                    messages.success(
                        request,
                        f"{message} 下一步：逐项确认真实经历。",
                    )
                    return redirect("demo_facts")
        elif text.strip():
            resume, message = ds.add_resume(
                state,
                title,
                text,
                original_name="粘贴文本（虚构演示）",
                source_type="粘贴文本",
            )
            if not resume:
                error = message
            else:
                _save(request, state)
                messages.success(request, f"{message} 下一步：逐项确认真实经历。")
                return redirect("demo_facts")
        context.update(
            {
                "form": {"title": title, "text": text},
                "error": error or "导入未完成，请检查输入。",
            }
        )
    else:
        context.update({"form": {"title": "", "text": ""}, "error": ""})
    context["back_url"] = reverse("demo_resumes")
    return render(request, "product/demo/resume_import.html", context)


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def demo_resume_edit(request, resume_id):
    state, adapter = _demo(request)
    context = _found(adapter.resume_edit(resume_id))
    if request.method == "POST":
        text = request.POST.get("text", "")
        version = request.POST.get("version", "")
        ok, message = ds.edit_resume(state, resume_id, text, version)
        if ok:
            _save(request, state)
            messages.success(request, message)
            return redirect("demo_resume", resume_id=resume_id)
        context = _found(adapter.resume_edit(resume_id))
        context.update({"text": text, "error": message})
    else:
        context["error"] = ""
    return render(request, "product/demo/resume_edit.html", context)


# ---------------------------------------------------------------------------
# Demo: facts
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_facts(request):
    state, adapter = _demo(request)
    category = request.GET.get("category", "")
    return render(request, "product/demo/facts.html", adapter.facts(category))


@login_not_required
@never_cache
def demo_fact(request, fact_id):
    state, adapter = _demo(request)
    context = _found(adapter.fact(fact_id))
    return render(request, "product/demo/fact_detail.html", context)


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def demo_fact_add(request):
    state, adapter = _demo(request)
    context = adapter.fact_add()
    if request.method == "POST":
        category = request.POST.get("category", "")
        text = request.POST.get("text", "")
        ok, message = ds.add_fact(state, category, text)
        if ok:
            new_fact = state["facts"][-1]
            _save(request, state)
            messages.success(request, message)
            return redirect("demo_fact", fact_id=new_fact["id"])
        context.update(
            {"form": {"category": category, "text": text}, "error": message}
        )
    else:
        context.update({"form": {"category": "个人贡献", "text": ""}, "error": ""})
    return render(request, "product/demo/fact_add.html", context)


@login_not_required
@require_POST
def demo_fact_action(request, fact_id):
    state, _adapter = _demo(request)
    fact = ds.fact_by_id(state, fact_id)
    if not fact:
        raise Http404("事实不存在或已删除。")
    action = request.POST.get("action", "")
    if action == "confirm":
        ok, message = ds.confirm_fact(state, fact_id)
    elif action == "withdraw":
        ok, message = ds.withdraw_fact(state, fact_id)
    elif action == "edit":
        ok, message = ds.edit_fact(
            state,
            fact_id,
            request.POST.get("category", ""),
            request.POST.get("text", ""),
        )
    elif action == "split":
        ok, message = ds.split_fact(
            state,
            fact_id,
            request.POST.get("category", fact["category"]),
            request.POST.get("text", fact["text"]),
            request.POST.get("second_category", ""),
            request.POST.get("second_text", ""),
        )
    elif action == "select":
        ok, message = ds.toggle_fact_selection(
            state, fact_id, request.POST.get("job_id", ""), True
        )
    elif action == "unselect":
        ok, message = ds.toggle_fact_selection(
            state, fact_id, request.POST.get("job_id", ""), False
        )
    else:
        ok, message = False, "未知操作。"
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    nxt = request.POST.get("next", "")
    if ok and nxt == "match" and request.POST.get("job_id"):
        return redirect("demo_match", job_id=request.POST.get("job_id"))
    if ok and nxt in ("next_fact", "list"):
        remaining = [
            item
            for item in state.get("facts", [])
            if item["status"] != "confirmed" and not item.get("conflict_with")
        ]
        if remaining:
            if nxt == "list":
                messages.info(
                    request,
                    f"已确认此项，还剩 {len(remaining)} 项待确认。",
                )
                return redirect("demo_facts")
            messages.info(
                request,
                f"已确认此项，继续核对下一项（剩余 {len(remaining)} 项待确认）。",
            )
            return redirect("demo_fact", fact_id=remaining[0]["id"])
        messages.info(request, "待确认的经历已全部处理，下一步：选定目标岗位。")
        return redirect("demo_discover")
    if ok and action == "confirm" and not nxt:
        remaining = [
            item
            for item in state.get("facts", [])
            if item["status"] != "confirmed" and not item.get("conflict_with")
        ]
        if remaining:
            messages.info(
                request,
                f"已确认此项，继续核对下一项（剩余 {len(remaining)} 项待确认）。",
            )
            return redirect("demo_fact", fact_id=remaining[0]["id"])
        messages.info(request, "待确认的经历已全部处理，下一步：选定目标岗位。")
        return redirect("demo_discover")
    return redirect("demo_fact", fact_id=fact_id)


# ---------------------------------------------------------------------------
# Demo: discovery and jobs
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_discover(request):
    state, adapter = _demo(request)
    return render(
        request,
        "product/demo/discover.html",
        adapter.discover(request.GET.get("job")),
    )


@login_not_required
@require_POST
def demo_discover_parse(request):
    state, _adapter = _demo(request)
    description = request.POST.get("description", "")
    state["intent"]["description"] = description.strip()
    if not ds.consent_active(state, "intent"):
        _save(request, state)
        messages.error(
            request,
            "意向解析授权已撤回或未授权：未发送意向文字，本地已输入内容已保留。"
            "请到“账户与授权”重新授权后再解析。",
        )
        return redirect("demo_discover")
    result = ds.parse_intent(state, description)
    _save(request, state)
    if state["intent"].get("parsed"):
        messages.info(request, result)
    else:
        messages.error(request, result)
    return redirect("demo_discover")


@login_not_required
@require_POST
def demo_discover_confirm(request):
    state, _adapter = _demo(request)
    result = ds.confirm_intent(state, request.POST)
    _save(request, state)
    messages.success(request, result)
    return redirect("demo_discover")


@login_not_required
@require_POST
def demo_source_action(request, source_id):
    state, _adapter = _demo(request)
    action = request.POST.get("action", "")
    result = ds.retry_source(state, source_id, action)
    _save(request, state)
    messages.info(request, result)
    return redirect("demo_discover")


@login_not_required
@never_cache
@require_http_methods(["GET", "POST"])
def demo_job_new(request):
    state, adapter = _demo(request)
    if request.method == "POST":
        title = request.POST.get("title", "")
        company = request.POST.get("company", "")
        link = request.POST.get("link", "")
        text = request.POST.get("text", "")
        job, message = ds.add_manual_job(state, title, company, link, text)
        if job:
            _save(request, state)
            messages.success(request, message)
            return redirect("demo_job", job_id=job["id"])
        context = {
            "back_url": reverse("demo_discover"),
            "error": message,
            "form": {"title": title, "company": company, "link": link, "text": text},
        }
    else:
        context = {
            "back_url": reverse("demo_discover"),
            "error": "",
            "form": {"title": "", "company": "", "link": "", "text": ""},
        }
    return render(request, "product/demo/job_new.html", context)


@login_not_required
@never_cache
def demo_job(request, job_id):
    state, adapter = _demo(request)
    version = request.GET.get("version")
    context = _found(adapter.job(job_id, version))
    return render(request, "product/demo/job_detail.html", context)


@login_not_required
@require_POST
def demo_job_select(request, job_id):
    state, _adapter = _demo(request)
    result = ds.select_job(state, job_id)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    _save(request, state)
    messages.success(request, result)
    return _redirect_after_job_select(request, job_id)


@login_not_required
@require_POST
def demo_job_parse_edit(request, job_id, item_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    ok, message = ds.edit_job_parse(
        state,
        job_id,
        item_id,
        request.POST.get("kind", ""),
        request.POST.get("label", ""),
        request.POST.get("quote", ""),
    )
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_job", job_id=job_id)


@login_not_required
@require_POST
def demo_job_new_version(request, job_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    ok, message = ds.update_job_version(state, job_id, request.POST.get("text", ""))
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_job", job_id=job_id)


# ---------------------------------------------------------------------------
# Demo: match and questions
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_match(request, job_id):
    state, adapter = _demo(request)
    context = _found(adapter.match(job_id))
    return render(request, "product/demo/match.html", context)


@login_not_required
@require_POST
def demo_match_analyze(request, job_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    ok, message = ds.run_match(state, job_id)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_match", job_id=job_id)


@login_not_required
@require_POST
def demo_question_action(request, job_id, question_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    action = request.POST.get("action", "")
    if action == "answer":
        ok, message = ds.answer_question(
            state, job_id, question_id, request.POST.get("answer", "")
        )
    elif action == "skip":
        ok, message = ds.skip_question(state, job_id, question_id)
    elif action == "reopen":
        ok, message = ds.reopen_question(state, job_id, question_id)
    else:
        ok, message = False, "未知操作。"
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_match", job_id=job_id)


# ---------------------------------------------------------------------------
# Demo: rewrite workspace
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_workspace(request, job_id):
    state, adapter = _demo(request)
    context = _found(adapter.workspace(job_id, request.GET.get("p")))
    return render(request, "product/demo/workspace.html", context)


@login_not_required
@require_POST
def demo_workspace_action(request, job_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    action = request.POST.get("action", "")
    if action == "undo":
        ok, message = ds.undo_last(state, job_id)
    elif action == "save":
        ok, message = ds.save_workspace(state, job_id)
    elif action == "discard":
        ok, message = ds.discard_workspace(state, job_id)
    else:
        ok, message = ds.apply_proposal(
            state,
            job_id,
            request.POST.get("proposal_id", ""),
            action,
            request.POST.get("edited_text", ""),
        )
    if action == "discard" and ok:
        _save(request, state)
        messages.info(request, message)
    else:
        _save(request, state)
        (messages.success if ok else messages.error)(request, message)
    if action == "save" and ok:
        progress = state.get("progress", {}).get(job_id) or {}
        remaining = [
            p
            for p in progress.get("proposals", [])
            if p.get("status") in ("pending", "needs_review")
        ]
        if not remaining:
            messages.info(
                request,
                f"已保存为第 {progress.get('saved_version', 1)} 版。下一步：终审并导出同版 PDF。",
            )
            return redirect("demo_review", job_id=job_id)
    return redirect("demo_workspace", job_id=job_id)


# ---------------------------------------------------------------------------
# Demo: review, preview, export
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_review(request, job_id):
    state, adapter = _demo(request)
    context = _found(adapter.review(job_id))
    return render(request, "product/demo/review.html", context)


@login_not_required
@require_POST
def demo_review_approve(request, job_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    acknowledged = bool(request.POST.get("ack_conflict"))
    ok, message = ds.approve_version(state, job_id, acknowledged)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_review", job_id=job_id)


@login_not_required
@require_POST
def demo_review_invalidate(request, job_id):
    state, _adapter = _demo(request)
    if not ds.job_by_id(state, job_id):
        raise Http404("岗位不存在。")
    ok, message = ds.invalidate_demo(state, job_id)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_review", job_id=job_id)


@login_not_required
@never_cache
def demo_preview(request, job_id):
    state, adapter = _demo(request)
    context = _found(adapter.preview(job_id))
    return render(request, "product/demo/preview.html", context)


@login_not_required
@never_cache
def demo_export(request, job_id):
    state, adapter = _demo(request)
    context = _found(adapter.export(job_id))
    if not context.get("allowed"):
        messages.error(request, context.get("reason") or "当前版本不能导出。")
        return redirect("demo_review", job_id=job_id)
    return render(request, "product/demo/export.html", context)


# ---------------------------------------------------------------------------
# Demo: versions, todos, account, retention, deletion
# ---------------------------------------------------------------------------


@login_not_required
@never_cache
def demo_versions(request):
    state, adapter = _demo(request)
    return render(request, "product/demo/versions.html", adapter.versions())


@login_not_required
@never_cache
def demo_todos(request):
    state, adapter = _demo(request)
    return render(request, "product/demo/todos.html", adapter.todos())


@login_not_required
@never_cache
def demo_account(request):
    state, adapter = _demo(request)
    return render(request, "product/demo/account.html", adapter.account())


@login_not_required
@require_POST
def demo_account_model(request):
    state, _adapter = _demo(request)
    ok, message = ds.update_model(
        state,
        request.POST.get("base_url", ""),
        request.POST.get("model", ""),
        bool(request.POST.get("enabled")),
    )
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_account")


@login_not_required
@require_POST
def demo_account_model_test(request):
    state, _adapter = _demo(request)
    ok, message = ds.test_model(state)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_account")


@login_not_required
@require_POST
def demo_consent_action(request, consent_id):
    state, _adapter = _demo(request)
    action = request.POST.get("action", "")
    ok, message = ds.set_consent(state, consent_id, action)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_account")


@login_not_required
@never_cache
def demo_retention(request):
    state, adapter = _demo(request)
    return render(request, "product/demo/retention.html", adapter.retention())


@login_not_required
@require_POST
def demo_retention_renew(request, retention_id):
    state, _adapter = _demo(request)
    ok, message = ds.renew_retention(state, retention_id)
    _save(request, state)
    (messages.success if ok else messages.error)(request, message)
    return redirect("demo_retention")


@login_not_required
@never_cache
def demo_delete(request, kind, target_id):
    state, adapter = _demo(request)
    context = _found(adapter.delete_impact(kind, target_id))
    return render(request, "product/demo/delete_impact.html", context)


@login_not_required
@require_POST
def demo_delete_confirm(request, kind, target_id):
    state, adapter = _demo(request)
    if kind == "account":
        if not adapter.delete_impact("account", "account"):
            raise Http404("账户不存在。")
        name = f"{state['account']['name']} · {state['account']['email']}"
        state["account_deleted"] = True
        state["resumes"] = []
        state["facts"] = []
        state["jobs"] = []
        state["progress"] = {}
        state["match"] = {}
        state["questions"] = {}
        state["sources"] = []
        state["consents"] = []
        state["consent_log"] = []
        state["retention"] = []
        state["intent"].update(
            {"description": "", "conditions": [], "parsed": False, "confirmed": False}
        )
        state["selected_job"] = None
        state.setdefault("deletions", []).insert(
            0,
            {
                "kind": "account",
                "name": name,
                "time": ds.DEMO_NOW,
                "detail": "演示账户数据已由用户确认删除；当前浏览器会话中的虚构数据已清空。",
                "tone": "danger",
            },
        )
        _save(request, state)
        context = DemoAdapter(state).deleted("account", name)
        return render(request, "product/demo/deleted.html", context)
    if kind == "resume":
        if not ds.resume_delete_impact(state, target_id):
            raise Http404("原稿不存在或已删除。")
        ok, message = ds.delete_resume(state, target_id)
        _save(request, state)
        (messages.success if ok else messages.error)(request, message)
        return redirect("demo_resumes")
    if kind == "fact":
        if not ds.fact_by_id(state, target_id):
            raise Http404("事实不存在或已删除。")
        ok, message = ds.delete_fact(state, target_id)
        _save(request, state)
        (messages.success if ok else messages.error)(request, message)
        return redirect("demo_facts")
    if kind == "version":
        ok, message, _had_valid = ds.delete_version(state, target_id)
        if not ok:
            raise Http404(message)
        _save(request, state)
        messages.success(request, message)
        return redirect("demo_versions")
    raise Http404("未知删除对象。")


@login_not_required
@never_cache
def demo_deleted(request):
    state = ds.get_state(request)
    if not state.get("account_deleted"):
        return redirect("demo_dashboard")
    context = DemoAdapter(state).deleted(
        "account",
        f"{state['account']['name']} · {state['account']['email']}",
    )
    return render(request, "product/demo/deleted.html", context)
