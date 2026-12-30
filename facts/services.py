"""Account-scoped fact reads. Only get_selected_facts supplies downstream evidence."""
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from retention.lifecycle import active, expired_fact_versions, lock_owner, readable_resumes, touch
from workspace.discovery.jobs import available_job_versions
from workspace.models import JobVersion, ResumeVersion

from .models import Fact, FactVersion, Selection


def current_versions(user):
    latest = FactVersion.objects.filter(fact_id=OuterRef("fact_id")).values("pk")[:1]
    now = timezone.now()
    return FactVersion.objects.filter(
        fact__in=active(user.pk, "fact", now), pk=Subquery(latest),
    ).exclude(pk__in=expired_fact_versions(user.pk, now)).select_related(
        "fact__source__record"
    ).order_by("-fact__source_id", "fact__line", "fact_id")


def _snapshot(version, *, review=False):
    fact = version.fact
    source = fact.source
    return {
        "resume_version_id": source.pk,
        "fact_id": fact.pk,
        "fact_version_id": version.pk,
        "source": fact.origin,
        "source_type": "revision" if source.number > 1 else ("pdf" if source.record.original else "paste"),
        "line": fact.line,
        # A source line can contain other unconfirmed claims after a split or correction.
        **({"quote": fact.quote if readable_resumes(source.record.user_id).filter(pk=source.record_id).exists()
            else None}
           if review else {}),
        "category": version.category,
        "text": version.text,
        "confirmed": version.confirmed_at is not None,
        "confirmed_at": version.confirmed_at,
    }


def get_fact_snapshot(user, resume_version_id, fact_id, fact_version_id):
    """Review only. resume_version_id is the provenance version. Stale or inaccessible raises 404."""
    version = get_object_or_404(current_versions(user), pk=fact_version_id,
                                fact_id=fact_id, fact__source_id=resume_version_id)
    return _snapshot(version, review=True)


def current_documents(model, user):
    if model is JobVersion:
        return available_job_versions(user)
    latest = model.objects.filter(record_id=OuterRef("record_id")).values("pk")[:1]
    return model.objects.filter(pk=Subquery(latest), record__in=readable_resumes(user.pk))


def get_selected_facts(user, resume_version_id, jd_version_id):
    """Only explicit, current confirmations for this target resume and JD. Re-read before use."""
    resume = get_object_or_404(current_documents(ResumeVersion, user), pk=resume_version_id)
    jd = get_object_or_404(current_documents(JobVersion, user), pk=jd_version_id)
    versions = current_versions(user).filter(confirmed_at__isnull=False, selections__jd=jd,
                                             selections__resume=resume)
    return [_snapshot(v) | {"target_resume_version_id": resume.pk, "jd_version_id": jd.pk}
            for v in versions]


def append_version(fact, category, text, action="create", number=1):
    return fact.versions.create(number=number, category=category, text=text, action=action,
                                confirmed_at=timezone.now() if action == "confirm" else None)


class StaleVersion(Exception):
    pass


@transaction.atomic
def change_fact(user, fact_id, version_id, action, data):
    lock_owner(user.pk)
    fact = get_object_or_404(active(user.pk, "fact").select_for_update(of=("self",)),
                             pk=fact_id, source__record__user=user)
    version = fact.versions.first()
    if version.pk in expired_fact_versions(user.pk, timezone.now()):
        raise Http404
    if version.pk != version_id:
        raise StaleVersion
    if action == "remove":
        reference = get_object_or_404(Selection, pk=int(data["reference"]), version__fact=fact,
                                      resume__record__user=user, jd__record__user=user)
        reference.delete()
        return
    if action == "select":
        if not version.confirmed_at:
            raise StaleVersion
        resume = get_object_or_404(current_documents(ResumeVersion, user), pk=data["resume"])
        jd = get_object_or_404(current_documents(JobVersion, user), pk=data["jd"])
        _, created = Selection.objects.get_or_create(version=version, resume=resume, jd=jd)
        if not created:
            return
    else:
        category, text = version.category, version.text
        if action in ("edit", "split"):
            category, text = data["category"], data["text"]
            if action == "split":
                extra = Fact.objects.create(source=fact.source, origin="split", line=fact.line, split_from=version)
                append_version(extra, data["second_category"], data["second_text"])
        elif action == "confirm":
            if version.confirmed_at or not version.text.strip():
                raise StaleVersion
        elif action == "withdraw":
            if not version.confirmed_at:
                raise StaleVersion
        else:
            raise Http404
        append_version(fact, category, text, action, version.number + 1)
    if action in ("select", "split") or (
        action == "edit" and (category, text) != (version.category, version.text)
    ):
        touch(user.pk, "fact", fact)
