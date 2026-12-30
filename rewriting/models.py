from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from facts.models import FactVersion
from matching.models import MatchItem, MatchRun


class RewriteConsent(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_consents")
    match_run = models.ForeignKey(MatchRun, on_delete=models.CASCADE,
                                  related_name="rewrite_consents")
    job_id = models.PositiveBigIntegerField()
    jd_version_id = models.PositiveBigIntegerField()
    resume_version_id = models.PositiveBigIntegerField()
    fact_version_ids = models.JSONField(default=list)
    selection_hash = models.CharField(max_length=64)
    scope = models.CharField(max_length=64)
    base_url = models.CharField(max_length=500)
    model_name = models.CharField(max_length=160)
    purpose = models.CharField(max_length=80)
    field_scope = models.TextField()
    granted_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "match_run", "selection_hash", "scope"],
                condition=Q(revoked_at__isnull=True),
                name="unique_active_rewrite_consent",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "match_run", "revoked_at"],
                         name="rewrite_consent_run_idx"),
        ]


class RewriteDraft(models.Model):
    last_used_at = models.DateTimeField(default=timezone.now, db_index=True)

    class State(models.TextChoices):
        ACTIVE = "active", "可审核"
        NEEDS_REVIEW = "needs_review", "待复核"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_drafts")
    source_run = models.ForeignKey(MatchRun, null=True, on_delete=models.PROTECT,
                                   related_name="rewrite_drafts")
    job_id = models.PositiveBigIntegerField()
    jd_version_id = models.PositiveBigIntegerField()
    resume_version_id = models.PositiveBigIntegerField()
    fact_version_ids = models.JSONField(default=list)
    selection_hash = models.CharField(max_length=64)
    baseline_text = models.TextField()
    blocks = models.JSONField(default=list)
    body_text = models.TextField()
    body_version = models.PositiveIntegerField(default=1)
    body_hash = models.CharField(max_length=64)
    order_hash = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64)
    state = models.CharField(max_length=20, choices=State.choices, default=State.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "job_id", "jd_version_id", "resume_version_id",
                        "selection_hash"],
                name="unique_rewrite_draft_binding",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "job_id", "jd_version_id"],
                         name="rewrite_draft_job_idx"),
        ]

    @property
    def sorted_fact_version_ids(self):
        return sorted(self.fact_version_ids)


class RewriteGeneration(models.Model):
    class Status(models.TextChoices):
        PROCESSING = "processing", "处理中"
        SUCCEEDED = "succeeded", "成功"
        FAILED = "failed", "失败"
        INVALID = "invalid", "已失效"
        NEEDS_RERUN = "needs_rerun", "需重跑"

    class Outcome(models.TextChoices):
        PROPOSALS = "proposals", "发现可审提案"
        NO_CHANGES = "no_changes", "确实无需修改"
        NEEDS_CHECK = "needs_check", "需核对或补充"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_generations")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="generations")
    match_run = models.ForeignKey(MatchRun, on_delete=models.PROTECT,
                                  related_name="rewrite_generations")
    consent = models.ForeignKey(RewriteConsent, null=True, blank=True,
                                on_delete=models.SET_NULL,
                                related_name="generations")
    request_token = models.CharField(max_length=64, blank=True)
    consent_scope = models.CharField(max_length=64)
    recipient = models.CharField(max_length=700)
    provider = models.CharField(max_length=40, default="openai-compatible")
    prompt_version = models.CharField(max_length=24, default="rewrite-v1")
    status = models.CharField(max_length=20, choices=Status.choices,
                              default=Status.PROCESSING)
    outcome = models.CharField(max_length=20, choices=Outcome.choices, blank=True)
    no_changes_reason = models.TextField(blank=True)
    error_code = models.CharField(max_length=48, blank=True)
    error_message = models.CharField(max_length=240, blank=True)
    proposal_count = models.PositiveSmallIntegerField(default=0)
    hint_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "request_token"],
                condition=~Q(request_token=""),
                name="unique_rewrite_generation_request",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "draft", "created_at"],
                         name="rewrite_generation_idx"),
        ]


class RewriteProposal(models.Model):
    class Kind(models.TextChoices):
        ADD = "add", "新增"
        MODIFY = "modify", "改写"
        DELETE = "delete", "整段删除"
        REORDER = "reorder", "排序"

    class Status(models.TextChoices):
        PENDING = "pending", "待处理"
        ACCEPTED = "accepted", "已接受"
        REJECTED = "rejected", "已拒绝"
        NEEDS_REVIEW = "needs_review", "待复核"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_proposals")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="proposals")
    generation = models.ForeignKey(RewriteGeneration, null=True, blank=True,
                                   on_delete=models.SET_NULL,
                                   related_name="proposals")
    position = models.PositiveIntegerField()
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=16, choices=Status.choices,
                              default=Status.PENDING)
    target_block_id = models.CharField(max_length=80, blank=True)
    target_block_revision = models.PositiveIntegerField(null=True, blank=True)
    anchor_block_id = models.CharField(max_length=80, blank=True)
    placement = models.CharField(max_length=10, blank=True)
    original_text = models.TextField(blank=True)
    suggested_text = models.TextField(blank=True)
    order_before = models.JSONField(default=list)
    order_after = models.JSONField(default=list)
    reason = models.TextField()
    jd_quote = models.TextField()
    jd_version_id = models.PositiveBigIntegerField()
    matching_item = models.ForeignKey(MatchItem, null=True, blank=True,
                                      on_delete=models.SET_NULL,
                                      related_name="rewrite_proposals")
    source_requirement = models.TextField(blank=True)
    status_before_accept = models.CharField(max_length=16, blank=True)
    status_before_reject = models.CharField(max_length=16, blank=True)
    affected_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "position"],
                                    name="rewrite_proposal_position"),
        ]
        indexes = [
            models.Index(fields=["user", "draft", "status"],
                         name="rewrite_proposal_status_idx"),
        ]


class RewriteEvidence(models.Model):
    proposal = models.ForeignKey(RewriteProposal, on_delete=models.CASCADE,
                                 related_name="evidence")
    position = models.PositiveSmallIntegerField()
    fact_id = models.PositiveBigIntegerField()
    fact_version_pk = models.PositiveBigIntegerField()
    fact_version = models.ForeignKey(FactVersion, null=True, blank=True,
                                     on_delete=models.SET_NULL,
                                     related_name="rewrite_evidence")
    fact_number = models.PositiveIntegerField()
    category = models.CharField(max_length=16)
    quote = models.TextField()
    source_kind = models.CharField(max_length=24)
    source_resume_version_id = models.PositiveBigIntegerField()
    source_line = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["proposal", "position"],
                                    name="rewrite_evidence_position"),
            models.UniqueConstraint(fields=["proposal", "fact_version_pk"],
                                    name="rewrite_evidence_fact_version"),
        ]


class RewriteHint(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_hints")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="hints")
    generation = models.ForeignKey(RewriteGeneration, null=True, blank=True,
                                   on_delete=models.SET_NULL,
                                   related_name="hints")
    position = models.PositiveSmallIntegerField()
    message = models.TextField()
    jd_quote = models.TextField(blank=True)
    missing = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "position"],
                                    name="rewrite_hint_position"),
        ]


class RewriteDecision(models.Model):
    class Action(models.TextChoices):
        ACCEPT = "accept", "接受"
        EDIT_ACCEPT = "edit_accept", "编辑后接受"
        REJECT = "reject", "拒绝"
        UNDO_REJECT = "undo_reject", "撤销拒绝"
        UNDO_ACCEPT = "undo_accept", "撤销接受"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_decisions")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="decisions")
    proposal = models.ForeignKey(RewriteProposal, on_delete=models.CASCADE,
                                 related_name="decisions")
    action = models.CharField(max_length=16, choices=Action.choices)
    previous_status = models.CharField(max_length=16)
    new_status = models.CharField(max_length=16)
    edited = models.BooleanField(default=False)
    submitted_text = models.TextField(blank=True)
    effect = models.JSONField(default=dict)
    before_state = models.JSONField(default=dict)
    after_state = models.JSONField(default=dict)
    draft_version_before = models.PositiveIntegerField()
    draft_version_after = models.PositiveIntegerField()
    request_token = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "request_token"],
                condition=~Q(request_token=""),
                name="unique_rewrite_decision_request",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "draft", "created_at"],
                         name="rewrite_decision_draft_idx"),
            models.Index(fields=["user", "proposal", "created_at"],
                         name="rewrite_decision_prop_idx"),
        ]


class RewriteEvent(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_events")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="events")
    proposal = models.ForeignKey(RewriteProposal, null=True, blank=True,
                                 on_delete=models.SET_NULL,
                                 related_name="events")
    kind = models.CharField(max_length=40)
    summary = models.TextField()
    detail = models.JSONField(default=dict)
    request_token = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [
            models.Index(fields=["user", "draft", "created_at"],
                         name="rewrite_event_draft_idx"),
        ]


class RewriteApproval(models.Model):
    class Status(models.TextChoices):
        VALID = "valid", "有效"
        INVALIDATED = "invalidated", "已失效"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="rewrite_approvals")
    draft = models.ForeignKey(RewriteDraft, on_delete=models.CASCADE,
                              related_name="approvals")
    body_version = models.PositiveIntegerField()
    body_hash = models.CharField(max_length=64)
    order_hash = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64)
    jd_version_id = models.PositiveBigIntegerField()
    jd_hash = models.CharField(max_length=64)
    fact_version_ids = models.JSONField(default=list)
    fact_fingerprints = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices,
                              default=Status.VALID)
    # M5 service approvals lack an explicit final review and can never be exported.
    final_hash = models.CharField(max_length=64, blank=True)
    acknowledged_conflicts = models.BooleanField(default=False)
    confirmed_at = models.DateTimeField(default=timezone.now)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    invalidation_reason = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["user", "draft", "status"],
                         name="rewrite_approval_state_idx"),
        ]
