"""Only explicit user actions call touch. updated_at includes background writes."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from facts.models import Fact
from rewriting.models import RewriteDraft
from workspace.models import Resume, ResumeVersion

from .lineage import trace
from .models import Reminder

LIFETIME = timedelta(days=90)
WINDOW = timedelta(days=30)
KINDS = ("resume", "fact", "draft")


def lock_owner(owner_id):
    return get_object_or_404(get_user_model().objects.select_for_update(), pk=owner_id, is_active=True)


def owned(owner_id, kind):
    if kind == "resume":
        return Resume.objects.filter(user_id=owner_id, erased=False)
    if kind == "fact":
        return Fact.objects.filter(source__record__user_id=owner_id)
    if kind == "draft":
        return RewriteDraft.objects.filter(user_id=owner_id)
    raise Http404


def active(owner_id, kind, now=None):
    return owned(owner_id, kind).filter(last_used_at__gt=(now or timezone.now()) - LIFETIME)


def readable_resumes(owner_id, now=None):
    # Do not parse/send an extracted line whose own clock expired before
    # its source was redacted by the sweep.
    now = now or timezone.now()
    expired = owned(owner_id, "fact").filter(
        line__isnull=False, last_used_at__lte=now - LIFETIME
    ).select_related("source__record")
    # Split children inherit the line number even if they only contain
    # additions. Keep the source blocked unless that distinction is proven.
    blocked = {fact.source.record_id for fact in expired if not trace(fact).inserted_only}
    return active(owner_id, "resume", now).exclude(pk__in=blocked)


def touch(owner_id, kind, obj, now=None):
    now = now or timezone.now()
    if not active(owner_id, kind, now).filter(pk=obj.pk).update(last_used_at=now):
        raise Http404
    obj.last_used_at = now
    Reminder.objects.filter(owner_id=owner_id, kind=kind, resource_id=obj.pk).delete()


def expired_fact_versions(owner_id, now):
    # A still-active sibling can contain a copy of an expired leaf. Exclude
    # those specific versions even if the periodic sweep has not run yet.
    blocked = set()
    for fact in owned(owner_id, "fact").filter(last_used_at__lte=now - LIFETIME):
        blocked.update(trace(fact).versions)
    return blocked


def check_draft(user, draft):
    now = timezone.now()
    if (draft.user_id != user.pk or draft.last_used_at <= now - LIFETIME
            or not draft.source_run_id):
        raise Http404
    # Also check the provenance of every selected version, even if approval
    # used only a subset. A worker can cross a deadline after it starts.
    if not ResumeVersion.objects.filter(
        pk=draft.resume_version_id, record__in=readable_resumes(user.pk, now)
    ).exists() or expired_fact_versions(user.pk, now).intersection(draft.fact_version_ids):
        raise Http404


def due(owner_id, now):
    for kind in KINDS:
        for pk in owned(owner_id, kind).filter(
            last_used_at__lte=now - LIFETIME
        ).values_list("pk", flat=True):
            yield kind, pk


def notify(owner_id, now):
    count = 0
    for kind in KINDS:
        for item in active(owner_id, kind, now).filter(
            last_used_at__lte=now - LIFETIME + timedelta(days=7)
        ):
            expiry = item.last_used_at + LIFETIME
            days = 1 if expiry - now <= timedelta(days=1) else 7
            _, created = Reminder.objects.get_or_create(
                owner_id=owner_id, kind=kind, resource_id=item.pk, days=days, expires_at=expiry,
            )
            count += created
    return count
