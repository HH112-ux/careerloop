from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.http import Http404
from django.utils import timezone

from .archive import purge
from .deletion import erase, reconcile_pending
from .files import remove_files
from .lifecycle import due, lock_owner, notify
from .models import Deletion


def expire_owner(owner_id, now=None):
    count = 0
    for kind, pk in list(due(owner_id, now or timezone.now())):
        try:
            if erase(owner_id, kind, pk, expired=True, now=now):
                count += 1
        except Http404:
            # Concurrent account closure or deletion.
            continue
    return count


def run_tasks(action="all", now=None):
    result = dict(expired=0, reminders=0, purged_archives=0, files_retried=0, failures=0)
    pending = Deletion.objects.filter(kind="fact", lineage__isnull=True).values_list("owner_id", flat=True)
    for owner in get_user_model().objects.filter(pk__in=pending, is_active=True).values_list("pk", flat=True):
        try:
            reconcile_pending(owner)
        except (DatabaseError, OSError, Http404):
            result["failures"] += 1
    if action in ("all", "expire", "notify"):
        owners = get_user_model().objects.filter(is_active=True).values_list("pk", flat=True)
        for owner in owners.iterator():
            try:
                if action != "notify":
                    result["expired"] += expire_owner(owner, now)
                if action != "expire":
                    with transaction.atomic():
                        lock_owner(owner)
                        result["reminders"] += notify(owner, now or timezone.now())
            except (DatabaseError, OSError, Http404):
                result["failures"] += 1
    if action in ("all", "purge"):
        for receipt in Deletion.objects.exclude(pending_files=[]):
            if remove_files(receipt):
                result["files_retried"] += 1
            else:
                result["failures"] += 1
        for pk in Deletion.objects.filter(purged_at=None).values_list("pk", flat=True):
            try:
                result["purged_archives"] += purge(pk, now or timezone.now())
            except (DatabaseError, OSError):
                result["failures"] += 1
    return result
