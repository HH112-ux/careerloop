"""Per-binding authorization for sending minimized match inputs to a BYO model."""
import hashlib
import json

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from workspace.models import ModelConfig

from .models import MatchConsent

PURPOSE = "岗位证据匹配与贡献追问"
FIELDS = (
    "岗位标题、公司、JD正文（去除高置信联系方式片段）、目标简历正文（去除高置信联系方式片段）、"
    "显式选用的已确认事实文本及事实版本号"
)
SCOPE_VERSION = "m4-consent-v1"


class ConsentRequired(Exception):
    code = "consent_required"
    message = "尚未授权向当前模型接收方发送这些字段与版本，请核对后明确授权。"


class AuthorizationChanged(Exception):
    code = "authorization_changed"
    message = "模型接收方、用途、字段范围或绑定版本已变化，请重新核对并授权。"


class ModelUnavailable(Exception):
    code = "model_unavailable"
    message = "模型未启用或尚未配置，请先在模型设置中启用后重试。"


def _sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def selection_hash(user_id, selection):
    payload = {
        "owner_id": user_id,
        "job_id": selection.job_id,
        "jd_version_id": selection.jd_version_id,
        "resume_version_id": selection.resume_version_id,
        "fact_version_ids": sorted(selection.fact_version_ids),
    }
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def recipient_label(config):
    return f"{config.base_url} · {config.model}"


def consent_scope(inputs, config):
    selection = inputs.binding.selection
    facts = [
        {
            "fact_version_id": fact["fact_version_id"],
            "category": fact["category"],
            "text_sha256": _sha256(fact["text"]),
        }
        for fact in sorted(inputs.facts, key=lambda item: item["fact_version_id"])
    ]
    payload = {
        "version": SCOPE_VERSION,
        "owner_id": inputs.binding.owner_id,
        "job_id": selection.job_id,
        "jd_version_id": selection.jd_version_id,
        "resume_version_id": selection.resume_version_id,
        "fact_version_ids": sorted(selection.fact_version_ids),
        "job_title_sha256": _sha256(inputs.job["title"]),
        "company_sha256": _sha256(inputs.job["company"]),
        "jd_text_sha256": _sha256(inputs.job["text"]),
        "resume_text_sha256": _sha256(inputs.resume_text),
        "facts": facts,
        "purpose": PURPOSE,
        "field_scope": FIELDS,
        "config_id": config.pk,
        "base_url": config.base_url,
        "model_name": config.model,
    }
    return salted_hmac(
        "matching.consent",
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
        algorithm="sha256",
    ).hexdigest()


def active_config(user):
    return ModelConfig.objects.filter(user=user, enabled=True).first()


def active_consent(user, scope):
    return MatchConsent.objects.filter(user=user, scope=scope, revoked_at__isnull=True).first()


@transaction.atomic
def authorize(user, inputs, config, *, expected_scope=None):
    scope = consent_scope(inputs, config)
    if expected_scope is not None and expected_scope != scope:
        raise AuthorizationChanged
    selection = inputs.binding.selection
    consent, _ = MatchConsent.objects.update_or_create(
        user=user,
        job_id=selection.job_id,
        jd_version_id=selection.jd_version_id,
        resume_version_id=selection.resume_version_id,
        selection_hash=selection_hash(user.pk, selection),
        scope=scope,
        defaults={
            "fact_version_ids": sorted(selection.fact_version_ids),
            "base_url": config.base_url,
            "model_name": config.model,
            "purpose": PURPOSE,
            "field_scope": FIELDS,
            "granted_at": timezone.now(),
            "revoked_at": None,
        },
    )
    return consent


def assert_authorized(user, inputs, expected_scope):
    config = active_config(user)
    if not config:
        raise AuthorizationChanged
    if consent_scope(inputs, config) != expected_scope:
        raise AuthorizationChanged
    if not active_consent(user, expected_scope):
        raise AuthorizationChanged
    return config


def revoke_consents(user):
    return MatchConsent.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
