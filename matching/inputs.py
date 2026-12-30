"""Bind local inputs only. This read does not authorize any model call."""
from dataclasses import dataclass, field


class InputUnavailable(Exception):
    """Missing, inaccessible or stale input. Never include document data."""


@dataclass(frozen=True)
class Selection:
    job_id: int
    jd_version_id: int
    resume_version_id: int
    fact_version_ids: frozenset[int]


@dataclass(frozen=True)
class Binding:
    owner_id: int
    selection: Selection


@dataclass(frozen=True)
class MatchInputs:
    binding: Binding
    job: dict = field(repr=False)
    resume_text: str = field(repr=False)
    facts: tuple[dict, ...] = field(repr=False)


def _collect(user, selection, *, expected, read_job, read_resume, read_facts):
    if not user.is_authenticated or not isinstance(selection.fact_version_ids, frozenset):
        raise InputUnavailable
    ids = (user.pk, selection.job_id, selection.jd_version_id, selection.resume_version_id,
           *selection.fact_version_ids)
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in ids):
        raise InputUnavailable
    binding = Binding(user.pk, selection)
    if expected is not None and binding != expected:
        raise InputUnavailable

    # The M2 reader is the permission gate, including for an empty fact set.
    job = read_job(user, selection.job_id, selection.jd_version_id)
    if (job["job_id"] != selection.job_id or job["jd_version_id"] != selection.jd_version_id
            or (job["source_type"], job["status"]) not in {
                ("manual", "外部未核验"), ("feed", "已核验")}):
        raise InputUnavailable
    resume = read_resume(user, selection.resume_version_id)
    if resume.pk != selection.resume_version_id:
        raise InputUnavailable

    facts = tuple(read_facts(user, resume.pk, selection.jd_version_id))
    if (len(facts) != len(selection.fact_version_ids)
            or {f["fact_version_id"] for f in facts} != selection.fact_version_ids):
        raise InputUnavailable
    for fact in facts:
        # resume_version_id is provenance and can legitimately differ from the target.
        if (fact["target_resume_version_id"] != resume.pk
                or fact["jd_version_id"] != selection.jd_version_id
                or fact["confirmed"] is not True or fact["confirmed_at"] is None
                or "quote" in fact):
            raise InputUnavailable
    return MatchInputs(binding, job, resume.text, facts)


def read_inputs(user, selection: Selection, *, expected: Binding | None = None) -> MatchInputs:
    """Use the server's current selection. Supply the earlier binding to revalidate."""
    from django.http import Http404
    from django.shortcuts import get_object_or_404

    from facts.services import current_documents, get_selected_facts
    from workspace.discovery.jobs import get_job_snapshot
    from workspace.models import ResumeVersion

    def read_resume(owner, version_id):
        return get_object_or_404(current_documents(ResumeVersion, owner), pk=version_id)

    try:
        return _collect(user, selection, expected=expected, read_job=get_job_snapshot,
                        read_resume=read_resume, read_facts=get_selected_facts)
    except Http404:
        raise InputUnavailable from None
