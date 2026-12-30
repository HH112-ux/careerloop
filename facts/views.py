from django.contrib import messages
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from retention.lifecycle import active, lock_owner
from workspace.discovery.jobs import permitted_job_history
from workspace.formstyles import style_form_fields
from workspace.models import JobVersion, ResumeVersion

from .extraction import ParseError, active_config, candidates, extract, scope_for
from .forms import DraftForm, SelectionForm, SplitForm
from .models import Category, Fact, ParseConsent, Selection
from .services import StaleVersion, append_version, change_fact, current_versions


@never_cache
@require_GET
def index(request):
    sources = ResumeVersion.objects.filter(record__in=active(request.user.pk, "resume")).select_related("record").defer("text")
    versions = current_versions(request.user).defer("fact__source__text")
    category = request.GET.get("category")
    if category in Category.values:
        versions = versions.filter(category=category)
    return render(request, "facts/index.html", {
        "kind": "facts", "sources": sources.order_by("-created_at"), "versions": versions,
        "category": category, "categories": Category.choices,
    })


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def source(request, pk):
    resume = get_object_or_404(ResumeVersion.objects.select_related("record"), pk=pk,
                               record__in=active(request.user.pk, "resume"))
    action = request.POST.get("action")
    form = DraftForm(request.POST if action == "manual" else None)
    if request.method == "POST":
        try:
            if action == "manual":
                if form.is_valid():
                    with transaction.atomic():
                        lock_owner(request.user.pk)
                        get_object_or_404(active(request.user.pk, "resume"), pk=resume.record_id)
                        fact = Fact.objects.create(source=resume, origin="manual")
                        append_version(fact, **form.cleaned_data)
                    return redirect("facts:detail", pk=fact.pk)
            elif action == "revoke":
                ParseConsent.objects.filter(source=resume).delete()
                messages.success(request, "已撤回本版授权。本地档案保留，已发出的内容无法追回。")
                return redirect("facts:source", pk)
            elif action in ("authorize", "retry", "local"):
                count = extract(request.user, resume, action, request.POST)
                messages.success(request, f"新增 {count} 项待确认草稿。已提取的行不会重复创建或覆盖。")
                return redirect("facts:source", pk)
            else:
                raise Http404
        except ParseError as exc:
            messages.error(request, f"原稿已保存，本次解析未完成。{exc} 可重试或手动补充。")
        except DatabaseError:
            messages.error(request, "本次输入未保存。请复制后重试。")
    config = active_config(request.user)
    consent = ParseConsent.objects.filter(source=resume).first()
    scope = scope_for(resume, config)
    return render(request, "facts/source.html", {
        "kind": "facts", "resume": resume, "form": style_form_fields(form), "config": config, "scope": scope,
        "consent": consent, "rows": candidates(resume) if config else {},
        "versions": current_versions(request.user).filter(fact__source=resume).defer("fact__source__text"),
    })


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def detail(request, pk):
    version = get_object_or_404(current_versions(request.user), fact_id=pk)
    fact = version.fact
    action = request.POST.get("action")
    if request.method == "POST" and action in ("split", "edit") and request.POST.get("version") != str(version.pk):
        return HttpResponse("经历已变更，请刷新后重新核对。", status=409)
    initial = {"category": version.category, "text": version.text}
    edit = DraftForm(request.POST if action == "edit" else None, initial=initial)
    split = SplitForm(request.POST if action == "split" else None, initial=initial, auto_id="split_%s")
    select = SelectionForm(request.user, request.POST if action == "select" else None)
    if request.method == "POST":
        form = {"edit": edit, "split": split, "select": select}.get(action)
        if not form or form.is_valid():
            try:
                change_fact(request.user, pk, int(request.POST.get("version", "")), action,
                            form.cleaned_data if form else {"reference": request.POST.get("reference", "")})
            except (ValueError, StaleVersion):
                messages.error(request, "状态已改变，操作未保存。请复制未保存的内容并刷新核对。")
            except DatabaseError:
                messages.error(request, "本次输入未保存。请复制后重试。")
            else:
                messages.success(request, {
                    "remove": "已取消选用。",
                    "select": "已选用此确认版。", "withdraw": "已撤回，原引用失效。",
                    "edit": "已保存修正版，请重新确认。", "confirm": "已确认，可按岗选用。",
                    "split": "已拆为两项待确认草稿，可在来源页逐项核对。",
                }[action])
                return redirect("facts:detail", pk)
    references = Selection.objects.filter(
        jd__record__user=request.user, resume__record__user=request.user,
    ).select_related("resume__record").defer("resume__text").prefetch_related(
        Prefetch("jd", queryset=permitted_job_history(request.user).only("title", "company", "number"),
                 to_attr="visible_jd"),
    ).annotate(
        newer_jd=Exists(JobVersion.objects.filter(record_id=OuterRef("jd__record_id"),
                                                  number__gt=OuterRef("jd__number"))),
        newer_resume=Exists(ResumeVersion.objects.filter(record_id=OuterRef("resume__record_id"),
                                                         number__gt=OuterRef("resume__number"))),
    )
    history = fact.versions.prefetch_related(Prefetch("selections", queryset=references))
    return render(request, "facts/detail.html", {
        "kind": "facts", "fact": fact, "version": version, "history": history,
        "edit": style_form_fields(edit), "split": style_form_fields(split),
        "select": style_form_fields(select),
        "expected": request.POST.get("version", version.pk),
    })
