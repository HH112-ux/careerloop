"""Minimal M5 approval binding and invalidation service for M6 final review."""
import hashlib

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from retention.lifecycle import lock_owner
from facts.services import get_selected_facts
from workspace.discovery.jobs import available_job_versions
from workspace.models import JobVersion, ResumeVersion

from .models import RewriteApproval, RewriteDraft, RewriteEvidence, RewriteProposal


class ApprovalError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _sha256(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _current_jd(user, draft):
    version = (
        available_job_versions(user)
        .filter(record_id=draft.job_id, pk=draft.jd_version_id)
        .first()
    )
    if not version:
        return None
    latest = version.record.versions.order_by("-number").values_list("pk", flat=True).first()
    if latest != version.pk:
        return None
    return version


def _current_resume(user, draft):
    version = ResumeVersion.objects.filter(
        pk=draft.resume_version_id, record__user=user
    ).first()
    if not version:
        return None
    latest = version.record.versions.order_by("-number").values_list("pk", flat=True).first()
    return version if latest == version.pk else None


def _selected_facts(user, draft):
    try:
        facts = get_selected_facts(user, draft.resume_version_id, draft.jd_version_id)
    except Http404:
        return {}
    return {fact["fact_version_id"]: fact for fact in facts}


def approval_fact_ids(draft):
    accepted = set(
        RewriteEvidence.objects.filter(
            proposal__draft=draft,
            proposal__status=RewriteProposal.Status.ACCEPTED,
            proposal__generation__consent__revoked_at__isnull=True,
        ).values_list("fact_version_pk", flat=True)
    )
    if accepted:
        return sorted(accepted)
    return sorted(draft.fact_version_ids)


def invalidate_approvals(draft, reason, *, user=None):
    queryset = RewriteApproval.objects.filter(
        draft=draft,
        status=RewriteApproval.Status.VALID,
    )
    if user is not None:
        queryset = queryset.filter(user=user)
    return queryset.update(
        status=RewriteApproval.Status.INVALIDATED,
        invalidated_at=timezone.now(),
        invalidation_reason=reason[:80],
    )


def revalidate_approvals(user, draft):
    """Invalidate every approval whose body/order, JD or facts no longer match."""
    if draft.user_id != user.pk:
        raise Http404
    jd = _current_jd(user, draft)
    resume = _current_resume(user, draft)
    selected = _selected_facts(user, draft) if jd and resume else {}
    invalidated = 0
    for approval in RewriteApproval.objects.filter(
        user=user, draft=draft, status=RewriteApproval.Status.VALID
    ):
        reason = ""
        if not jd:
            reason = "jd_or_job_unavailable"
        elif not resume:
            reason = "resume_unavailable"
        elif approval.jd_version_id != draft.jd_version_id or approval.jd_hash != _sha256(jd.text):
            reason = "jd_changed"
        elif (
            approval.body_version != draft.body_version
            or approval.body_hash != draft.body_hash
            or approval.order_hash != draft.order_hash
            or approval.content_hash != draft.content_hash
        ):
            reason = "body_or_order_changed"
        elif draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).filter(
            status__in=[
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.NEEDS_REVIEW,
            ]
        ).exists():
            reason = "proposals_need_review"
        else:
            for fact_id in approval.fact_version_ids:
                fact = selected.get(fact_id)
                if not fact or fact["fact_id"] != int(
                    (approval.fact_fingerprints.get(str(fact_id)) or {}).get("fact_id", 0)
                ):
                    reason = "fact_changed"
                    break
                expected = approval.fact_fingerprints.get(str(fact_id), {}).get("sha256")
                if not expected or expected != _sha256(fact["text"]):
                    reason = "fact_changed"
                    break
        if reason:
            approval.status = RewriteApproval.Status.INVALIDATED
            approval.invalidated_at = timezone.now()
            approval.invalidation_reason = reason
            approval.save(update_fields=[
                "status", "invalidated_at", "invalidation_reason"
            ])
            invalidated += 1
    return invalidated


def approval_blockers(user, draft, *, state=None):
    from .services import sync_draft

    state = state or sync_draft(user, draft)
    blockers = []
    if not state.visible:
        blockers.append(state.reason)
        return blockers
    active_proposals = draft.proposals.exclude(
        generation__consent__revoked_at__isnull=False
    )
    pending = list(
        active_proposals.filter(
            status__in=[
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.NEEDS_REVIEW,
            ]
        ).values_list("position", "id")
    )
    if pending:
        blockers.append(f"仍有 {len(pending)} 条提案待处理或待复核。")
    if not active_proposals.exists():
        has_no_changes = draft.generations.exclude(
            consent__revoked_at__isnull=False
        ).filter(
            status="succeeded",
            outcome="no_changes",
        ).exists()
        if not has_no_changes:
            blockers.append("尚无“分析成功且确实无需修改”的有效说明。")
    return blockers


@transaction.atomic
def grant_approval(
    user,
    draft_id,
    *,
    expected_body_version=None,
    expected_content_hash=None,
    review=None,
):
    """M6 seam: bind final approval to exact body/order, JD and fact versions."""
    lock_owner(user.pk)
    draft = get_object_or_404(RewriteDraft.objects.select_for_update(), user=user, pk=draft_id)
    if review:
        from .final_review import inspect_review

        fresh = inspect_review(user, draft)
        if not fresh.visible or review.token != fresh.token:
            raise ApprovalError("终审依据已变化，请重新核对。")
        review = fresh
        blockers = review.blockers
    else:
        blockers = approval_blockers(user, draft)
    if blockers:
        raise ApprovalError("当前版本不能确认：" + " ".join(blockers))
    draft.refresh_from_db()
    if expected_body_version is not None and draft.body_version != expected_body_version:
        raise ApprovalError("草稿已有新版本，请刷新后重新核对。")
    if expected_content_hash is not None and draft.content_hash != expected_content_hash:
        raise ApprovalError("草稿正文或顺序已变化，请刷新后重新核对。")
    jd = _current_jd(user, draft)
    if not jd:
        raise ApprovalError("关联 JD 已改版或不可用。")
    selected = _selected_facts(user, draft)
    fact_ids = review.fact_ids if review else approval_fact_ids(draft)
    fingerprints = {}
    for fact_id in fact_ids:
        fact = selected.get(fact_id)
        if not fact:
            raise ApprovalError("引用事实已改版、撤回确认、取消选用或删除。")
        fingerprints[str(fact_id)] = {
            "fact_id": fact["fact_id"],
            "sha256": _sha256(fact["text"]),
        }
    invalidate_approvals(draft, "superseded", user=user)
    return RewriteApproval.objects.create(
        user=user,
        draft=draft,
        body_version=draft.body_version,
        body_hash=draft.body_hash,
        order_hash=draft.order_hash,
        content_hash=draft.content_hash,
        jd_version_id=draft.jd_version_id,
        jd_hash=_sha256(jd.text),
        fact_version_ids=fact_ids,
        fact_fingerprints=fingerprints,
        final_hash=review.digest if review else "",
        acknowledged_conflicts=bool(review and review.warnings),
        status=RewriteApproval.Status.VALID,
    )


def current_approval(user, draft):
    from .services import sync_draft

    if draft.user_id != user.pk:
        raise Http404
    if draft.approvals.filter(status=RewriteApproval.Status.VALID).exclude(final_hash="").exists():
        from .final_review import inspect_review

        return inspect_review(user, draft).approval
    sync_draft(user, draft)
    revalidate_approvals(user, draft)
    return RewriteApproval.objects.filter(
        user=user,
        draft=draft,
        status=RewriteApproval.Status.VALID,
    ).order_by("-created_at", "-pk").first()


__all__ = [
    "ApprovalError",
    "approval_blockers",
    "approval_fact_ids",
    "current_approval",
    "grant_approval",
    "invalidate_approvals",
    "revalidate_approvals",
]
