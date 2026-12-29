from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import UserCreationForm
from django.db import transaction
from django.db.models import Prefetch
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .forms import ConfigForm, ImportForm, JobForm, TextForm
from .models import Job, JobVersion, ModelConfig, Resume, ResumeVersion
from .probe import probe


@login_not_required
@sensitive_post_parameters()
def register(request):
    if request.user.is_authenticated:
        return redirect("resumes")
    form = UserCreationForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        login(request, form.save())
        return redirect("resumes")
    return render(request, "account.html", {"form": form, "signup": True})


@never_cache
@sensitive_post_parameters()
def model_settings(request):
    config = ModelConfig.objects.filter(user=request.user).first() or ModelConfig(user=request.user)
    form = ConfigForm(request.POST if request.method == "POST" else None, instance=config)
    if form.is_valid():
        if key := form.cleaned_data["api_key"]:
            config.encrypted_key = Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(key.encode()).decode()
        elif form.cleaned_data["clear_key"]:
            config.encrypted_key = ""
        form.save()
        messages.success(request, "模型设置已保存。")
        if request.POST.get("action") == "test":
            ok, status = probe(config)
            (messages.success if ok else messages.error)(request, status)
        return redirect("settings")
    return render(request, "settings.html", {"form": form, "has_key": bool(config.encrypted_key)})


@never_cache
def records(request, kind):
    model = Resume if kind == "resume" else Job
    version_model = ResumeVersion if kind == "resume" else JobVersion
    newest = version_model.objects.defer("text")[:1]
    records = model.objects.filter(user=request.user).prefetch_related(
        Prefetch("versions", queryset=newest, to_attr="latest_versions")
    )
    return render(request, "records.html", {"records": records, "kind": kind})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def editor(request, kind, pk=None):
    is_resume = kind == "resume"
    model = Resume if is_resume else Job
    owned = model.objects.filter(user=request.user)
    record = get_object_or_404(owned, pk=pk) if pk is not None else None
    latest = record.versions.first() if record else None
    form_type = (TextForm if record else ImportForm) if is_resume else JobForm
    initial = {k: getattr(latest, k) for k in form_type.base_fields} if latest else {}
    form = form_type(request.POST if request.method == "POST" else None, request.FILES or None, initial=initial)
    if form.is_valid():
        data = form.cleaned_data.copy()
        with transaction.atomic():
            if record:
                record = get_object_or_404(owned.select_for_update(), pk=pk)
                latest = record.versions.first()
                if request.POST.get("version") != str(latest.number):
                    form.add_error(None, "已有新版本。请先复制未保存的内容，再刷新核对。")
            else:
                record = model(user=request.user)
                if is_resume:
                    record.title = data.pop("title")
                    record.original = data.pop("pdf")
            if not form.errors:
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
    record = get_object_or_404(model, user=request.user, pk=pk)
    versions = record.versions.all()
    version = get_object_or_404(versions, number=number) if number is not None else versions.first()
    return render(request, "detail.html", {
        "kind": kind, "record": record, "version": version,
        "numbers": versions.values_list("number", flat=True),
    })


@never_cache
def original(request, pk):
    record = get_object_or_404(Resume.objects.exclude(original=""), user=request.user, pk=pk)
    return FileResponse(record.original.open("rb"), as_attachment=True, filename="resume.pdf")


@require_http_methods(["GET", "POST"])
def delete_job(request, pk):
    job = get_object_or_404(Job, user=request.user, pk=pk)
    if request.method == "POST":
        with transaction.atomic():
            job = get_object_or_404(Job.objects.select_for_update(), user=request.user, pk=pk)
            if request.POST.get("version") == str(job.versions.first().number):
                job.delete()
                messages.success(request, "岗位及全部 JD 版本已删除。")
                return redirect("jobs")
            messages.error(request, "岗位版本已更新，请重新确认。")
    return render(request, "delete.html", {"job": job, "kind": "job", "version": job.versions.first()})
