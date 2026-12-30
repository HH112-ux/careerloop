"""Protect legacy reads, including rendered responses held across a deletion."""
from django.db import DatabaseError
from django.http import HttpResponse
from django.utils import timezone

from .deletion import reconcile_pending
from .lifecycle import due
from .models import Deletion
from .tasks import expire_owner


def guard(get_response):
    def middleware(request):
        if (not request.user.is_authenticated or request.path_info.startswith(
            ("/static/", "/logout/")
        )):
            return get_response(request)
        owner = request.user.pk
        # A missed scheduler run must not leave old templates or files readable.
        try:
            reconcile_pending(owner)
            if request.path_info.startswith("/retention/"):
                return get_response(request)
            expire_owner(owner)
        except (DatabaseError, OSError):
            return HttpResponse("资料状态暂不可用，请稍后重试。", status=503)
        receipts = Deletion.objects.filter(owner_id=owner)
        watermark = receipts.order_by("-pk").values_list("pk", flat=True).first() or 0
        response = get_response(request)
        if receipts.filter(pk__gt=watermark).exists() or next(due(owner, timezone.now()), None):
            return HttpResponse("资料状态已变更，请刷新后重试。", status=409)
        return response
    return middleware
