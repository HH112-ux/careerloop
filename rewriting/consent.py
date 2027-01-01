"""Independent per-binding authorization for rewrite suggestions."""
import hashlib
import json

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from matching.consent import (
    AuthorizationChanged,
    ModelUnavailable,
    active_config,
    recipient_label,
    selection_hash,
)
from workspace.models import ModelConfig

from .analysis import build_rewrite_payload
from .models import RewriteConsent

PURPOSE = "岗位事实约束的简历改写提案"
FIELDS = (
    "岗位：标题、公司、JD正文（job.title、job.company、job.text）；"
    "当前按岗草稿：稳定段落编号与文本（blocks[].block_id、blocks[].text）；"
    "显式选用的已确认事实：事实版本ID、类别与文本"
    "（facts[].fact_version_id、facts[].category、facts[].text）；"
    "有效匹配报告：匹配条目ID、要求、JD原句、结论、理由与该条目引用的事实版本ID列表"
    "（matching_focus[].item_id、matching_focus[].requirement、matching_focus[].jd_quote、"
    "matching_focus[].conclusion、matching_focus[].reason、matching_focus[].fact_version_ids，"
    "其中事实版本ID仅保留本次选用集合）；"
    "均去除高置信联系方式片段；不含原始链接、来源编号、联系方式、历史审批或其他岗位上下文"
)
SCOPE_VERSION = "m5-rewrite-consent-v1"


class ConsentRequired(Exception):
    code = "consent_required"
    message = "尚未针对“改写建议”用途授权发送这些字段与版本，请核对后明确授权。"


def _sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def rewrite_scope(inputs, config, run, draft, payload):
    selection = inputs.binding.selection
    canonical_payload = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    scope_payload = {
        "version": SCOPE_VERSION,
        "owner_id": inputs.binding.owner_id,
        "match_run_id": run.pk,
        "job_id": selection.job_id,
        "jd_version_id": selection.jd_version_id,
        "resume_version_id": selection.resume_version_id,
        "fact_version_ids": sorted(selection.fact_version_ids),
        "selection_hash": selection_hash(inputs.binding.owner_id, selection),
        "payload_sha256": _sha256(canonical_payload),
        "blocks_sha256": _sha256(json.dumps(
            payload["blocks"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )),
        "draft_binding": {
            "job_id": draft.job_id,
            "jd_version_id": draft.jd_version_id,
            "resume_version_id": draft.resume_version_id,
            "fact_version_ids": draft.sorted_fact_version_ids,
        },
        "purpose": PURPOSE,
        "field_scope": FIELDS,
        "config_id": config.pk,
        "base_url": config.base_url,
        "model_name": config.model,
    }
    scope = salted_hmac(
        "rewriting.consent",
        json.dumps(scope_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
        algorithm="sha256",
    ).hexdigest()
    # A retry form rendered while authorized has a prechecked consent box.
    # Bind it to the last revocation so it cannot silently grant again.
    history = RewriteConsent.objects.filter(user_id=inputs.binding.owner_id, match_run=run)
    revoked_id = history.filter(revoked_at__isnull=False).order_by("-pk").values_list(
        "pk", flat=True
    ).first()
    if revoked_id is None or history.filter(scope=scope, revoked_at=None).exists():
        # Keep already-active grants issued before revocation binding was added.
        return scope
    return salted_hmac(
        "rewriting.consent.revocation", f"{scope}:{revoked_id}", algorithm="sha256"
    ).hexdigest()


def active_rewrite_consent(user, scope):
    return RewriteConsent.objects.filter(
        user=user,
        scope=scope,
        revoked_at__isnull=True,
    ).order_by("-pk").first()


@transaction.atomic
def authorize_rewrite(user, inputs, config, run, draft, payload, *, expected_scope=None):
    from .services import sync_draft

    if not expected_scope or inputs.binding.owner_id != user.pk:
        raise AuthorizationChanged
    get_user_model().objects.select_for_update().get(pk=user.pk)
    scope = rewrite_scope(inputs, config, run, draft, payload)
    if expected_scope != scope:
        raise AuthorizationChanged
    # Recheck the confirmed snapshot under the same owner lock as revocation.
    # A scope calculated from stale objects must not grant access to a new draft.
    try:
        current = sync_draft(user, draft, persist=False)
    except Http404:
        raise AuthorizationChanged from None
    if not current.visible or current.scope != scope or current.draft.source_run_id != run.pk:
        raise AuthorizationChanged
    selection = inputs.binding.selection
    selection_digest = selection_hash(user.pk, selection)
    active = RewriteConsent.objects.filter(
        user=user,
        match_run=run,
        selection_hash=selection_digest,
        scope=scope,
        revoked_at__isnull=True,
    ).order_by("-pk").first()
    if active is not None:
        return active
    return RewriteConsent.objects.create(
        user=user,
        match_run=run,
        job_id=selection.job_id,
        jd_version_id=selection.jd_version_id,
        resume_version_id=selection.resume_version_id,
        fact_version_ids=sorted(selection.fact_version_ids),
        selection_hash=selection_digest,
        scope=scope,
        base_url=config.base_url,
        model_name=config.model,
        purpose=PURPOSE,
        field_scope=FIELDS,
        granted_at=timezone.now(),
        revoked_at=None,
    )


def assert_rewrite_authorized(
    user, inputs, expected_scope, *, run, draft, payload, consent=None
):
    config = active_config(user)
    if not config:
        raise AuthorizationChanged
    if rewrite_scope(inputs, config, run, draft, payload) != expected_scope:
        raise AuthorizationChanged
    active = active_rewrite_consent(user, expected_scope)
    if not active or (consent is not None and active.pk != consent.pk):
        raise AuthorizationChanged
    return config


@transaction.atomic
def revoke_rewrite_consents(user, match_run=None, *, draft=None):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    queryset = RewriteConsent.objects.filter(user=user, revoked_at__isnull=True)
    if draft is not None:
        from .models import RewriteGeneration

        generation_consents = RewriteGeneration.objects.filter(
            user=user, draft=draft
        ).values_list("consent_id", flat=True)
        queryset = queryset.filter(
            Q(match_run_id=draft.source_run_id) | Q(pk__in=generation_consents)
        )
    elif match_run is not None:
        queryset = queryset.filter(match_run=match_run)
    return queryset.update(revoked_at=timezone.now())


__all__ = [
    "AuthorizationChanged",
    "ConsentRequired",
    "FIELDS",
    "ModelUnavailable",
    "PURPOSE",
    "active_config",
    "active_rewrite_consent",
    "assert_rewrite_authorized",
    "authorize_rewrite",
    "build_rewrite_payload",
    "recipient_label",
    "revoke_rewrite_consents",
    "rewrite_scope",
]
