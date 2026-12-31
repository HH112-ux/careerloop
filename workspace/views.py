from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import UserCreationForm
from django.db import transaction
from django.db.models import F, Prefetch
from django.http import HttpResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from retention.lifecycle import active, lock_owner, touch
from .discovery.jobs import evaluate, freshness, visible_jobs
from .discovery.refresh import current
from .discovery.source import allowed, permission_for
from .formstyles import style_form_fields
from .forms import ConfigForm, ImportForm, JobForm, TextForm
from .models import Job, JobVersion, ModelConfig, Resume, ResumeVersion
from .probe import probe


class StyledLoginView(auth_views.LoginView):
    """Django's LoginView with Basecoat classes on its built-in form widgets."""

    def get_form(self, form_class=None):
        return style_form_fields(super().get_form(form_class))


@login_not_required
@sensitive_post_parameters()
def register(request):
    if request.user.is_authenticated:
        return redirect("resumes")
    form = style_form_fields(UserCreationForm(request.POST if request.method == "POST" else None))
    if form.is_valid():
        login(request, form.save())
        return redirect("resumes")
    return render(request, "account.html", {"form": form, "signup": True})


@never_cache
@sensitive_post_parameters()
def model_settings(request):
    config = ModelConfig.objects.filter(user=request.user).first() or ModelConfig(user=request.user)
    form = style_form_fields(ConfigForm(request.POST if request.method == "POST" else None, instance=config))
    if form.is_valid():
        if key := form.cleaned_data["api_key"]:
            config.encrypted_key = Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(key.encode()).decode()
        elif form.cleaned_data["clear_key"]:
            config.encrypted_key = ""
        if config.pk:
            fields = ["base_url", "model", "enabled", "encrypted_key"]
            if {"base_url", "model", "enabled"}.intersection(form.changed_data):
                config.intent_scope = ""
                config.consent_revision = F("consent_revision") + 1
                fields.extend(["intent_scope", "consent_revision"])
            config.save(update_fields=fields)
        else:
            form.save()
        messages.success(request, "模型设置已保存。")
        if request.POST.get("action") == "test":
            ok, status = probe(config)
            (messages.success if ok else messages.error)(request, status)
        return redirect("settings")
    return render(request, "settings.html", {"form": form, "has_key": bool(config.encrypted_key)})


@never_cache
def records(request, kind):
    version_model = ResumeVersion if kind == "resume" else JobVersion
    newest = version_model.objects.defer("text")[:1]
    owned = active(request.user.pk, "resume") if kind == "resume" else visible_jobs(request.user)
    records = owned.prefetch_related(
        Prefetch("versions", queryset=newest, to_attr="latest_versions")
    )
    if kind == "job":
        for job in records:
            job.status = freshness(job)
    return render(request, "records.html", {"records": records, "kind": kind})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def editor(request, kind, pk=None):
    is_resume = kind == "resume"
    model = Resume if is_resume else Job
    owned = active(request.user.pk, "resume") if is_resume else model.objects.filter(user=request.user)
    if not is_resume:
        owned = owned.filter(source="")
    record = get_object_or_404(owned, pk=pk) if pk is not None else None
    latest = record.versions.first() if record else None
    form_type = (TextForm if record else ImportForm) if is_resume else JobForm
    initial = {k: getattr(latest, k) for k in form_type.base_fields} if latest else {}
    form = style_form_fields(form_type(request.POST if request.method == "POST" else None, request.FILES or None, initial=initial))
    if form.is_valid():
        data = form.cleaned_data.copy()
        with transaction.atomic():
            lock_owner(request.user.pk)
            if record:
                record = get_object_or_404(owned.select_for_update(), pk=pk)
                latest = record.versions.first()
                if request.POST.get("version") != str(latest.number):
                    if is_resume:
                        return HttpResponse("原稿已变更，请刷新后重新核对。", status=409)
                    form.add_error(None, "已有新版本。请先复制未保存的内容，再刷新核对。")
            else:
                record = model(user=request.user)
                if is_resume:
                    record.title = data.pop("title")
                    record.original = data.pop("pdf")
            if not form.errors:
                if is_resume and latest and data["text"] != latest.text:
                    touch(request.user.pk, "resume", record)
                record.save()
                record.versions.create(number=latest.number + 1 if latest else 1, **data)
                messages.success(request, "已保存新版本。" if latest else "已保存第 1 版。")
                return redirect(kind, pk=record.pk)
    return render(request, "editor.html", {
        "form": form, "record": record, "kind": kind,
        "version": request.POST.get("version") if form.is_bound else getattr(latest, "number", None),
    })


@never_cache
def detail(request, kind, pk, number=None):
    model = Resume if kind == "resume" else Job
    rows = active(request.user.pk, "resume") if kind == "resume" else model.objects.all()
    record = get_object_or_404(rows, user=request.user, pk=pk)
    status = None
    can_match = False
    if kind == "job" and record.source:
        if not allowed(record.source, "display", "store"):
            raise Http404
        status = freshness(record)
        can_match = status == "已核验" and allowed(record.source, "analysis")
    elif kind == "job":
        can_match = True
    versions = record.versions.all()
    version = get_object_or_404(versions, number=number) if number is not None else versions.first()
    intent = current(request.user.pk) if status else None
    return render(request, "detail.html", {
        "kind": kind, "record": record, "version": version,
        "source_status": status,
        "source_permission": permission_for(record.source) if status else None,
        "can_match": can_match,
        "condition_result": evaluate(intent.conditions, version.metadata) if intent else None,
        "intent": intent,
        "numbers": versions.values_list("number", flat=True),
    })


@never_cache
def original(request, pk):
    record = get_object_or_404(active(request.user.pk, "resume").exclude(original=""), pk=pk)
    try:
        with record.original.open("rb") as source:
            return HttpResponse(source.read(), content_type="application/pdf", headers={
                "Content-Disposition": 'attachment; filename="resume.pdf"',
            })
    except FileNotFoundError:
        raise Http404 from None


@require_http_methods(["GET", "POST"])
def delete_job(request, pk):
    job = get_object_or_404(Job, user=request.user, pk=pk, source="")
    if request.method == "POST":
        with transaction.atomic():
            job = get_object_or_404(Job.objects.select_for_update(), user=request.user, pk=pk)
            if request.POST.get("version") == str(job.versions.first().number):
                job.delete()
                messages.success(request, "岗位及全部 JD 版本已删除。")
                return redirect("jobs")
            messages.error(request, "岗位版本已更新，请重新确认。")
    return render(request, "delete.html", {"job": job, "kind": "job", "version": job.versions.first()})
