import json
from functools import wraps

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_not_required
from django.db import DatabaseError, transaction
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.csrf import csrf_failure as default_failure
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from .archive import blocked_resources
from .deletion import Plan, StaleImpact, erase
from .lifecycle import KINDS, LIFETIME, lock_owner, owned, touch
from .models import Deletion, Reminder


def error(code, message, status):
    response = JsonResponse({"error": {"code": code, "message": message}}, status=status)
    response["Cache-Control"] = "no-store"
    return response


@login_not_required
def unknown(request, **kwargs):
    return error("not_found", "资料不存在或已不可用。", 404)


def csrf_failure(request, reason=""):
    if request.path_info.startswith(("/retention/", "/settings/models/")):
        return error("csrf_failed", "安全校验失败，请刷新页面后重试。", 403)
    return default_failure(request, reason=reason)


def endpoint(method):
    def decorate(view):
        @login_not_required
        @never_cache
        @sensitive_post_parameters()
        @wraps(view)
        def wrapped(request, **kwargs):
            if not request.user.is_authenticated:
                return error("login_required", "请先登录。", 401)
            if request.method != method:
                return error("method_not_allowed", "请求方式不正确。", 405)
            try:
                if "pk" in kwargs and not 0 < kwargs["pk"] < 2**63:
                    raise Http404
                if method == "POST":
                    try:
                        if request.content_type != "application/json":
                            raise ValueError
                        data = json.loads(request.body)
                        if not isinstance(data, dict):
                            raise ValueError
                    except (ValueError, RecursionError):
                        return error("invalid_request", "请使用 JSON 对象提交。", 400)
                    kwargs["data"] = data
                return view(request, **kwargs)
            except Http404:
                return error("not_found", "资料不存在或已不可用。", 404)
            except StaleImpact:
                return error("impact_changed", "影响范围已变化，请刷新后重新确认。", 409)
            except (DatabaseError, OSError):
                return error("retry", "操作未完成，请稍后刷新状态并重试。", 503)
        return wrapped
    return decorate


def _summary(kind, row, now):
    expiry = row.last_used_at + LIFETIME
    item = {"kind": kind, "id": row.pk, "last_used_at": row.last_used_at,
            "expires_at": expiry, "status": "active" if now < expiry else "expired"}
    if now < expiry:
        if kind == "resume":
            item["url"] = reverse("resume", args=[row.pk])
        elif kind == "fact":
            item["url"] = reverse("facts:detail", args=[row.pk])
        else:
            item["url"] = (reverse("rewriting:final", args=[row.pk]) if row.source_run_id
                           else reverse("retention:detail", args=[kind, row.pk]))
    if kind == "draft":
        item.update(job_id=row.job_id, body_version=row.body_version,
                    needs_review=row.state == "needs_review")
    return item


def _status(receipt):
    return {"kind": receipt.kind, "id": receipt.resource_id, "deleted_at": receipt.deleted_at,
            "status": "files_pending" if receipt.pending_files else "deleted",
            "purge_by": receipt.purge_by, "backup": "purged" if receipt.purged_at else "isolated"}


@endpoint("GET")
def overview(request):
    owner, now = request.user.pk, timezone.now()
    items = [_summary(kind, row, now) for kind in KINDS for row in owned(owner, kind).order_by("pk")]
    current = {(i["kind"], i["id"], i["expires_at"]) for i in items if i["status"] == "active"}
    reminders = [
        {"kind": r.kind, "id": r.resource_id, "expires_at": r.expires_at, "days": r.days}
        for r in Reminder.objects.filter(owner_id=owner).order_by("expires_at", "days")
        if (r.kind, r.resource_id, r.expires_at) in current
    ]
    return JsonResponse({"now": now, "csrf_token": get_token(request), "items": items,
                         "reminders": reminders, "deletions": [
                             _status(r) for r in Deletion.objects.filter(owner_id=owner).order_by("-pk")
                         ]})


@endpoint("GET")
def detail(request, kind, pk):
    with transaction.atomic():
        user = lock_owner(request.user.pk)
        row = get_object_or_404(owned(user.pk, kind), pk=pk)
        now = timezone.now()
        item = _summary(kind, row, now)
        if item["status"] == "active" and f"{kind}:{pk}" not in blocked_resources(user, now):
            if kind == "resume":
                item["title"] = row.title
            elif kind == "fact":
                item["category"] = row.versions.values_list("category", flat=True).first()
            elif not row.source_run_id:
                # This draft has been scrubbed and cannot use an old workbench.
                item["remaining_text"] = row.body_text
        return JsonResponse(item)


@endpoint("GET")
def account(request):
    return JsonResponse({"status": "active", "csrf_token": get_token(request)})


@endpoint("GET")
def impact(request, kind="account", pk=None):
    with transaction.atomic():
        user = lock_owner(request.user.pk)
        plan = Plan(user, kind, pk or user.pk)
        return JsonResponse({"impact": plan.impact, "token": plan.token, "csrf_token": get_token(request)})


@endpoint("POST")
def renew(request, kind, pk, data):
    with transaction.atomic():
        user = lock_owner(request.user.pk)
        row = get_object_or_404(owned(user.pk, kind), pk=pk)
        now = timezone.now()
        if row.last_used_at + LIFETIME <= now:
            return error("expired", "资料已到期，不能续留。", 410)
        touch(user.pk, kind, row, now)
        return JsonResponse(_summary(kind, row, now))


@endpoint("POST")
def delete(request, data, kind="account", pk=None):
    token = data.get("token")
    if data.get("confirm") is not True or not isinstance(token, str) or not token:
        return error("confirmation_required", "请先查看影响范围，并明确确认删除。", 400)
    receipt = erase(request.user.pk, kind, pk or request.user.pk, token=token)
    if kind == "account":
        logout(request)
    return JsonResponse(_status(receipt), status=202 if receipt.pending_files else 200)


@endpoint("GET")
def status(request, kind, pk):
    return JsonResponse(_status(get_object_or_404(
        Deletion, owner_id=request.user.pk, kind=kind, resource_id=pk,
    )))
