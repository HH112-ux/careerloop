from datetime import timedelta

from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from retention.files import work_for
from workspace.models import Job, SearchIntent, SourceGate, SourceRun
from .source import DERIVED_FIELDS, Restricted, SOURCES, allowed

INTERVAL = timedelta(hours=6)
LEASE = timedelta(minutes=3)
THROTTLE = timedelta(seconds=10)
REQUIRED = ("search", "store", "display")
RAW_METADATA = (
    "published", "city", "mode", "salary_description", "channel",
    "attendance_terms", "employment_type", "hr_active", "apply_method", "apply_url",
)


def current(user_id):
    return SearchIntent.objects.filter(user_id=user_id).first()


@transaction.atomic
def claim(pk):
    run = SourceRun.objects.select_for_update().filter(pk=pk, intent__user__is_active=True).first()
    if not run:
        return
    now = timezone.now()
    if (run.due and run.due > now) or current(run.intent.user_id) != run.intent:
        return
    gate, _ = SourceGate.objects.select_for_update().get_or_create(source=run.source)
    if not allowed(run.source, *REQUIRED):
        run.state, run.due = "已暂停", now + INTERVAL
    elif gate.available and gate.available > now:
        run.state, run.due = "等待重试" if gate.failures else "等待刷新", gate.available
    else:
        gate.available = now + LEASE
        gate.save()
        run.state, run.started, run.due = "刷新中", now, gate.available
    run.save()
    if run.state == "刷新中":
        return run


def same_snapshot(latest, version):
    if not latest:
        return False
    # Poll timestamps and derived filter metadata can change without an edit to the ad.
    previous = {key: latest.metadata.get(key) for key in RAW_METADATA}
    current = {key: version["metadata"].get(key) for key in RAW_METADATA}
    return previous == current and all(
        getattr(latest, key) == version[key] for key in ("title", "company", "text", "link"))


def ingest(run, rows, now):
    ids = set()
    added = changed = 0
    batch = {}
    for row in rows:
        if batch.setdefault(row["external_id"], row) != row:
            raise ValueError("conflicting source entries for one identifier")
    owned = Job.objects.filter(user_id=run.intent.user_id, source=run.source)
    for key, row in batch.items():
        if row.get("removed"):
            owned.filter(external_id=key).update(expires_at=now)
            continue
        job, created = Job.objects.get_or_create(
            user_id=run.intent.user_id, source=run.source, external_id=key)
        version = row["version"]
        latest = job.versions.first()
        if not same_snapshot(latest, version):
            job.versions.create(number=latest.number + 1 if latest else 1, **version)
            added += int(created)
            changed += int(not created)
        elif latest:
            metadata = {k: v for k, v in latest.metadata.items() if k not in DERIVED_FIELDS}
            metadata.update({k: v for k, v in version["metadata"].items() if k in DERIVED_FIELDS})
            if metadata != latest.metadata:
                latest.metadata = metadata
                latest.save(update_fields=["metadata"])
        job.verified_at, job.expires_at = timezone.now(), row["expires_at"]
        job.save(update_fields=["verified_at", "expires_at", "updated_at"])
        if not job.expires_at or job.expires_at > now:
            ids.add(job.pk)
    run.matches.set(ids)
    run.progress = {"total": len(ids), "new": added, "changed": changed,
                    "timestamps": {k: r["version"]["metadata"].get("timestamp")
                                   for k, r in batch.items() if not r.get("removed")}}
    run.batches += 1
    run.succeeded = timezone.now()
    run.state = "已刷新" if ids else "无结果"


@transaction.atomic
def finish(attempt, rows=None, restricted=False):
    run = SourceRun.objects.select_for_update().filter(pk=attempt.pk, intent__user__is_active=True).first()
    if not run:
        return
    gate = SourceGate.objects.select_for_update().get(source=run.source)
    if restricted:
        gate.paused = True
        gate.save(update_fields=["paused"])
    if run.started != attempt.started or gate.available != attempt.due:
        return  # a later lease owns this source
    now = timezone.now()
    gate.available = now + THROTTLE
    run.due = now + INTERVAL
    if gate.paused or not allowed(run.source, *REQUIRED):
        run.state = "已暂停"
    elif rows is None:
        gate.failures += 1
        gate.available = run.due = now + timedelta(minutes=2 ** min(gate.failures, 8))
        run.state = "暂时失败"
    elif current(run.intent.user_id) == run.intent:
        ingest(run, rows, now)
        gate.failures = 0
    else:
        run.state = "已替换"
    gate.save()
    run.save()


def refresh(pk):
    attempt = claim(pk)
    if not attempt:
        return
    try:
        if not allowed(attempt.source, *REQUIRED):
            finish(attempt)
            return
        policy = SOURCES[attempt.source]
        with work_for(attempt.intent.user_id, "source", pk):
            if not SourceRun.objects.filter(pk=pk, intent__user__is_active=True).exists():
                return
            rows = policy.search(attempt.intent.conditions if policy.contextual
                                 else attempt.intent.conditions["topic"])
        finish(attempt, rows)
    except Restricted:
        finish(attempt, restricted=True)
    except Exception:
        # Rollback includes cursor and all partial writes. Never log the payload.
        finish(attempt)


def refresh_due():
    latest = SearchIntent.objects.filter(user_id=OuterRef("intent__user_id")).values("pk")[:1]
    due = SourceRun.objects.filter(intent_id=Subquery(latest)).filter(
        Q(due__isnull=True) | Q(due__lte=timezone.now())).order_by("due", "pk")
    for pk in list(due.values_list("pk", flat=True)):
        refresh(pk)
