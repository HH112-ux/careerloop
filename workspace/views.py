import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import UserCreationForm
from django.db import transaction
from django.db.models import F, Prefetch
from django.http import HttpResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from retention.lifecycle import active, lock_owner, touch
from .discovery.jobs import evaluate, freshness, visible_jobs
from .discovery.refresh import current
from .discovery.source import allowed, permission_for
from .formstyles import style_form_fields
from .forms import ConfigForm, ImportForm, JobForm, ModelCatalogForm, TextForm
from .model_catalog import ModelCatalogError, discover_models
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
    saved = ModelConfig.objects.filter(user=request.user).first()
    config = saved or ModelConfig(user=request.user)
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
    has_key = bool(saved and saved.encrypted_key)
    return render(request, "settings.html", {
        "form": form,
        "has_key": has_key,
        "autoload_models": request.method == "GET" and bool(saved and saved.base_url),
        "saved_base_url": saved.base_url if has_key else "",
    })


def _catalog_error(code, message, status):
    response = JsonResponse({"error": {"code": code, "message": message}}, status=status)
    response["Cache-Control"] = "no-store"
    return response


@login_not_required
@never_cache
@sensitive_post_parameters()
@sensitive_variables("api_key", "submitted_key", "payload")
def model_catalog(request):
    if not request.user.is_authenticated:
        return _catalog_error("login_required", "请先登录。", 401)
    if request.method != "POST":
        response = _catalog_error("method_not_allowed", "请求方式不正确。", 405)
        response["Allow"] = "POST"
        return response
    try:
        if request.content_type == "application/json":
            if len(request.body) > 16384:
                raise ValueError
            data = json.loads(request.body)
            if not isinstance(data, dict):
                raise ValueError
            base_url = data.get("base_url", "")
            api_key_value = data.get("api_key", "")
            clear_key = data.get("clear_key", False)
            if api_key_value is None:
                api_key_value = ""
            if clear_key is None:
                clear_key = False
            if (not isinstance(base_url, str) or not isinstance(api_key_value, str)
                    or not isinstance(clear_key, (bool, str, int))):
                raise ValueError
            payload = {"base_url": base_url, "api_key": api_key_value, "clear_key": clear_key}
        elif request.content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            payload = request.POST
        else:
            raise ValueError
    except (ValueError, RecursionError):
        return _catalog_error("invalid_request", "请使用 JSON 对象提交。", 400)
    form = ModelCatalogForm(payload)
    if not form.is_valid():
        message = "请求参数不正确，请检查接口地址与密钥。"
        for errors in form.errors.values():
            if errors:
                message = errors[0]
                break
        return _catalog_error("invalid_request", message, 400)
    base_url = form.cleaned_data["base_url"]
    submitted_key = form.cleaned_data["api_key"]
    clear_key = form.cleaned_data["clear_key"]
    config = ModelConfig.objects.filter(user=request.user).first()
    api_key = submitted_key
    if not api_key and not clear_key and config and config.encrypted_key:
        if base_url != config.base_url.rstrip("/"):
            return _catalog_error(
                "key_required",
                "更换接口地址时，请重新输入对应 API Key，或勾选“清除已保存的密钥”后重试。",
                400,
            )
        try:
            api_key = Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(
                config.encrypted_key.encode()
            ).decode()
        except (InvalidToken, UnicodeError, ValueError):
            return _catalog_error("key_unreadable", "已保存的密钥无法解密，请重新输入。", 400)
    try:
        models = discover_models(base_url, api_key)
    except ModelCatalogError as exc:
        return _catalog_error(exc.code, exc.message, exc.status)
    response = JsonResponse({"models": models})
    response["Cache-Control"] = "no-store"
    return response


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
