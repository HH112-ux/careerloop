import json
import re
import secrets

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from facts.models import Category
from matching.consent import AuthorizationChanged, ModelUnavailable, active_config
from matching.models import MatchRun
from matching.services import get_run as get_match_run
from matching.services import selection_for_run
from workspace.discovery.jobs import available_job_versions

from .consent import (
    ConsentRequired,
    authorize_rewrite,
    revoke_rewrite_consents,
)
from .models import (
    RewriteDecision,
    RewriteDraft,
    RewriteGeneration,
    RewriteProposal,
)
from .services import (
    RewriteConflict,
    RewriteUnavailable,
    RewriteValidationError,
    accept_proposal,
    get_or_create_draft,
    reject_proposal,
    start_generation,
    sync_draft,
    undo_acceptance,
    undo_rejection,
)

TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]*$")
INVALID_MESSAGES = {
    "job_deleted": "原岗位或 JD 已删除，旧工作台内容与提案不再展示。",
    "jd_changed": "岗位 JD 已更新到新版本，旧工作台内容不再展示或应用；原提案已标为待复核。",
    "job_unavailable": "岗位来源许可、核验或有效期已变化，旧工作台内容不再展示。",
    "resume_deleted": "基线简历已被删除，旧工作台内容不再展示。",
    "resume_changed": "基线简历已有新版本，旧工作台内容不再展示或应用。",
    "consent_revoked": "匹配用途授权已撤回，匹配报告及改写工作台旧结果不再展示。",
    "model_unavailable": "模型已停用或配置已移除，旧结果不再展示或生成。",
    "authorization_changed": "模型接收方、用途或资料范围已变化，请重新核对并授权。",
    "selection_changed": "已选用事实已变化，请重新运行岗位匹配后再生成新建议。",
    "facts_unavailable": "相关岗位、简历或事实已不可用，旧结果不再展示。",
    "input_unavailable": "所选输入已不可用，旧结果不再展示。",
    "job_expired": "岗位快照已过期或核验失效，旧结果不再展示。",
    "permission_unavailable": "岗位来源许可已暂停或失效，旧结果不再展示。",
    "report_incomplete": "匹配报告内容不完整，旧结果不再展示。",
}


def _positive_id(value):
    if not isinstance(value, str) or not value.isdecimal() or len(value) > 19:
        raise ValueError
    value = int(value)
    if not 0 < value < 2**63:
        raise ValueError
    return value


def _token(value):
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 64
        or not TOKEN_PATTERN.fullmatch(value)
    ):
        raise RewriteConflict("请求标识无效，请刷新页面后重试。")
    return value


def _draft_for_binding(user, run):
    return RewriteDraft.objects.filter(
        user=user,
        job_id=run.job_id,
        jd_version_id=run.jd_version_id,
        resume_version_id=run.resume_version_id,
        selection_hash=run.selection_hash,
    ).first()


def _newer_valid_run(user, run):
    candidates = MatchRun.objects.filter(
        user=user,
        job_id=run.job_id,
        jd_version_id=run.jd_version_id,
        resume_version_id=run.resume_version_id,
        selection_hash=run.selection_hash,
        status=MatchRun.Status.SUCCEEDED,
        pk__gt=run.pk,
    ).order_by("-pk")[:3]
    for candidate in candidates:
        _, state = get_match_run(user, candidate.pk)
        if state.valid:
            return candidate
    return None


def _counts(draft):
    proposals = list(
        draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).values_list("status", flat=True)
    )
    return {
        "total": len(proposals),
        "unprocessed": sum(
            status in (
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.NEEDS_REVIEW,
            )
            for status in proposals
        ),
        "accepted": proposals.count(RewriteProposal.Status.ACCEPTED),
        "rejected": proposals.count(RewriteProposal.Status.REJECTED),
        "needs_review": proposals.count(RewriteProposal.Status.NEEDS_REVIEW),
    }


def _invalid_render(request, run, reason="", fallback=""):
    message = INVALID_MESSAGES.get(reason, fallback or "当前绑定或授权已失效，旧结果不再展示。")
    return render(request, "rewriting/workbench.html", {
        "kind": "rewriting",
        "run": run,
        "invalid": True,
        "invalid_reason": reason,
        "invalid_message": message,
        "matching_entry_url": (
            f"{reverse('matching:index')}?job_id={run.job_id}"
            f"&jd_version_id={run.jd_version_id}"
            f"&resume_version_id={run.resume_version_id}"
        ),
    })


@never_cache
def index(request):
    user = request.user
    runs = MatchRun.objects.filter(
        user=user, status=MatchRun.Status.SUCCEEDED
    ).select_related("job_version", "resume_revision").order_by("-created_at", "-pk")[:40]
    valid_runs = []
    for run in runs:
        _, state = get_match_run(user, run.pk)
        if state.valid:
            valid_runs.append(run)
            if len(valid_runs) >= 20:
                break
    drafts = []
    for draft in RewriteDraft.objects.filter(user=user, source_run__isnull=False).select_related(
        "source_run__job_version", "source_run__resume_revision"
    ).order_by("-updated_at", "-pk")[:30]:
        drafts.append({"draft": draft, "counts": _counts(draft)})
    jobs = list(
        available_job_versions(user)
        .select_related("record")
        .order_by("-record__updated_at", "-pk")[:30]
    )
    return render(request, "rewriting/index.html", {
        "kind": "rewriting",
        "valid_runs": valid_runs,
        "drafts": drafts,
        "jobs": jobs,
    })


@never_cache
def job_workbench(request, pk):
    user = request.user
    version = (
        available_job_versions(user)
        .filter(record_id=pk)
        .select_related("record")
        .first()
    )
    if not version:
        raise Http404
    job = version.record
    candidates = MatchRun.objects.filter(
        user=user,
        job_id=job.pk,
        jd_version_id=version.pk,
        status=MatchRun.Status.SUCCEEDED,
    ).select_related("resume_revision").order_by("-created_at", "-pk")[:30]
    valid_runs = []
    for run in candidates:
        _, state = get_match_run(user, run.pk)
        if state.valid:
            valid_runs.append(run)
    drafts = []
    for draft in RewriteDraft.objects.filter(
        user=user, job_id=job.pk, jd_version_id=version.pk, source_run__isnull=False
    ).order_by("-updated_at", "-pk"):
        drafts.append({"draft": draft, "counts": _counts(draft)})
    return render(request, "rewriting/job.html", {
        "kind": "rewriting",
        "job": job,
        "version": version,
        "valid_runs": valid_runs,
        "drafts": drafts,
        "matching_url": (
            f"{reverse('matching:index')}?job_id={job.pk}&jd_version_id={version.pk}"
        ),
    })


def _proposal_rows(draft, *, content_locked):
    category_labels = dict(Category.choices)
    rows = []
    proposals = list(
        draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).prefetch_related("evidence", "decisions").order_by("position", "pk")
    )
    for proposal in proposals:
        decisions = list(proposal.decisions.order_by("created_at", "pk"))
        last = decisions[-1] if decisions else None
        active_acceptance = bool(
            last
            and last.action in (
                RewriteDecision.Action.ACCEPT,
                RewriteDecision.Action.EDIT_ACCEPT,
            )
            and proposal.status in (
                RewriteProposal.Status.ACCEPTED,
                RewriteProposal.Status.NEEDS_REVIEW,
            )
        )
        evidence = [
            {
                "evidence": evidence,
                "category_label": category_labels.get(
                    evidence.category, evidence.category
                ),
            }
            for evidence in proposal.evidence.all()
        ]
        rows.append({
            "proposal": proposal,
            "evidence": evidence,
            "decisions": decisions,
            "active_acceptance": active_acceptance,
            "can_accept": (
                not content_locked
                and proposal.status == RewriteProposal.Status.PENDING
            ),
            "can_reject": (
                not content_locked
                and proposal.status in (
                    RewriteProposal.Status.PENDING,
                    RewriteProposal.Status.NEEDS_REVIEW,
                )
            ),
            "can_undo_reject": (
                not content_locked
                and proposal.status == RewriteProposal.Status.REJECTED
            ),
            "can_undo_accept": (
                not content_locked
                and proposal.status in (
                    RewriteProposal.Status.ACCEPTED,
                    RewriteProposal.Status.NEEDS_REVIEW,
                )
                and active_acceptance
            ),
            "accept_token": secrets.token_urlsafe(24),
            "edit_token": secrets.token_urlsafe(24),
            "reject_token": secrets.token_urlsafe(24),
            "undo_accept_token": secrets.token_urlsafe(24),
            "undo_reject_token": secrets.token_urlsafe(24),
        })
    return rows, proposals


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def workbench(request, pk):
    user = request.user
    run = get_object_or_404(MatchRun, user=user, pk=pk)
    if request.method == "POST":
        return _handle_post(request, run)

    newer = _newer_valid_run(user, run)
    if newer:
        return redirect("rewriting:workbench", pk=newer.pk)
    run, match_state = get_match_run(user, run.pk)
    draft = _draft_for_binding(user, run)
    if run.status in (MatchRun.Status.PROCESSING, MatchRun.Status.FAILED):
        return _invalid_render(
            request,
            run,
            run.error_code,
            run.error_message,
        )
    if draft is None and not match_state.valid:
        return _invalid_render(request, run, run.error_code, run.error_message)
    if draft is None:
        draft = get_or_create_draft(user, run, match_state.inputs)
    elif draft.source_run_id != run.pk and match_state.valid:
        draft = get_or_create_draft(user, run, match_state.inputs)
    state = sync_draft(user, draft)
    if not state.visible:
        return _invalid_render(request, run, state.reason)
    return _render_workbench(request, run, match_state, state)


def _render_workbench(request, run, match_state, state):
    draft = state.draft
    counts = _counts(draft)
    proposals = list(
        draft.proposals.exclude(
            generation__consent__revoked_at__isnull=False
        ).order_by("position", "pk")
    )
    current = next(
        (
            proposal for proposal in proposals
            if proposal.status in (
                RewriteProposal.Status.PENDING,
                RewriteProposal.Status.NEEDS_REVIEW,
            )
        ),
        None,
    )
    if counts["unprocessed"]:
        next_step = "继续逐项审核"
    elif counts["total"]:
        next_step = "逐项已处理，请核对终审依据"
    else:
        next_step = "先核对范围并生成待审提案"
    has_generated = bool(
        counts["total"]
        or draft.hints.exists()
        or draft.generations.filter(
            status=RewriteGeneration.Status.SUCCEEDED
        ).exists()
        or draft.body_version > 1
    )
    content_locked = (
        state.consent_revoked
        and not state.has_active_consent
        and has_generated
    )
    rows, _ = _proposal_rows(draft, content_locked=content_locked)
    latest_generation = (
        draft.generations.exclude(consent__revoked_at__isnull=False)
        .select_related("consent")
        .order_by("-created_at", "-pk")
        .first()
    )
    if not counts["total"] and latest_generation and latest_generation.outcome == "no_changes":
        next_step = "核对无需修改的理由与原文"
    category_labels = dict(Category.choices)
    facts = [
        fact | {
            "category_label": category_labels.get(fact["category"], fact["category"]),
        }
        for fact in sorted(state.selected_facts, key=lambda item: item["fact_version_id"])
    ]
    baseline_job_text = state.job["text"] if state.job else ""
    return render(request, "rewriting/workbench.html", {
        "kind": "rewriting",
        "invalid": False,
        "run": run,
        "match_state": match_state,
        "draft": draft,
        "state": state,
        "job": state.job,
        "resume_version": state.resume_version,
        "facts": facts,
        "payload_preview": (
            json.dumps(state.payload, ensure_ascii=False, indent=2)
            if state.payload is not None and not content_locked else ""
        ),
        "content_locked": content_locked,
        "counts": counts,
        "current": current,
        "next_step": next_step,
        "rows": rows,
        "hints": list(
            draft.hints.exclude(
                generation__consent__revoked_at__isnull=False
            ).order_by("position", "pk")
        ),
        "latest_generation": latest_generation,
        "generation_token": secrets.token_urlsafe(24),
        "revoke_token": secrets.token_urlsafe(24),
        "job_workbench_url": reverse("rewriting:job", args=[run.job_id]),
        "matching_report_url": (
            reverse("matching:report", args=[run.pk]) if match_state.valid else ""
        ),
        "matching_entry_url": (
            f"{reverse('matching:index')}?job_id={run.job_id}"
            f"&jd_version_id={run.jd_version_id}"
            f"&resume_version_id={run.resume_version_id}"
        ),
        "baseline_preview": draft.baseline_text,
        "job_text_preview": baseline_job_text,
    })


def _handle_post(request, run):
    action = request.POST.get("action", "")
    try:
        token = _token(request.POST.get("request_token", ""))
    except RewriteConflict as exc:
        messages.error(request, exc.message)
        return redirect("rewriting:workbench", pk=run.pk)

    if action == "proposal":
        draft = _draft_for_binding(request.user, run)
        if draft is None:
            raise Http404
        if draft.source_run_id != run.pk:
            newer = _newer_valid_run(request.user, run)
            if newer:
                messages.error(request, "页面已过期或匹配报告已重跑，请刷新后重新核对。")
                return redirect("rewriting:workbench", pk=newer.pk)
        try:
            proposal_id = _positive_id(request.POST.get("proposal_id"))
            proposal = get_object_or_404(
                RewriteProposal,
                user=request.user,
                pk=proposal_id,
                draft=draft,
            )
            body_version_raw = request.POST.get("draft_version")
            expected_version = (
                _positive_id(body_version_raw) if body_version_raw else None
            )
            op = request.POST.get("operation")
            if op == "accept":
                accept_proposal(
                    request.user,
                    proposal.pk,
                    request_token=token,
                    expected_body_version=expected_version,
                )
                messages.success(request, "已接受该提案并保存按岗草稿。")
            elif op == "edit_accept":
                accept_proposal(
                    request.user,
                    proposal.pk,
                    edited_text=request.POST.get("edited_text", ""),
                    request_token=token,
                    expected_body_version=expected_version,
                )
                messages.success(request, "已按编辑后的有据文本接受并保存按岗草稿。")
            elif op == "reject":
                reject_proposal(
                    request.user,
                    proposal.pk,
                    request_token=token,
                    expected_body_version=expected_version,
                )
                messages.success(request, "已拒绝该提案，正文和顺序保持不变。")
            elif op == "undo_reject":
                undo_rejection(
                    request.user,
                    proposal.pk,
                    request_token=token,
                    expected_body_version=expected_version,
                )
                messages.success(request, "已撤销拒绝，提案恢复相应状态。")
            elif op == "undo_accept":
                undo_acceptance(
                    request.user,
                    proposal.pk,
                    request_token=token,
                    expected_body_version=expected_version,
                )
                messages.success(request, "已撤销接受，仅撤回该提案造成的改动。")
            else:
                raise RewriteConflict("不支持的提案操作。")
        except (ValueError, RewriteConflict, RewriteValidationError) as exc:
            messages.error(
                request,
                getattr(exc, "message", None) or "提案操作无效，请刷新后重试。",
            )
        return redirect(f"{reverse('rewriting:workbench', args=[run.pk])}#proposals")

    if action not in ("authorize", "generate", "revoke"):
        raise Http404
    if action == "revoke":
        draft = _draft_for_binding(request.user, run)
        if draft is not None:
            revoke_rewrite_consents(request.user, draft=draft)
        else:
            revoke_rewrite_consents(request.user, run)
        messages.success(
            request,
            "已撤回本次“改写建议”授权。旧建议不再展示，也不会继续调用模型。",
        )
        return redirect("rewriting:workbench", pk=run.pk)

    run, match_state = get_match_run(request.user, run.pk)
    if not match_state.valid:
        messages.error(
            request,
            "当前匹配报告已失效，请先回到岗位匹配核对版本并重跑后再授权。",
        )
        return redirect("rewriting:workbench", pk=run.pk)
    draft = get_or_create_draft(request.user, run, match_state.inputs)
    state = sync_draft(request.user, draft)
    if not state.visible or state.payload is None:
        messages.error(
            request,
            state.payload_error or INVALID_MESSAGES.get(
                state.reason, "当前绑定或输入已变化，请重新核对。"
            ),
        )
        return redirect("rewriting:workbench", pk=run.pk)
    try:
        # Both actions can grant consent. Never substitute the current scope
        # for a missing or ambiguous confirmation from the workbench.
        checks = request.POST.getlist("consent")
        if (
            not state.scope or draft.source_run_id != run.pk
            or request.POST.getlist("scope") != [state.scope]
            or request.POST.getlist("action") != [action]
            or checks not in ([], ["on"])
        ):
            raise AuthorizationChanged
        consent = checks == ["on"]
        expected_scope = state.scope
        if action == "authorize":
            if not consent:
                messages.error(
                    request,
                    "请先核对接收方、用途、字段范围与版本，并勾选授权后再确认。",
                )
                return redirect("rewriting:workbench", pk=run.pk)
            authorize_rewrite(
                request.user,
                state.inputs,
                state.config,
                run,
                draft,
                state.payload,
                expected_scope=expected_scope,
            )
            messages.success(
                request,
                "已单独确认“改写建议”用途授权；M4 分析授权未被复用。",
            )
        else:
            generation = start_generation(
                request.user,
                draft.pk,
                consent=consent,
                expected_scope=expected_scope,
                request_token=token,
            )
            if generation.status == RewriteGeneration.Status.FAILED:
                messages.error(request, generation.error_message or "模型生成失败，未保存结果。")
            elif generation.status == RewriteGeneration.Status.NEEDS_RERUN:
                messages.error(request, generation.error_message or "授权或版本变化，结果未保存。")
            elif generation.outcome == RewriteGeneration.Outcome.NO_CHANGES:
                messages.success(
                    request,
                    f"分析成功且确实无需修改：{generation.no_changes_reason}",
                )
            elif generation.outcome == RewriteGeneration.Outcome.NEEDS_CHECK:
                messages.info(
                    request,
                    "分析成功，但部分断言缺少所选事实支持，已列为需要核对，不计入必须处理的修改。",
                )
            else:
                messages.success(
                    request,
                    f"已生成 {generation.proposal_count} 条待审提案，正文尚未自动修改。",
                )
    except (ConsentRequired, AuthorizationChanged, ModelUnavailable, RewriteUnavailable) as exc:
        messages.error(request, exc.message)
    return redirect("rewriting:workbench", pk=run.pk)
