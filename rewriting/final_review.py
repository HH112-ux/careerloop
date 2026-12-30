"""Account-scoped final review. Rebuild the same snapshot at each trust boundary."""
import json
import re
from collections import Counter
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from django.utils.crypto import salted_hmac

from facts.models import Fact, Selection
from matching.models import MatchConsent, MatchItem, MatchRun
from workspace.discovery.jobs import FAIL, evaluate
from workspace.models import Job, JobVersion, ModelConfig, Resume, SearchIntent

from .analysis import claim_issues
from .approvals import approval_blockers, invalidate_approvals
from .blocks import (
    body_hash,
    clone_blocks,
    content_hash,
    normalize_newlines,
    normalize_text,
    render_blocks,
)
from .models import RewriteApproval, RewriteConsent, RewriteDraft, RewriteGeneration
from .services import DraftState, sync_draft


@dataclass
class Review:
    draft: RewriteDraft
    state: DraftState
    visible: bool
    status: str = "草稿"
    blockers: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    reason: str = ""
    digest: str = ""
    token: str = ""
    approval: RewriteApproval | None = None
    editable: bool = False

    @property
    def fact_ids(self):
        return [fact["fact_version_id"] for fact in self.facts]


def locked_draft(user, pk):
    """Called inside atomic. Follow M5's user → draft order, then lock writers'
    parent rows too (a newly inserted revision has no row to lock yet).
    """
    get_user_model().objects.select_for_update().get(pk=user.pk)
    # save_rewrite_output locks generation and consent before touching the
    # draft. Match that order so a finishing model call cannot deadlock review.
    list(RewriteGeneration.objects.select_for_update().filter(
        user=user, draft_id=pk,
    ).values_list("pk", flat=True))
    list(RewriteConsent.objects.select_for_update().filter(
        user=user, generations__draft_id=pk,
    ).values_list("pk", flat=True))
    draft = get_object_or_404(RewriteDraft.objects.select_for_update(), user=user, pk=pk)
    for rows in (
        Job.objects.filter(user=user, pk=draft.job_id),
        Resume.objects.filter(user=user, versions__pk=draft.resume_version_id),
        Fact.objects.filter(source__record__user=user, versions__pk__in=draft.fact_version_ids),
        Selection.objects.filter(jd_id=draft.jd_version_id, resume_id=draft.resume_version_id),
        ModelConfig.objects.filter(user=user),
        SearchIntent.objects.filter(user=user)[:1],
        MatchRun.objects.filter(user=user, selection_hash=draft.selection_hash),
        MatchConsent.objects.filter(user=user, runs=draft.source_run),
        MatchItem.objects.filter(run=draft.source_run),
        draft.proposals.all(),
        draft.approvals.filter(status=RewriteApproval.Status.VALID),
    ):
        list(rows.select_for_update().values_list("pk", flat=True))
    return draft


def _non_claim(text):
    # M3 omits headings and contact lines. Never exempt a whole line just
    # because it contains an address or number alongside a factual claim.
    if text.strip("# ：:") in {"教育背景", "教育经历", "专业技能", "技能", "项目经历",
                             "实习经历", "工作经历", "个人贡献"}:
        return True
    return bool(re.fullmatch(
        r"(?:(?:邮箱|Email|电话|手机|联系方式)[:： ]*)?"
        r"(?:[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+[.][a-zA-Z]+|(?:[+]86[- ]?)?1[3-9][0-9]{9})",
        text,
    ))


def _partition_fact_ids(text, segments):
    """Partition text verbatim into distinct selected fact versions, in order."""
    by_piece = {}
    for fact_id, piece in sorted(segments):
        by_piece.setdefault(piece, []).append(fact_id)
    pieces = sorted(
        by_piece.items(),
        key=lambda item: (-len(item[0]), item[1][0]),
    )
    if not pieces:
        return []

    memo = {}

    def search(cursor, used):
        key = (cursor, used)
        if key in memo:
            return memo[key]
        if cursor == len(text):
            memo[key] = ()
            return ()
        for index, (piece, fact_ids) in enumerate(pieces):
            if used[index] >= len(fact_ids) or not text.startswith(piece, cursor):
                continue
            counts = list(used)
            counts[index] += 1
            rest = search(cursor + len(piece), tuple(counts))
            if rest is not None:
                memo[key] = (index,) + rest
                return memo[key]
        memo[key] = None
        return None

    path = search(0, (0,) * len(pieces))
    if path is None:
        return []
    counts = [0] * len(pieces)
    covering = []
    for index in path:
        covering.append(pieces[index][1][counts[index]])
        counts[index] += 1
    return covering


def _split_fact_ids(text, split_groups):
    for segments in split_groups.get(text, {}).values():
        covering = _partition_fact_ids(text, segments)
        if len(covering) > 1:
            return covering
    return []


def _normalize_legacy_line_endings(draft):
    """Canonicalize legacy CRLF drafts before exposing or approving them."""
    if "\x00" in draft.body_text or "\r" not in draft.body_text:
        return False
    if (render_blocks(draft.blocks) != draft.body_text
            or content_hash(draft.body_text, draft.blocks) != (
                draft.content_hash, draft.body_hash, draft.order_hash)):
        return False
    blocks = clone_blocks(draft.blocks)
    for block in blocks:
        block["text"] = normalize_newlines(block["text"])
    body = render_blocks(blocks)
    if body == draft.body_text:
        return False
    digest, body_digest, order_digest = content_hash(body, blocks)
    draft.blocks = blocks
    draft.body_text = body
    draft.body_hash = body_digest
    draft.order_hash = order_digest
    draft.content_hash = digest
    draft.save(update_fields=[
        "blocks", "body_text", "body_hash", "order_hash", "content_hash", "updated_at",
    ])
    return True


def _check_body(review, proposals):
    draft = review.draft
    if (not draft.body_text.strip() or "\x00" in draft.body_text
            or render_blocks(draft.blocks) != draft.body_text
            or content_hash(draft.body_text, draft.blocks) != (
                draft.content_hash, draft.body_hash, draft.order_hash)):
        review.blockers.append("正文为空或与保存的段落及顺序不一致，请重新核对。")
        return
    selected = {f["fact_version_id"]: f for f in review.state.selected_facts
                if f["fact_version_id"] in draft.fact_version_ids and f["confirmed"]}
    # Never treat a source line number as evidence: facts can be split or corrected.
    by_text = {}
    for pk, fact in selected.items():
        text = normalize_newlines(fact["text"]).strip()
        if text:
            by_text[text] = pk
    fact_rows = {
        row.pk: row
        for row in Fact.objects.filter(
            pk__in=[fact["fact_id"] for fact in selected.values()],
            source__record__user=draft.user,
        ).select_related("source")
    }
    split_groups = {}
    for pk, fact in selected.items():
        row = fact_rows.get(fact["fact_id"])
        if (not row or not row.line
                or fact["resume_version_id"] != row.source_id):
            continue
        lines = row.source.text.splitlines()
        if row.line > len(lines):
            continue
        quote = normalize_newlines(lines[row.line - 1]).strip()
        piece = normalize_newlines(fact["text"])
        if not quote or not piece.strip():
            continue
        split_groups.setdefault(quote, {}).setdefault(
            (row.source_id, row.line), []
        ).append((pk, piece))
    cited = set(draft.source_run.items.filter(
        kind=MatchItem.KIND_HARD, conclusion=MatchItem.CONCLUSION_GAP,
        evidence__isnull=False,
    ).values_list("evidence__fact_version_pk", flat=True))
    changes = {}
    for proposal in proposals:
        if proposal.status != "accepted":
            continue
        ids = {ev.fact_version_pk for ev in proposal.evidence.all()}
        cited.update(ids)
        if proposal.kind in ("modify", "add"):
            key = proposal.target_block_id or f"ins-{proposal.pk}"
            changes.setdefault(key, set()).update(ids)
    original = {f"b{i}": line.strip() for i, line in
                enumerate(normalize_text(draft.baseline_text).split("\n"), 1)}
    original_texts = {text for text in original.values() if text}
    current_by_id = {
        block["id"]: normalize_newlines(block["text"]).strip()
        for block in draft.blocks
    }
    moved_non_claims = Counter()
    for original_id, original_text in original.items():
        if (original_text and _non_claim(original_text)
                and current_by_id.get(original_id) != original_text):
            moved_non_claims[original_text] += 1
    # A manual reorder may assign a fresh block ID to an unchanged line.
    # Carry forward evidence only for the exact wording from an accepted edit.
    moved = {}
    for decision in draft.decisions.filter(
        proposal__in=[p for p in proposals if p.status == "accepted"],
        action__in=["accept", "edit_accept"],
    ):
        effect = decision.effect
        source = effect.get("block_id")
        if source in changes:
            moved[normalize_newlines(
                effect.get("after_text") or effect.get("applied_text") or ""
            ).strip()] = source
    missing = []
    for position, block in enumerate(draft.blocks, 1):
        text = normalize_newlines(block["text"]).strip()
        if not text:
            continue
        if text in by_text:
            cited.add(by_text[text])
            continue
        key = block["id"]
        if original.get(key) == text and _non_claim(text):
            continue
        if key not in changes:
            moved_key = moved.get(text)
            if moved_key in changes:
                key = moved_key
        if key in changes:
            ids = changes[key].copy()
            if original.get(key) in by_text:
                ids.add(by_text[original[key]])
            if ids and ids <= selected.keys() and not claim_issues(
                text, [selected[i]["text"] for i in sorted(ids)]
            ):
                cited.update(ids)
                continue
        if _non_claim(text) and moved_non_claims[text] > 0:
            moved_non_claims[text] -= 1
            continue
        if text in original_texts:
            covering = _split_fact_ids(text, split_groups)
            if covering:
                cited.update(covering)
                continue
        missing.append(str(position))
    if missing:
        review.blockers.append("第 " + "、".join(missing) + " 段缺少已确认依据。请在个人档案确认并选用对应事实后重跑匹配，或修订正文。")
    if not cited or not cited <= selected.keys():
        review.blockers.append("缺少有效的已选确认事实，请先核对事实版本。")
    review.facts = [selected[i] for i in sorted(cited) if i in selected]


def _check_conflicts(review, jd):
    draft = review.draft
    intent = SearchIntent.objects.filter(user=draft.user).first()
    if intent and (jd.record.source or intent.selected_id == jd.pk):
        _, _, rows = evaluate(intent.conditions, jd.metadata)
        review.warnings.extend(row for row in rows if row.startswith("硬条件") and row.endswith(FAIL))
    for item in draft.source_run.items.all():
        if item.conclusion == MatchItem.CONCLUSION_CONFLICT:
            review.blockers.append(f"事实冲突尚未解决：{item.jd_quote} · {item.reason}。请核对事实并重新匹配。")
        elif item.kind == MatchItem.KIND_HARD and item.conclusion == MatchItem.CONCLUSION_GAP:
            review.warnings.append(f"{item.requirement} · JD「{item.jd_quote}」 · {item.reason}")


def inspect_review(user, draft):
    state = sync_draft(user, draft)
    run = draft.source_run
    run.refresh_from_db()
    review = Review(draft, state, state.visible and not state.consent_revoked)
    if not review.visible:
        invalidate_approvals(draft, "review_unavailable", user=user)
        review.status = "需复核"
        return review
    if _normalize_legacy_line_endings(draft):
        invalidate_approvals(draft, "line_endings_normalized", user=user)

    review.blockers = approval_blockers(user, draft, state=state)
    generation = draft.generations.filter(
        user=user, consent__user=user, consent__revoked_at__isnull=True,
    ).first()
    proposals = list(draft.proposals.filter(
        generation__consent__isnull=False, generation__consent__revoked_at__isnull=True,
    ).prefetch_related("evidence"))
    jd = JobVersion.objects.select_related("record").get(pk=draft.jd_version_id, record__user=user)
    previous = draft.approvals.filter(user=user).first()
    # A change to a selected but unused fact invalidates the M4 report. Preserve
    # only an already confirmed, independently identical M6 snapshot (R12).
    retain = bool(
        previous and previous.final_hash and previous.status == RewriteApproval.Status.VALID
        and run.status == MatchRun.Status.NEEDS_RERUN and run.error_code == "selection_changed"
        and run.consent_id and not run.consent.revoked_at
        and (run.consent.base_url, run.consent.model_name) == (state.config.base_url, state.config.model)
        and not run.items.filter(conclusion__in=["gap", "conflict_review"]).exists()
    )
    if (not run.consent_id or (not retain and (run.status != MatchRun.Status.SUCCEEDED or not state.inputs))
            or (run.job_id, run.jd_version_id, run.resume_version_id, run.selection_hash)
            != (draft.job_id, draft.jd_version_id, draft.resume_version_id, draft.selection_hash)):
        review.blockers.append("匹配依据已变化，请重新匹配并核对提案。")
    else:
        _check_conflicts(review, jd)
    if (not generation or generation.status != RewriteGeneration.Status.SUCCEEDED
            or generation.match_run_id != run.pk or generation.consent_scope != generation.consent.scope):
        review.blockers.append("请先在工作台成功完成本版改写分析。处理中、失败或过期结果不能终审。")
    elif not proposals:
        if (generation.outcome != RewriteGeneration.Outcome.NO_CHANGES
                or not generation.no_changes_reason.strip() or (not retain and generation.consent_scope != state.scope)
                or generation.proposal_count or generation.hint_count):
            review.blockers.append("当前正文缺少有效的无需修改说明，请重新分析。")
        else:
            review.reason = generation.no_changes_reason
    _check_body(review, proposals)
    review.editable = bool(state.inputs and proposals and not any(
        p.status in ("pending", "needs_review") for p in proposals
    ))
    # Include decision timestamps and selection identities to reject ABA changes.
    references = list(Selection.objects.filter(
        jd=jd, resume=state.resume_version, version_id__in=review.fact_ids,
    ).order_by("pk").values_list("pk", "version_id"))
    snapshot = [
        user.pk, draft.pk, draft.job_id, jd.pk, jd.text, draft.resume_version_id,
        draft.body_version, draft.content_hash, run.pk, run.consent_id,
        run.consent and run.consent.granted_at, state.config.pk, state.config.consent_revision,
        generation and [generation.pk, generation.consent_id, generation.outcome],
        review.reason, review.warnings, review.blockers, review.facts, references,
        [(p.pk, p.status, p.updated_at) for p in proposals],
    ]
    review.digest = body_hash(json.dumps(snapshot, sort_keys=True, default=str))
    if previous and previous.status == RewriteApproval.Status.VALID:
        if (not review.blockers and previous.final_hash == review.digest
                and previous.fact_version_ids == review.fact_ids
                and previous.acknowledged_conflicts == bool(review.warnings)):
            review.approval = previous
        else:
            invalidate_approvals(draft, "final_binding_changed", user=user)
    if retain and not review.approval:
        review.blockers.append("请重新匹配后再终审。")
    last_invalid = draft.approvals.filter(user=user, status="invalidated").first()
    review.token = salted_hmac(
        "rewrite.final", f"{review.digest}:{last_invalid and last_invalid.pk}", algorithm="sha256",
    ).hexdigest()
    if review.approval:
        review.status = "已确认"
    elif previous or draft.state == "needs_review" or not state.inputs:
        review.status = "需复核"
    elif not review.blockers:
        review.status = "待终审"
    return review
