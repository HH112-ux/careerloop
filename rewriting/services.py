"""Account-scoped M5 services: draft isolation, generation, review actions and sync."""
import difflib
import json
import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from facts.models import FactVersion
from retention.lifecycle import check_draft, lock_owner, touch
from facts.services import get_selected_facts
from matching.consent import (
    AuthorizationChanged,
    ModelUnavailable,
    active_config,
    recipient_label,
    selection_hash,
)
from matching.inputs import Binding, InputUnavailable, read_inputs
from matching.models import MatchItem, MatchRun
from matching.providers import ProviderError, get_provider
from matching.services import get_run as get_match_run
from matching.services import selection_for_run
from workspace.discovery.jobs import available_job_versions
from workspace.models import JobVersion, ResumeVersion
from workspace.probe import uses_local_qwen

from .analysis import (
    LOCAL_PROMPT_VERSION,
    MAX_SUGGESTION_CHARS,
    PROMPT_VERSION,
    InvalidRewrite,
    RewriteInputError,
    build_rewrite_messages,
    build_rewrite_payload,
    claim_issues,
    contains_private_output,
    saved_delete_sources_match,
    validate_rewrite_output,
)
from .approvals import invalidate_approvals, revalidate_approvals
from .blocks import (
    BlockConflict,
    apply_add,
    apply_delete,
    apply_modify,
    apply_reorder,
    block_ids,
    clone_blocks,
    content_hash,
    normalize_newlines,
    parse_blocks,
    render_blocks,
    undo_effect,
)
from .consent import (
    FIELDS,
    ConsentRequired,
    active_rewrite_consent,
    assert_rewrite_authorized,
    authorize_rewrite,
    revoke_rewrite_consents,
    rewrite_scope,
)
from .models import (
    RewriteConsent,
    RewriteDecision,
    RewriteDraft,
    RewriteEvent,
    RewriteEvidence,
    RewriteGeneration,
    RewriteHint,
    RewriteProposal,
)

PROCESSING_TIMEOUT = timedelta(minutes=10)
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]*$")
RERUN_REVIEW_REASON = "M4 报告已重跑，对应依据已变化，需按新报告复核。"


class RewriteUnavailable(Exception):
    def __init__(self, message="所选岗位、简历、匹配报告或事实已变化或不可用，请重新核对。"):
        super().__init__(message)
        self.message = message


class RewriteConflict(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class RewriteValidationError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class _NeedsReviewAbort(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class DraftState:
    draft: RewriteDraft
    visible: bool
    reason: str = ""
    inputs: object | None = None
    job: dict | None = None
    resume_version: ResumeVersion | None = None
    selected_facts: tuple = ()
    focus: tuple = ()
    config: object | None = None
    payload: dict | None = None
    payload_error: str = ""
    scope: str = ""
    granted: bool = False
    consent_revoked: bool = False
    has_active_consent: bool = False
    field_scope: str = FIELDS


def _valid_token(token):
    return (
        isinstance(token, str)
        and 0 < len(token) <= 64
        and TOKEN_PATTERN.fullmatch(token) is not None
    )


def _require_token(token):
    if not _valid_token(token):
        raise RewriteConflict("请求标识无效，请刷新页面后重试。")


def _event(user, draft, kind, summary, *, proposal=None, detail=None, request_token=""):
    return RewriteEvent.objects.create(
        user=user,
        draft=draft,
        proposal=proposal,
        kind=kind,
        summary=summary,
        detail=detail or {},
        request_token=request_token,
    )


def _expire_stale_generations(draft):
    cutoff = timezone.now() - PROCESSING_TIMEOUT
    return RewriteGeneration.objects.filter(
        draft=draft,
        status=RewriteGeneration.Status.PROCESSING,
        started_at__lte=cutoff,
    ).update(
        status=RewriteGeneration.Status.FAILED,
        error_code="interrupted",
        error_message="本次生成未正常完成，未保存结果。请重试。",
        finished_at=timezone.now(),
    )


def match_focus(run):
    rows = []
    for item in run.items.prefetch_related("evidence").order_by("position"):
        rows.append({
            "item_id": item.pk,
            "requirement": item.requirement,
            "jd_quote": item.jd_quote,
            "conclusion": item.conclusion,
            "reason": item.reason,
            "fact_version_ids": sorted(
                evidence.fact_version_pk for evidence in item.evidence.all()
            ),
        })
    return rows


def _draft_key(user, selection):
    return {
        "user": user,
        "job_id": selection.job_id,
        "jd_version_id": selection.jd_version_id,
        "resume_version_id": selection.resume_version_id,
        "selection_hash": selection_hash(user.pk, selection),
    }


def get_or_create_draft(user, run, inputs=None):
    if run.user_id != user.pk:
        raise Http404
    selection = selection_for_run(run)
    if inputs is None:
        try:
            inputs = read_inputs(user, selection)
        except InputUnavailable:
            raise RewriteUnavailable(
                "当前匹配绑定已不可用，请重新核对岗位、JD、简历和已选用事实。"
            ) from None
    key = _draft_key(user, selection)
    defaults = {
        "source_run": run,
        "fact_version_ids": sorted(selection.fact_version_ids),
        "baseline_text": inputs.resume_text,
        "body_text": "",
        "blocks": [],
        "body_version": 1,
        "body_hash": "",
        "order_hash": "",
        "content_hash": "",
    }
    with transaction.atomic():
        lock_owner(user.pk)
        get_object_or_404(MatchRun, pk=run.pk, user=user)
        try:
            if inputs != read_inputs(user, selection):
                raise Http404
        except InputUnavailable:
            raise Http404 from None
        draft = RewriteDraft.objects.filter(**key).first()
        if draft:
            check_draft(user, draft)
        if draft is None:
            blocks = parse_blocks(inputs.resume_text)
            body_text = render_blocks(blocks)
            digest, body, order = content_hash(body_text, blocks)
            defaults |= {
                "blocks": blocks,
                "body_text": body_text,
                "body_hash": body,
                "order_hash": order,
                "content_hash": digest,
            }
            draft = RewriteDraft.objects.create(**key, **defaults)
            _event(
                user,
                draft,
                "draft_created",
                "已建立按岗改写草稿，尚未改动正文。",
                detail={"body_version": draft.body_version, "run_id": run.pk},
            )
            return draft
        if draft.source_run_id != run.pk and run.pk > draft.source_run_id:
            previous_run_id = draft.source_run_id
            draft.source_run = run
            draft.save(update_fields=["source_run", "updated_at"])
            _mark_rerun_review(
                user,
                draft,
                run,
                RERUN_REVIEW_REASON,
            )
            _event(
                user,
                draft,
                "match_run_changed",
                "已切换到重跑后的匹配报告，旧提案进入待复核。",
                detail={"previous_run_id": previous_run_id, "new_run_id": run.pk},
            )
    return draft


def _mark_all_active_review(user, draft, reason, *, kind="dependency_changed"):
    changed = []
    for proposal in draft.proposals.filter(
        status__in=[
            RewriteProposal.Status.PENDING,
            RewriteProposal.Status.ACCEPTED,
            RewriteProposal.Status.NEEDS_REVIEW,
        ]
    ):
        if proposal.status != RewriteProposal.Status.NEEDS_REVIEW or proposal.affected_reason != reason:
            previous_status = proposal.status
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = reason
            proposal.save(update_fields=["status", "affected_reason", "updated_at"])
            _event(
                user,
                draft,
                kind,
                reason,
                proposal=proposal,
                detail={
                    "previous_status": previous_status,
                    "target_block_id": proposal.target_block_id,
                    "fact_version_ids": list(
                        proposal.evidence.values_list("fact_version_pk", flat=True)
                    ),
                },
            )
            changed.append(proposal)
    if changed and draft.state != RewriteDraft.State.NEEDS_REVIEW:
        draft.state = RewriteDraft.State.NEEDS_REVIEW
        draft.save(update_fields=["state", "updated_at"])
    return changed


def _mark_rerun_review(user, draft, new_run, reason):
    """Only proposals tied to report items removed or changed by the rerun need review."""
    changed = []
    new_items = list(
        new_run.items.values_list("id", "requirement", "jd_quote", "conclusion")
    )
    for proposal in (
        draft.proposals.filter(
            status__in=[
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.ACCEPTED,
                RewriteProposal.Status.NEEDS_REVIEW,
            ]
        )
        .select_related("matching_item")
        .prefetch_related("evidence")
    ):
        affected = False
        if proposal.matching_item_id and proposal.matching_item is not None:
            old_item = proposal.matching_item
            affected = not any(
                requirement == old_item.requirement
                and jd_quote == old_item.jd_quote
                and conclusion == old_item.conclusion
                for _, requirement, jd_quote, conclusion in new_items
            )
        if (
            affected
            and (
                proposal.status != RewriteProposal.Status.NEEDS_REVIEW
                or proposal.affected_reason != reason
            )
        ):
            previous_status = proposal.status
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = reason
            proposal.save(update_fields=["status", "affected_reason", "updated_at"])
            _event(
                user,
                draft,
                "match_rerun",
                reason,
                proposal=proposal,
                detail={
                    "previous_status": previous_status,
                    "matching_item_id": proposal.matching_item_id,
                    "new_run_id": new_run.pk,
                },
            )
            changed.append(proposal)
    if changed and draft.state != RewriteDraft.State.NEEDS_REVIEW:
        draft.state = RewriteDraft.State.NEEDS_REVIEW
        draft.save(update_fields=["state", "updated_at"])
    return changed


def _current_selected_map(user, draft):
    try:
        facts = get_selected_facts(user, draft.resume_version_id, draft.jd_version_id)
    except Http404:
        return {}
    return {fact["fact_version_id"]: fact for fact in facts}


def _proposal_dependency_issue(user, draft, proposal, *, blocks=None, check_locator=True):
    if proposal.jd_version_id != draft.jd_version_id:
        return "关联 JD 版本已变化，需重新核对。"
    if (
        proposal.matching_item_id
        and proposal.matching_item is not None
        and proposal.matching_item.run_id != draft.source_run_id
    ):
        old_item = proposal.matching_item
        if not draft.source_run.items.filter(
            requirement=old_item.requirement,
            jd_quote=old_item.jd_quote,
            conclusion=old_item.conclusion,
        ).exists():
            return RERUN_REVIEW_REASON
    job_version = (
        available_job_versions(user)
        .filter(record_id=draft.job_id, pk=draft.jd_version_id)
        .first()
    )
    if not job_version:
        return "岗位或 JD 当前不可用，需重新核对。"
    if proposal.jd_quote not in job_version.text:
        return "关联 JD 原句已不在当前 JD 版本中，需重新核对。"
    selected = _current_selected_map(user, draft)
    for evidence in proposal.evidence.all():
        fact = selected.get(evidence.fact_version_pk)
        if not fact or fact["fact_id"] != evidence.fact_id:
            return "引用事实已改版、撤回确认、取消选用或删除，需重新核对。"
    # Acceptance skips the locator check but must still verify pre-existing deletes.
    if (
        proposal.kind == RewriteProposal.Kind.DELETE
        and proposal.status == RewriteProposal.Status.PENDING
        and not saved_delete_sources_match(
            proposal, job_version.text, selected.values(), match_focus(draft.source_run)
        )
    ):
        return "删除提案的岗位和事实依据与目标段落不符，需重新核对。"
    if not check_locator:
        return ""
    current_blocks = draft.blocks if blocks is None else blocks
    ids = block_ids(current_blocks)
    by_id = {block["id"]: block for block in current_blocks}
    if proposal.kind == RewriteProposal.Kind.ADD:
        if proposal.placement in ("before", "after") and proposal.anchor_block_id not in ids:
            return "新增锚点段落已变化，需按当前草稿重新核对。"
        if proposal.placement == "end":
            return ""
    elif proposal.kind == RewriteProposal.Kind.MODIFY:
        target = by_id.get(proposal.target_block_id)
        if not target or target["text"].count(proposal.original_text) != 1:
            return "目标段落或原文已变化，需按当前草稿重新核对。"
    elif proposal.kind == RewriteProposal.Kind.DELETE:
        target = by_id.get(proposal.target_block_id)
        if not target or target["text"] != proposal.original_text:
            return "待删除段落已变化，需按当前草稿重新核对。"
    elif proposal.kind == RewriteProposal.Kind.REORDER:
        if proposal.target_block_id not in ids:
            return "排序目标段落已不存在，需按当前草稿重新核对。"
        if proposal.placement in ("before", "after") and proposal.anchor_block_id not in ids:
            return "排序锚点段落已不存在，需按当前草稿重新核对。"
        if proposal.placement in ("before", "after") and (
            proposal.anchor_block_id == proposal.target_block_id
        ):
            return "排序目标与锚点相同，需重新核对。"
    return ""


def _job_display(user, draft, job_version):
    job = job_version.record
    latest = job.versions.order_by("-number").values_list("pk", flat=True).first()
    if job.source:
        status = "已核验" if job.verified_at else "外部未核验"
    else:
        status = "外部未核验"
    return {
        "job_id": job.pk,
        "jd_version_id": job_version.pk,
        "title": job_version.title,
        "company": job_version.company,
        "text": job_version.text,
        "link": job_version.link or None,
        "source_type": "feed" if job.source else "manual",
        "source": job.source or "用户提供",
        "source_id": job.external_id or None,
        "status": status,
        "permission": "用户提供" if not job.source else job.source,
        "latest": latest == draft.jd_version_id,
    }


@transaction.atomic
def sync_draft(user, draft, *, persist=True):
    """Recheck all current versions and mark only affected proposals for review."""
    if draft.user_id != user.pk:
        raise Http404
    lock_owner(user.pk)
    try:
        draft.refresh_from_db()
    except RewriteDraft.DoesNotExist:
        raise Http404 from None
    check_draft(user, draft)
    _expire_stale_generations(draft)
    visible = True
    reason = ""
    job_version = (
        JobVersion.objects.filter(
            pk=draft.jd_version_id,
            record_id=draft.job_id,
            record__user=user,
        )
        .select_related("record")
        .first()
    )
    if not job_version:
        visible, reason = False, "job_deleted"
    else:
        latest_job = job_version.record.versions.order_by("-number").values_list(
            "pk", flat=True
        ).first()
        if latest_job != draft.jd_version_id:
            visible, reason = False, "jd_changed"
        elif not available_job_versions(user).filter(
            record_id=draft.job_id,
            pk=draft.jd_version_id,
        ).exists():
            visible, reason = False, "job_unavailable"

    resume_version = (
        ResumeVersion.objects.filter(pk=draft.resume_version_id, record__user=user)
        .select_related("record")
        .first()
    )
    if not resume_version:
        visible, reason = False, reason or "resume_deleted"
    else:
        latest_resume = resume_version.record.versions.order_by("-number").values_list(
            "pk", flat=True
        ).first()
        if latest_resume != draft.resume_version_id:
            visible, reason = False, reason or "resume_changed"

    run = draft.source_run
    if run.user_id != user.pk:
        raise Http404
    if run.consent_id and run.consent and run.consent.revoked_at is not None:
        visible, reason = False, reason or "consent_revoked"
    config = active_config(user)
    if not config:
        visible, reason = False, reason or "model_unavailable"
    run, match_state = get_match_run(user, run.pk)
    if not match_state.valid:
        code = match_state.reason or run.error_code or "input_unavailable"
        if visible and code not in ("selection_changed", "facts_unavailable"):
            visible, reason = False, code

    if not visible:
        if persist:
            _mark_all_active_review(user, draft, f"依赖失效：{reason}")
            invalidate_approvals(draft, reason, user=user)
            revoke_rewrite_consents(user, run)
        return DraftState(
            draft=draft,
            visible=False,
            reason=reason,
            config=config,
            resume_version=resume_version,
            consent_revoked=True,
        )

    selected = []
    try:
        selected = get_selected_facts(user, draft.resume_version_id, draft.jd_version_id)
    except Http404:
        selected = []
    selected_map = {fact["fact_version_id"]: fact for fact in selected}

    newer, _ = _latest_valid_run_for_draft(user, draft)
    if newer is not None:
        previous_run_id = draft.source_run_id
        run = newer
        if persist:
            draft.source_run = newer
            draft.save(update_fields=["source_run", "updated_at"])
            _mark_rerun_review(
                user,
                draft,
                newer,
                RERUN_REVIEW_REASON,
            )
            _event(
                user,
                draft,
                "match_run_changed",
                "已切换到重跑后的匹配报告，仅受影响的旧提案进入待复核。",
                detail={"previous_run_id": previous_run_id, "new_run_id": newer.pk},
            )

    for proposal in (
        draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).prefetch_related("evidence")
    ):
        issue = _proposal_dependency_issue(
            user,
            draft,
            proposal,
            check_locator=proposal.status == RewriteProposal.Status.PENDING,
        )
        if (
            issue
            and proposal.status in (
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.ACCEPTED,
                RewriteProposal.Status.NEEDS_REVIEW,
            )
            and (proposal.status != RewriteProposal.Status.NEEDS_REVIEW
                 or proposal.affected_reason != issue)
        ):
            previous = proposal.status
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = issue
            if persist:
                proposal.save(update_fields=["status", "affected_reason", "updated_at"])
                _event(
                    user,
                    draft,
                    "proposal_needs_review",
                    issue,
                    proposal=proposal,
                    detail={"previous_status": previous, "reason": issue},
                )

    has_review = draft.proposals.exclude(
        generation__consent__revoked_at__isnull=False
    ).filter(
        status=RewriteProposal.Status.NEEDS_REVIEW
    ).exists()
    desired_state = (
        RewriteDraft.State.NEEDS_REVIEW if has_review else RewriteDraft.State.ACTIVE
    )
    if draft.state != desired_state:
        draft.state = desired_state
        if persist:
            draft.save(update_fields=["state", "updated_at"])

    inputs = None
    payload = None
    payload_error = ""
    scope = ""
    granted = False
    consent_revoked = False
    has_active_consent = False
    focus = match_focus(run)
    try:
        inputs = read_inputs(
            user,
            selection_for_run(run),
            expected=Binding(user.pk, selection_for_run(run)),
        )
    except InputUnavailable:
        payload_error = (
            "已选用事实或绑定版本已变化，重新生成前请先回到岗位匹配核对并重跑报告；"
            "未受影响的已保存提案仍可继续审核。"
        )
    if inputs is not None:
        try:
            payload = build_rewrite_payload(inputs, draft, focus=focus)
        except RewriteInputError as exc:
            payload_error = exc.message
        else:
            scope = rewrite_scope(inputs, config, run, draft, payload)
            granted = active_rewrite_consent(user, scope) is not None
    has_active_consent = RewriteConsent.objects.filter(
        user=user,
        revoked_at__isnull=True,
    ).filter(
        Q(match_run_id=draft.source_run_id) | Q(generations__draft=draft)
    ).exists()
    has_revoked_consent = RewriteConsent.objects.filter(
        user=user,
        generations__draft=draft,
        revoked_at__isnull=False,
    ).exists()
    consent_revoked = has_revoked_consent and not has_active_consent

    if persist:
        revalidate_approvals(user, draft)
    job = _job_display(user, draft, job_version)
    return DraftState(
        draft=draft,
        visible=True,
        reason="",
        inputs=inputs,
        job=job,
        resume_version=resume_version,
        selected_facts=tuple(selected),
        focus=tuple(focus),
        config=config,
        payload=payload,
        payload_error=payload_error,
        scope=scope,
        granted=granted,
        consent_revoked=consent_revoked,
        has_active_consent=has_active_consent,
    )


def _finish_generation(generation, status, code, message):
    RewriteGeneration.objects.filter(
        pk=generation.pk,
        status=RewriteGeneration.Status.PROCESSING,
    ).update(
        status=status,
        error_code=str(code)[:48],
        error_message=str(message)[:240],
        finished_at=timezone.now(),
    )
    return get_object_or_404(RewriteGeneration, pk=generation.pk)


def _existing_generation(user, token, draft, run, scope):
    if not token:
        return None
    existing = RewriteGeneration.objects.filter(user=user, request_token=token).first()
    if not existing:
        return None
    same = (
        existing.draft_id == draft.pk
        and existing.match_run_id == run.pk
        and existing.consent_scope == scope
    )
    if not same:
        raise RewriteUnavailable("重复提交标识与当前草稿或授权范围不符，请刷新后重试。")
    return existing


def _latest_valid_run_for_draft(user, draft):
    candidates = MatchRun.objects.filter(
        user=user,
        job_id=draft.job_id,
        jd_version_id=draft.jd_version_id,
        resume_version_id=draft.resume_version_id,
        selection_hash=draft.selection_hash,
        pk__gt=draft.source_run_id,
    ).order_by("-pk")[:5]
    for candidate in candidates:
        _, state = get_match_run(user, candidate.pk)
        if state.valid:
            return candidate, state
    return None, None


def start_generation(
    user,
    draft_id,
    *,
    consent=False,
    expected_scope=None,
    request_token="",
    provider_factory=None,
):
    if not _valid_token(request_token):
        raise RewriteUnavailable("请求标识无效，请刷新页面后重试。")
    draft = get_object_or_404(RewriteDraft, user=user, pk=draft_id)
    check_draft(user, draft)
    _expire_stale_generations(draft)
    newer, newer_state = _latest_valid_run_for_draft(user, draft)
    if newer is not None:
        with transaction.atomic():
            lock_owner(user.pk)
            draft = get_object_or_404(RewriteDraft.objects.select_for_update(), user=user, pk=draft.pk)
            check_draft(user, draft)
            get_object_or_404(MatchRun, pk=newer.pk, user=user)
            draft.source_run = newer
            draft.save(update_fields=["source_run", "updated_at"])
        _mark_rerun_review(
            user,
            draft,
            newer,
            RERUN_REVIEW_REASON,
        )
        run, match_state = newer, newer_state
    else:
        run, match_state = get_match_run(user, draft.source_run_id)
    if not match_state.valid:
        revoke_rewrite_consents(user, run)
        raise RewriteUnavailable(
            "当前匹配报告已失效；请回到岗位匹配重新核对版本并重跑后再生成改写建议。"
        )
    selection = selection_for_run(run)
    try:
        inputs = read_inputs(
            user,
            selection,
            expected=Binding(user.pk, selection),
        )
    except InputUnavailable:
        raise RewriteUnavailable(
            "当前匹配绑定或已选用事实已变化，请重新运行匹配后再生成改写建议。"
        ) from None
    config = active_config(user)
    if not config:
        raise ModelUnavailable
    focus = match_focus(run)
    try:
        payload = build_rewrite_payload(inputs, draft, focus=focus)
    except RewriteInputError as exc:
        raise RewriteUnavailable(exc.message) from None
    scope = rewrite_scope(inputs, config, run, draft, payload)
    if expected_scope is not None and expected_scope != scope:
        raise AuthorizationChanged
    local_qwen = uses_local_qwen(config)
    messages = build_rewrite_messages(payload, local_qwen=local_qwen)

    existing = None
    with transaction.atomic():
        lock_owner(user.pk)
        check_draft(user, get_object_or_404(RewriteDraft, user=user, pk=draft.pk))
        get_object_or_404(MatchRun, pk=run.pk, user=user)
        existing = _existing_generation(user, request_token, draft, run, scope)
        if not existing:
            if consent:
                consent_record = authorize_rewrite(
                    user,
                    inputs,
                    config,
                    run,
                    draft,
                    payload,
                    expected_scope=scope,
                )
            else:
                consent_record = active_rewrite_consent(user, scope)
                if not consent_record:
                    raise ConsentRequired
            provider = provider_factory(config) if provider_factory else get_provider(config, for_rewriting=True)
            provider_name = getattr(provider, "name", "openai-compatible")
            generation = RewriteGeneration.objects.create(
                user=user,
                draft=draft,
                match_run=run,
                consent=consent_record,
                request_token=request_token,
                consent_scope=scope,
                recipient=recipient_label(config),
                provider=provider_name,
                prompt_version=LOCAL_PROMPT_VERSION if local_qwen else PROMPT_VERSION,
                status=RewriteGeneration.Status.PROCESSING,
            )
    if existing:
        if existing.status == RewriteGeneration.Status.SUCCEEDED:
            return existing
        return existing

    def verify_authorization():
        current_run, current_state = get_match_run(user, run.pk)
        if not current_state.valid:
            raise AuthorizationChanged
        current_selection = selection_for_run(current_run)
        try:
            current_inputs = read_inputs(
                user,
                current_selection,
                expected=Binding(user.pk, current_selection),
            )
        except InputUnavailable:
            raise AuthorizationChanged from None
        current_draft = get_object_or_404(RewriteDraft, pk=draft.pk, user=user)
        check_draft(user, current_draft)
        try:
            current_payload = build_rewrite_payload(
                current_inputs,
                current_draft,
                focus=match_focus(current_run),
            )
        except RewriteInputError:
            raise AuthorizationChanged from None
        if current_payload != payload or current_draft.blocks != draft.blocks:
            raise AuthorizationChanged
        assert_rewrite_authorized(
            user,
            current_inputs,
            scope,
            run=current_run,
            draft=current_draft,
            payload=current_payload,
            consent=consent_record,
        )
        return current_inputs, current_draft, current_run

    try:
        verify_authorization()
        raw = provider.complete(messages, before_request=verify_authorization)
    except AuthorizationChanged:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权、报告或输入版本在生成期间发生变化，本次结果未保存。请重新核对并授权。",
        )
    except ProviderError as exc:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.FAILED,
            exc.code,
            exc.message,
        )
    except Exception:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.FAILED,
            "provider_error",
            "模型生成失败，未保存本次结果，原有已保存内容不受影响。请重试。",
        )

    try:
        fresh_inputs, fresh_draft, fresh_run = verify_authorization()
        validated = validate_rewrite_output(
            raw,
            fresh_inputs,
            payload,
            fresh_draft,
            focus=match_focus(fresh_run),
            local_qwen=local_qwen,
        )
    except AuthorizationChanged:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权、报告或输入版本在生成期间发生变化，本次结果未保存。请重新核对并授权。",
        )
    except InvalidRewrite as exc:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.FAILED,
            exc.code,
            exc.message,
        )
    except Exception:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.FAILED,
            "invalid_output",
            "模型结果无效，未保存本次结果，原有已保存内容不受影响。请重试。",
        )

    try:
        save_rewrite_output(
            generation,
            validated,
            fresh_inputs,
            fresh_draft,
            payload,
            verify=verify_authorization,
        )
    except AuthorizationChanged:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权、报告或输入版本在保存前发生变化，本次结果未保存。请重新核对并授权。",
        )
    except DatabaseError:
        return _finish_generation(
            generation,
            RewriteGeneration.Status.FAILED,
            "save_failed",
            "生成结果保存失败，未覆盖已有内容。请重试。",
        )
    return get_object_or_404(RewriteGeneration, pk=generation.pk)


def _proposal_fingerprint(proposal):
    fact_ids = sorted(
        proposal.evidence.values_list("fact_version_pk", flat=True)
    )
    return json.dumps({
        "kind": proposal.kind,
        "target": proposal.target_block_id,
        "anchor": proposal.anchor_block_id,
        "placement": proposal.placement,
        "original": proposal.original_text,
        "suggested": proposal.suggested_text,
        "order_after": proposal.order_after,
        "facts": fact_ids,
    }, sort_keys=True, ensure_ascii=False)


def _input_proposal_fingerprint(proposal):
    return json.dumps({
        "kind": proposal["kind"],
        "target": proposal["target_block_id"],
        "anchor": proposal["anchor_block_id"],
        "placement": proposal["placement"],
        "original": proposal["original_text"],
        "suggested": proposal["suggested_text"],
        "order_after": proposal["order_after"],
        "facts": sorted(proposal["fact_version_ids"]),
    }, sort_keys=True, ensure_ascii=False)


@transaction.atomic
def save_rewrite_output(generation, validated, inputs, draft, payload, *, verify=None):
    lock_owner(generation.user_id)
    locked = get_object_or_404(RewriteGeneration.objects.select_for_update(), pk=generation.pk)
    check_draft(locked.user, locked.draft)
    if locked.status != RewriteGeneration.Status.PROCESSING:
        return locked
    if not locked.consent_id:
        raise AuthorizationChanged
    active_consent = RewriteConsent.objects.select_for_update().filter(
        pk=locked.consent_id,
        revoked_at__isnull=True,
    ).first()
    if active_consent is None:
        raise AuthorizationChanged
    if verify is not None:
        verify()
    current_draft = RewriteDraft.objects.select_for_update().get(pk=draft.pk)
    if current_draft.blocks != draft.blocks:
        raise AuthorizationChanged
    existing_fingerprints = {
        _proposal_fingerprint(proposal)
        for proposal in (
            current_draft.proposals
            .filter(generation__consent_id=active_consent.pk)
            .prefetch_related("evidence")
            .exclude(status=RewriteProposal.Status.REJECTED)
        )
    }
    proposal_position = (
        current_draft.proposals.order_by("-position").values_list("position", flat=True).first()
        or 0
    ) + 1
    facts_by_id = {fact["fact_version_id"]: fact for fact in inputs.facts}
    created_proposals = 0
    for proposal in validated["proposals"]:
        fingerprint = _input_proposal_fingerprint(proposal)
        if fingerprint in existing_fingerprints:
            continue
        matching_item = None
        if proposal.get("matching_item_id"):
            matching_item = MatchItem.objects.filter(
                pk=proposal["matching_item_id"],
                run=locked.match_run,
            ).first()
        row = RewriteProposal.objects.create(
            user=locked.user,
            draft=current_draft,
            generation=locked,
            position=proposal_position,
            kind=proposal["kind"],
            status=RewriteProposal.Status.PENDING,
            target_block_id=proposal["target_block_id"],
            target_block_revision=proposal["target_block_revision"],
            anchor_block_id=proposal["anchor_block_id"],
            placement=proposal["placement"],
            original_text=proposal["original_text"],
            suggested_text=proposal["suggested_text"],
            order_before=proposal["order_before"],
            order_after=proposal["order_after"],
            reason=proposal["reason"],
            jd_quote=proposal["jd_quote"],
            jd_version_id=proposal["jd_version_id"],
            matching_item=matching_item,
            source_requirement=proposal["source_requirement"],
        )
        for evidence_position, fact_id in enumerate(proposal["fact_version_ids"]):
            fact = facts_by_id.get(fact_id)
            fact_version = FactVersion.objects.filter(
                pk=fact_id, fact__source__record__user=locked.user
            ).first()
            if not fact or not fact_version or not fact_version.confirmed_at:
                raise AuthorizationChanged
            RewriteEvidence.objects.create(
                proposal=row,
                position=evidence_position,
                fact_id=fact["fact_id"],
                fact_version_pk=fact_id,
                fact_version=fact_version,
                fact_number=fact_version.number,
                category=fact["category"],
                quote=fact["text"],
                source_kind=fact["source"],
                source_resume_version_id=fact["resume_version_id"],
                source_line=fact["line"],
            )
        existing_fingerprints.add(fingerprint)
        proposal_position += 1
        created_proposals += 1

    hint_position = (
        current_draft.hints.order_by("-position").values_list("position", flat=True).first()
        or 0
    ) + 1
    existing_hints = set(
        current_draft.hints.filter(
            generation__consent_id=active_consent.pk
        ).values_list("message", "jd_quote")
    )
    created_hints = 0
    for hint in validated["hints"]:
        key = (hint["message"], hint["jd_quote"])
        if key in existing_hints:
            continue
        RewriteHint.objects.create(
            user=locked.user,
            draft=current_draft,
            generation=locked,
            position=hint_position,
            message=hint["message"],
            jd_quote=hint["jd_quote"],
            missing=hint.get("missing", []),
        )
        existing_hints.add(key)
        hint_position += 1
        created_hints += 1

    locked.status = RewriteGeneration.Status.SUCCEEDED
    locked.outcome = validated["outcome"]
    locked.no_changes_reason = validated["no_changes_reason"]
    locked.proposal_count = created_proposals
    locked.hint_count = created_hints
    locked.error_code = ""
    locked.error_message = ""
    locked.finished_at = timezone.now()
    locked.save(update_fields=[
        "status", "outcome", "no_changes_reason", "proposal_count", "hint_count",
        "error_code", "error_message", "finished_at",
    ])
    if validated["outcome"] != RewriteGeneration.Outcome.NO_CHANGES:
        invalidate_approvals(
            current_draft,
            "proposals_need_review",
            user=locked.user,
        )
    _event(
        locked.user,
        current_draft,
        "generation_succeeded",
        "改写建议生成完成，未自动修改正文。",
        detail={
            "generation_id": locked.pk,
            "outcome": locked.outcome,
            "proposal_count": created_proposals,
            "hint_count": created_hints,
        },
    )
    return locked


def _existing_decision(user, token, proposal, action):
    if not token:
        return None
    existing = RewriteDecision.objects.filter(user=user, request_token=token).first()
    if not existing:
        return None
    if existing.proposal_id != proposal.pk or existing.action != action:
        raise RewriteConflict("重复提交标识与当前操作不符，请刷新页面后重试。")
    return existing


def _check_expected_version(draft, expected_body_version):
    if expected_body_version is None:
        return
    if type(expected_body_version) is not int or expected_body_version <= 0:
        raise RewriteConflict("草稿版本号无效，请刷新页面后重试。")
    if draft.body_version != expected_body_version:
        raise RewriteConflict("草稿已有新版本，请刷新页面核对后重试。")


def _decision_states(draft, previous_status, new_status):
    return (
        {
            "body_version": draft.body_version,
            "body_hash": draft.body_hash,
            "order_hash": draft.order_hash,
            "status": previous_status,
        },
        {
            "body_version": draft.body_version,
            "body_hash": draft.body_hash,
            "order_hash": draft.order_hash,
            "status": new_status,
        },
    )


def _mark_proposal_needs_review(user, proposal_id, reason, *, message=""):
    with transaction.atomic():
        proposal = get_object_or_404(
            RewriteProposal.objects.select_for_update(),
            user=user,
            pk=proposal_id,
        )
        if proposal.status == RewriteProposal.Status.PENDING:
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = reason
            proposal.save(update_fields=["status", "affected_reason", "updated_at"])
            draft = proposal.draft
            if draft.state != RewriteDraft.State.NEEDS_REVIEW:
                draft.state = RewriteDraft.State.NEEDS_REVIEW
                draft.save(update_fields=["state", "updated_at"])
            _event(
                user,
                draft,
                "proposal_needs_review",
                message or reason,
                proposal=proposal,
                detail={"reason": reason},
            )


def _block_conflict_reason(exc):
    return {
        "target_missing": "目标段落已不存在，需按当前草稿重新核对。",
        "target_changed": "目标段落已有变化或被其他已接受改写影响，需重新核对。",
        "target_ambiguous": "原文在目标段落中不唯一，需重新核对。",
        "target_invalid": "目标定位无效，需重新核对。",
        "no_change": "建议未产生实际变化，未写入正文。",
        "target_exists": "目标段落已存在，无法安全恢复。",
        "duplicate_block": "新增段落编号冲突，未写入正文。",
    }.get(exc.reason, "目标定位已失效，需按当前草稿重新核对。")


def _validate_edited_content(user, draft, proposal, applied_text, selected_map):
    if proposal.kind not in (RewriteProposal.Kind.ADD, RewriteProposal.Kind.MODIFY):
        raise RewriteConflict("仅新增或改写提案支持编辑后接受。")
    if "\x00" in applied_text:
        raise RewriteValidationError("建议文本包含无效字符，不能写入正文。")
    value = normalize_newlines(applied_text)
    if not value.strip():
        raise RewriteValidationError("建议文本不能为空。")
    if len(value) > MAX_SUGGESTION_CHARS:
        raise RewriteValidationError("建议文本过长，请精简后再试。")
    if contains_private_output(value):
        raise RewriteValidationError("建议文本包含疑似联系方式、账号或链接，不能写入正文。")
    cited = []
    for evidence in proposal.evidence.all():
        fact = selected_map.get(evidence.fact_version_pk)
        if not fact:
            raise _NeedsReviewAbort(
                "引用事实已失效，需重新核对。",
                "引用事实已改版、撤回确认、取消选用或删除，不能继续应用。",
            )
        cited.append(fact["text"])
    if proposal.kind == RewriteProposal.Kind.ADD and not cited:
        raise RewriteValidationError("新增提案必须引用至少一条已确认事实。")
    original = ""
    if proposal.kind == RewriteProposal.Kind.MODIFY:
        by_id = {block["id"]: block for block in draft.blocks}
        target = by_id.get(proposal.target_block_id)
        if not target:
            raise _NeedsReviewAbort(
                "目标段落已不存在，需重新核对。",
                "目标段落已不存在，不能继续应用。",
            )
        original = target["text"]
    issues = claim_issues(value, cited, original)
    if issues:
        raise RewriteValidationError(
            "编辑后的文本包含未获已引用事实支持的新主张（"
            + "；".join(issues[:4])
            + "），未写入正文。请补充并确认事实后重新生成，或改回有据内容。"
        )
    return value


def accept_proposal(
    user,
    proposal_id,
    *,
    edited_text=None,
    request_token="",
    expected_body_version=None,
):
    _require_token(request_token)
    action = (
        RewriteDecision.Action.EDIT_ACCEPT
        if edited_text is not None
        else RewriteDecision.Action.ACCEPT
    )
    proposal = get_object_or_404(RewriteProposal, user=user, pk=proposal_id)
    draft = get_object_or_404(RewriteDraft, user=user, pk=proposal.draft_id)
    state = sync_draft(user, draft)
    if not state.visible:
        raise RewriteConflict("当前绑定或授权已失效，旧建议不能继续应用。请重新核对后再操作。")
    if state.consent_revoked and not state.has_active_consent:
        raise RewriteConflict("改写授权已撤回，旧建议不能继续应用。请重新授权并生成。")
    draft = state.draft
    try:
        with transaction.atomic():
            lock_owner(user.pk)
            draft = get_object_or_404(RewriteDraft.objects.select_for_update(), pk=draft.pk, user=user)
            check_draft(user, draft)
            proposal = RewriteProposal.objects.select_for_update(
                of=("self",)
            ).select_related("generation__consent").prefetch_related("evidence").get(
                pk=proposal.pk, user=user, draft=draft
            )
            existing = _existing_decision(user, request_token, proposal, action)
            if existing:
                return existing
            _check_expected_version(draft, expected_body_version)
            if proposal.status == RewriteProposal.Status.NEEDS_REVIEW:
                raise RewriteConflict(
                    proposal.affected_reason or "该提案需重新核对后才能处理，不能继续使用旧依据。"
                )
            if proposal.status != RewriteProposal.Status.PENDING:
                raise RewriteConflict("该提案已经处理过，请刷新页面核对状态。")
            if (
                action == RewriteDecision.Action.EDIT_ACCEPT
                and proposal.kind not in (
                    RewriteProposal.Kind.ADD,
                    RewriteProposal.Kind.MODIFY,
                )
            ):
                raise RewriteValidationError("仅新增或改写提案支持编辑后接受。")
            if proposal.generation_id and proposal.generation.consent_id:
                if proposal.generation.consent.revoked_at is not None:
                    raise RewriteConflict("改写授权已撤回，旧建议不能继续应用。请重新授权并生成。")
            issue = _proposal_dependency_issue(user, draft, proposal, check_locator=False)
            if issue:
                raise _NeedsReviewAbort(issue, issue)
            selected_map = _current_selected_map(user, draft)
            if proposal.kind in (RewriteProposal.Kind.ADD, RewriteProposal.Kind.MODIFY):
                if action == RewriteDecision.Action.EDIT_ACCEPT:
                    applied_text = _validate_edited_content(
                        user, draft, proposal, edited_text, selected_map
                    )
                else:
                    applied_text = proposal.suggested_text
                    if "\x00" in applied_text:
                        raise RewriteValidationError(
                            "建议文本包含无效字符，不能写入正文。"
                        )
                    applied_text = normalize_newlines(applied_text)
                    if not applied_text.strip():
                        raise RewriteValidationError("建议文本不能为空。")
                    if contains_private_output(applied_text):
                        raise RewriteValidationError(
                            "建议文本包含疑似联系方式、账号或链接，不能写入正文。"
                        )
                    cited = [
                        selected_map[evidence.fact_version_pk]["text"]
                        for evidence in proposal.evidence.all()
                        if evidence.fact_version_pk in selected_map
                    ]
                    if proposal.kind == RewriteProposal.Kind.ADD and not cited:
                        raise RewriteValidationError(
                            "新增提案必须引用至少一条已确认事实。"
                        )
                    original = ""
                    if proposal.kind == RewriteProposal.Kind.MODIFY:
                        target = next(
                            (block for block in draft.blocks
                             if block["id"] == proposal.target_block_id),
                            None,
                        )
                        original = target["text"] if target else ""
                    issues = claim_issues(applied_text, cited, original)
                    if issues:
                        raise RewriteValidationError(
                            "建议文本包含未获已引用事实支持的新主张（"
                            + "；".join(issues[:4])
                            + "），未写入正文。"
                        )
            else:
                applied_text = ""

            blocks = clone_blocks(draft.blocks)
            try:
                if proposal.kind == RewriteProposal.Kind.ADD:
                    new_blocks, effect = apply_add(
                        blocks,
                        proposal.anchor_block_id or None,
                        proposal.placement,
                        applied_text,
                        f"ins-{proposal.pk}",
                    )
                elif proposal.kind == RewriteProposal.Kind.MODIFY:
                    new_blocks, effect = apply_modify(
                        blocks,
                        proposal.target_block_id,
                        proposal.original_text,
                        applied_text,
                    )
                elif proposal.kind == RewriteProposal.Kind.DELETE:
                    new_blocks, effect = apply_delete(
                        blocks,
                        proposal.target_block_id,
                        proposal.original_text,
                    )
                elif proposal.kind == RewriteProposal.Kind.REORDER:
                    new_blocks, effect = apply_reorder(
                        blocks,
                        proposal.target_block_id,
                        proposal.anchor_block_id or None,
                        proposal.placement,
                    )
                else:
                    raise RewriteConflict("提案类型无效。")
            except BlockConflict as exc:
                if exc.reason == "no_change":
                    raise RewriteValidationError("建议未产生实际变化，未写入正文。") from None
                raise _NeedsReviewAbort(
                    _block_conflict_reason(exc),
                    _block_conflict_reason(exc),
                ) from None

            previous_status = proposal.status
            new_body = render_blocks(new_blocks)
            digest, body, order = content_hash(new_body, new_blocks)
            draft.blocks = new_blocks
            draft.body_text = new_body
            touch(user.pk, "draft", draft)
            draft.body_version += 1
            draft.body_hash = body
            draft.order_hash = order
            draft.content_hash = digest
            draft.save(update_fields=[
                "blocks", "body_text", "body_version", "body_hash", "order_hash",
                "content_hash", "updated_at",
            ])
            proposal.status = RewriteProposal.Status.ACCEPTED
            proposal.status_before_accept = previous_status
            proposal.affected_reason = ""
            proposal.save(update_fields=[
                "status", "status_before_accept", "affected_reason", "updated_at"
            ])
            before_state, after_state = _decision_states(
                draft, previous_status, proposal.status
            )
            decision = RewriteDecision.objects.create(
                user=user,
                draft=draft,
                proposal=proposal,
                action=action,
                previous_status=previous_status,
                new_status=proposal.status,
                edited=action == RewriteDecision.Action.EDIT_ACCEPT,
                submitted_text=applied_text,
                effect=effect,
                before_state=before_state,
                after_state=after_state,
                draft_version_before=draft.body_version - 1,
                draft_version_after=draft.body_version,
                request_token=request_token,
            )
            _event(
                user,
                draft,
                action,
                "编辑后接受提案并保存按岗草稿。" if decision.edited else "接受提案并保存按岗草稿。",
                proposal=proposal,
                detail={"decision_id": decision.pk, "body_version": draft.body_version},
                request_token=request_token,
            )
            invalidate_approvals(draft, "body_or_order_changed", user=user)
            return decision
    except _NeedsReviewAbort as abort:
        _mark_proposal_needs_review(user, proposal_id, abort.reason, message=abort.message)
        raise RewriteConflict(abort.message) from None


def reject_proposal(
    user,
    proposal_id,
    *,
    request_token="",
    expected_body_version=None,
):
    _require_token(request_token)
    proposal = get_object_or_404(RewriteProposal, user=user, pk=proposal_id)
    draft = get_object_or_404(RewriteDraft, user=user, pk=proposal.draft_id)
    state = sync_draft(user, draft)
    if not state.visible:
        raise RewriteConflict("当前绑定或授权已失效，不能继续处理旧提案。")
    if state.consent_revoked and not state.has_active_consent:
        raise RewriteConflict("改写授权已撤回，旧提案不能继续处理。请重新授权并生成。")
    draft = state.draft
    with transaction.atomic():
        lock_owner(user.pk)
        draft = get_object_or_404(RewriteDraft.objects.select_for_update(), pk=draft.pk, user=user)
        check_draft(user, draft)
        proposal = RewriteProposal.objects.select_for_update(
            of=("self",)
        ).select_related("generation__consent").get(
            pk=proposal.pk, user=user, draft=draft
        )
        existing = _existing_decision(user, request_token, proposal, RewriteDecision.Action.REJECT)
        if existing:
            return existing
        if (
            proposal.generation_id
            and proposal.generation.consent_id
            and proposal.generation.consent.revoked_at is not None
        ):
            raise RewriteConflict("该提案所用改写授权已撤回，不能继续处理。请重新授权并生成。")
        _check_expected_version(draft, expected_body_version)
        if proposal.status == RewriteProposal.Status.REJECTED:
            previous = RewriteDecision.objects.filter(
                proposal=proposal, action=RewriteDecision.Action.REJECT
            ).order_by("-pk").first()
            if previous:
                return previous
            raise RewriteConflict("提案已处于已拒绝状态。")
        if proposal.status == RewriteProposal.Status.ACCEPTED:
            raise RewriteConflict("已接受的提案需先撤销接受，才能改为拒绝。")
        if proposal.status not in (
            RewriteProposal.Status.PENDING,
            RewriteProposal.Status.NEEDS_REVIEW,
        ):
            raise RewriteConflict("当前提案状态不能拒绝。")
        previous_status = proposal.status
        proposal.status_before_reject = previous_status
        proposal.status = RewriteProposal.Status.REJECTED
        proposal.save(update_fields=["status", "status_before_reject", "updated_at"])
        before_state, after_state = _decision_states(
            draft, previous_status, proposal.status
        )
        decision = RewriteDecision.objects.create(
            user=user,
            draft=draft,
            proposal=proposal,
            action=RewriteDecision.Action.REJECT,
            previous_status=previous_status,
            new_status=proposal.status,
            edited=False,
            submitted_text="",
            effect={},
            before_state=before_state,
            after_state=after_state,
            draft_version_before=draft.body_version,
            draft_version_after=draft.body_version,
            request_token=request_token,
        )
        _event(
            user,
            draft,
            "reject",
            "拒绝提案，正文和顺序保持不变。",
            proposal=proposal,
            detail={"decision_id": decision.pk, "body_version": draft.body_version},
            request_token=request_token,
        )
        return decision


def undo_rejection(
    user,
    proposal_id,
    *,
    request_token="",
    expected_body_version=None,
):
    _require_token(request_token)
    proposal = get_object_or_404(RewriteProposal, user=user, pk=proposal_id)
    draft = get_object_or_404(RewriteDraft, user=user, pk=proposal.draft_id)
    state = sync_draft(user, draft)
    if not state.visible:
        raise RewriteConflict("当前绑定或授权已失效，不能继续处理旧提案。")
    if state.consent_revoked and not state.has_active_consent:
        raise RewriteConflict("改写授权已撤回，旧提案不能继续处理。请重新授权并生成。")
    draft = state.draft
    with transaction.atomic():
        lock_owner(user.pk)
        draft = get_object_or_404(RewriteDraft.objects.select_for_update(), pk=draft.pk, user=user)
        check_draft(user, draft)
        proposal = RewriteProposal.objects.select_for_update(
            of=("self",)
        ).select_related("generation__consent").prefetch_related("evidence").get(
            pk=proposal.pk, user=user, draft=draft
        )
        existing = _existing_decision(
            user, request_token, proposal, RewriteDecision.Action.UNDO_REJECT
        )
        if existing:
            return existing
        if (
            proposal.generation_id
            and proposal.generation.consent_id
            and proposal.generation.consent.revoked_at is not None
        ):
            raise RewriteConflict("该提案所用改写授权已撤回，不能继续处理。请重新授权并生成。")
        _check_expected_version(draft, expected_body_version)
        if proposal.status != RewriteProposal.Status.REJECTED:
            raise RewriteConflict("只能撤销已拒绝的提案。")
        restored = proposal.status_before_reject or RewriteProposal.Status.PENDING
        if restored not in (
            RewriteProposal.Status.PENDING,
            RewriteProposal.Status.NEEDS_REVIEW,
        ):
            restored = RewriteProposal.Status.PENDING
        proposal.status = restored
        proposal.status_before_reject = ""
        issue = _proposal_dependency_issue(user, draft, proposal, check_locator=True)
        if issue:
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = issue
        else:
            proposal.affected_reason = ""
        proposal.save(update_fields=[
            "status", "status_before_reject", "affected_reason", "updated_at"
        ])
        before_state, after_state = _decision_states(
            draft, RewriteProposal.Status.REJECTED, proposal.status
        )
        decision = RewriteDecision.objects.create(
            user=user,
            draft=draft,
            proposal=proposal,
            action=RewriteDecision.Action.UNDO_REJECT,
            previous_status=RewriteProposal.Status.REJECTED,
            new_status=proposal.status,
            edited=False,
            submitted_text="",
            effect={"restored_status": proposal.status},
            before_state=before_state,
            after_state=after_state,
            draft_version_before=draft.body_version,
            draft_version_after=draft.body_version,
            request_token=request_token,
        )
        draft.state = (
            RewriteDraft.State.NEEDS_REVIEW
            if draft.proposals.exclude(
                generation__consent__revoked_at__isnull=False
            ).filter(status=RewriteProposal.Status.NEEDS_REVIEW).exists()
            else RewriteDraft.State.ACTIVE
        )
        draft.save(update_fields=["state", "updated_at"])
        _event(
            user,
            draft,
            "undo_reject",
            f"撤销拒绝，提案恢复为{proposal.get_status_display()}；正文和顺序不变。",
            proposal=proposal,
            detail={"decision_id": decision.pk, "restored_status": proposal.status},
            request_token=request_token,
        )
        invalidate_approvals(draft, "proposal_reopened", user=user)
        return decision


def undo_acceptance(
    user,
    proposal_id,
    *,
    request_token="",
    expected_body_version=None,
):
    _require_token(request_token)
    proposal = get_object_or_404(RewriteProposal, user=user, pk=proposal_id)
    draft = get_object_or_404(RewriteDraft, user=user, pk=proposal.draft_id)
    state = sync_draft(user, draft)
    if not state.visible:
        raise RewriteConflict("当前绑定或授权已失效，不能撤销旧提案的接受。请重新核对后再操作。")
    if state.consent_revoked and not state.has_active_consent:
        raise RewriteConflict("改写授权已撤回，旧提案不能继续处理。请重新授权并生成。")
    draft = state.draft
    with transaction.atomic():
        lock_owner(user.pk)
        draft = get_object_or_404(RewriteDraft.objects.select_for_update(), pk=draft.pk, user=user)
        check_draft(user, draft)
        proposal = RewriteProposal.objects.select_for_update(
            of=("self",)
        ).select_related("generation__consent").prefetch_related("evidence").get(
            pk=proposal.pk, user=user, draft=draft
        )
        existing = _existing_decision(
            user, request_token, proposal, RewriteDecision.Action.UNDO_ACCEPT
        )
        if existing:
            return existing
        if (
            proposal.generation_id
            and proposal.generation.consent_id
            and proposal.generation.consent.revoked_at is not None
        ):
            raise RewriteConflict("该提案所用改写授权已撤回，不能继续处理。请重新授权并生成。")
        _check_expected_version(draft, expected_body_version)
        last = RewriteDecision.objects.filter(proposal=proposal).order_by("-pk").first()
        if (
            proposal.status not in (
                RewriteProposal.Status.ACCEPTED,
                RewriteProposal.Status.NEEDS_REVIEW,
            )
            or not last
            or last.action not in (
                RewriteDecision.Action.ACCEPT,
                RewriteDecision.Action.EDIT_ACCEPT,
            )
        ):
            raise RewriteConflict("该提案没有可撤销的已接受改动，或需先撤销拒绝。")
        try:
            new_blocks = undo_effect(draft.blocks, last.effect)
        except BlockConflict as exc:
            raise RewriteConflict(
                "无法安全撤回该接受：同段后续修改已改变或依赖该位置，未覆盖当前草稿。"
                if exc.reason == "target_changed"
                else "无法安全撤回该接受，当前草稿保持不变。"
            ) from None
        previous_status = proposal.status
        new_body = render_blocks(new_blocks)
        digest, body, order = content_hash(new_body, new_blocks)
        draft.blocks = new_blocks
        draft.body_text = new_body
        touch(user.pk, "draft", draft)
        draft.body_version += 1
        draft.body_hash = body
        draft.order_hash = order
        draft.content_hash = digest
        draft.save(update_fields=[
            "blocks", "body_text", "body_version", "body_hash", "order_hash",
            "content_hash", "updated_at",
        ])
        restored = proposal.status_before_accept or RewriteProposal.Status.PENDING
        if restored not in (
            RewriteProposal.Status.PENDING,
            RewriteProposal.Status.NEEDS_REVIEW,
        ):
            restored = RewriteProposal.Status.PENDING
        proposal.status = restored
        proposal.status_before_accept = ""
        issue = _proposal_dependency_issue(
            user, draft, proposal, blocks=new_blocks, check_locator=True
        )
        if issue:
            proposal.status = RewriteProposal.Status.NEEDS_REVIEW
            proposal.affected_reason = issue
        else:
            proposal.affected_reason = ""
        proposal.save(update_fields=[
            "status", "status_before_accept", "affected_reason", "updated_at"
        ])
        before_state, after_state = _decision_states(
            draft, previous_status, proposal.status
        )
        decision = RewriteDecision.objects.create(
            user=user,
            draft=draft,
            proposal=proposal,
            action=RewriteDecision.Action.UNDO_ACCEPT,
            previous_status=previous_status,
            new_status=proposal.status,
            edited=False,
            submitted_text="",
            effect={"undo_of": last.pk, "kind": last.effect.get("kind", "")},
            before_state=before_state,
            after_state=after_state,
            draft_version_before=draft.body_version - 1,
            draft_version_after=draft.body_version,
            request_token=request_token,
        )
        draft.state = (
            RewriteDraft.State.NEEDS_REVIEW
            if draft.proposals.exclude(
                generation__consent__revoked_at__isnull=False
            ).filter(status=RewriteProposal.Status.NEEDS_REVIEW).exists()
            else RewriteDraft.State.ACTIVE
        )
        draft.save(update_fields=["state", "updated_at"])
        _event(
            user,
            draft,
            "undo_accept",
            "撤销接受，仅撤回该提案造成的改动并保留其他已接受修改。",
            proposal=proposal,
            detail={
                "decision_id": decision.pk,
                "undo_of": last.pk,
                "body_version": draft.body_version,
                "restored_status": proposal.status,
            },
            request_token=request_token,
        )
        invalidate_approvals(draft, "body_or_order_changed", user=user)
        return decision


def _manual_reblock(old_blocks, new_text):
    old_lines = [block["text"] for block in old_blocks]
    new_lines = normalize_newlines(new_text).split("\n")
    existing_ids = {block["id"] for block in old_blocks}
    counter = 1

    def fresh_id():
        nonlocal counter
        while True:
            candidate = f"m{counter}"
            counter += 1
            if candidate not in existing_ids:
                existing_ids.add(candidate)
                return candidate

    result = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            result.extend(clone_blocks(old_blocks[i1:i2]))
        elif tag == "replace":
            paired = min(i2 - i1, j2 - j1)
            for offset in range(paired):
                old = old_blocks[i1 + offset]
                result.append({
                    "id": old["id"],
                    "text": new_lines[j1 + offset],
                    "revision": int(old.get("revision", 1)) + 1,
                })
            for index in range(j1 + paired, j2):
                result.append({
                    "id": fresh_id(),
                    "text": new_lines[index],
                    "revision": 1,
                })
        elif tag == "insert":
            for index in range(j1, j2):
                result.append({
                    "id": fresh_id(),
                    "text": new_lines[index],
                    "revision": 1,
                })
        # delete opcode removes old blocks; no replacement block is created.
    return result


def edit_draft_text(
    user,
    draft_id,
    new_text,
    *,
    expected_body_version,
    request_token="",
):
    """M6 seam for manual body edits; every approval is immediately invalidated."""
    _require_token(request_token)
    if not isinstance(new_text, str) or "\x00" in new_text or not new_text.strip():
        raise RewriteValidationError("正文不能为空或包含无效字符。")
    if len(new_text) > 100000:
        raise RewriteValidationError("正文过长，未保存。")
    draft = get_object_or_404(RewriteDraft, user=user, pk=draft_id)
    with transaction.atomic():
        lock_owner(user.pk)
        draft = get_object_or_404(RewriteDraft.objects.select_for_update(), pk=draft.pk, user=user)
        check_draft(user, draft)
        if request_token:
            prior = RewriteEvent.objects.filter(
                user=user,
                draft=draft,
                kind="manual_edit",
                request_token=request_token,
            ).first()
            if prior:
                return draft
        _check_expected_version(draft, expected_body_version)
        blocks = _manual_reblock(draft.blocks, new_text)
        body = render_blocks(blocks)
        digest, body_digest, order_digest = content_hash(body, blocks)
        if body == draft.body_text:
            return draft
        draft.blocks = blocks
        draft.body_text = body
        touch(user.pk, "draft", draft)
        draft.body_version += 1
        draft.body_hash = body_digest
        draft.order_hash = order_digest
        draft.content_hash = digest
        draft.save(update_fields=[
            "blocks", "body_text", "body_version", "body_hash", "order_hash",
            "content_hash", "updated_at",
        ])
        for proposal in draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).filter(status=RewriteProposal.Status.PENDING):
            issue = _proposal_dependency_issue(
                user, draft, proposal, blocks=blocks, check_locator=True
            )
            if issue:
                proposal.status = RewriteProposal.Status.NEEDS_REVIEW
                proposal.affected_reason = "手工编辑正文后，目标定位或依据需重新核对。"
                proposal.save(update_fields=["status", "affected_reason", "updated_at"])
                _event(
                    user,
                    draft,
                    "proposal_needs_review",
                    proposal.affected_reason,
                    proposal=proposal,
                    detail={"reason": issue, "manual_edit": True},
                )
        draft.state = (
            RewriteDraft.State.NEEDS_REVIEW
            if draft.proposals.exclude(
                generation__consent__revoked_at__isnull=False
            ).filter(status=RewriteProposal.Status.NEEDS_REVIEW).exists()
            else RewriteDraft.State.ACTIVE
        )
        draft.save(update_fields=["state", "updated_at"])
        invalidate_approvals(draft, "manual_edit", user=user)
        _event(
            user,
            draft,
            "manual_edit",
            "手工编辑正文或顺序，相关审批立即失效。",
            detail={
                "body_version": draft.body_version,
                "body_hash": draft.body_hash,
                "order_hash": draft.order_hash,
            },
            request_token=request_token,
        )
        return draft


def retry_blocked_message(run):
    return (
        f"当前匹配报告不可用，请先到岗位匹配核对并重跑（岗位 #{run.job_id} / "
        f"JD #{run.jd_version_id} / 目标简历 #{run.resume_version_id}）。"
    )


__all__ = [
    "AuthorizationChanged",
    "ConsentRequired",
    "DraftState",
    "ModelUnavailable",
    "RewriteConflict",
    "RewriteUnavailable",
    "RewriteValidationError",
    "accept_proposal",
    "edit_draft_text",
    "get_or_create_draft",
    "match_focus",
    "reject_proposal",
    "revoke_rewrite_consents",
    "save_rewrite_output",
    "start_generation",
    "sync_draft",
    "undo_acceptance",
    "undo_rejection",
]
