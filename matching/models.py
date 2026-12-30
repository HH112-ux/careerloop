from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from facts.models import Category, Fact, FactVersion
from workspace.models import JobVersion, ResumeVersion


class MatchConsent(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="match_consents")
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
                fields=["user", "job_id", "jd_version_id", "resume_version_id",
                        "selection_hash", "scope"],
                name="unique_match_consent",
            ),
        ]
        indexes = [models.Index(fields=["user", "revoked_at"], name="match_consent_user_idx")]


class MatchRun(models.Model):
    class Status(models.TextChoices):
        PROCESSING = "processing", "处理中"
        SUCCEEDED = "succeeded", "成功"
        FAILED = "failed", "失败"
        INVALID = "invalid", "已失效"
        EXPIRED = "expired", "已过期"
        NEEDS_RERUN = "needs_rerun", "需重跑"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="match_runs")
    job_id = models.PositiveBigIntegerField()
    jd_version_id = models.PositiveBigIntegerField()
    resume_version_id = models.PositiveBigIntegerField()
    fact_version_ids = models.JSONField(default=list)
    selection_hash = models.CharField(max_length=64)
    job_version = models.ForeignKey(JobVersion, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="match_runs")
    resume_revision = models.ForeignKey(ResumeVersion, null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="match_runs")
    consent = models.ForeignKey(MatchConsent, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="runs")
    consent_scope = models.CharField(max_length=64)
    recipient = models.CharField(max_length=700)
    provider = models.CharField(max_length=40, default="openai-compatible")
    prompt_version = models.CharField(max_length=24, default="match-v1")
    status = models.CharField(max_length=20, choices=Status.choices,
                              default=Status.PROCESSING)
    error_code = models.CharField(max_length=48, blank=True)
    error_message = models.CharField(max_length=240, blank=True)
    risks = models.JSONField(default=list)
    next_steps = models.JSONField(default=list)
    request_token = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "request_token"],
                condition=~Q(request_token=""),
                name="unique_match_request",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "created_at"], name="match_run_user_idx"),
            models.Index(
                fields=["user", "job_id", "jd_version_id", "resume_version_id"],
                name="match_run_binding_idx",
            ),
        ]


class MatchItem(models.Model):
    KIND_HARD = "hard"
    KIND_BONUS = "bonus"
    KIND_INFERRED = "inferred"
    KIND_CHOICES = [
        (KIND_HARD, "明确要求／硬条件"),
        (KIND_BONUS, "加分项"),
        (KIND_INFERRED, "系统推断"),
    ]

    CONCLUSION_EVIDENCED = "evidenced"
    CONCLUSION_EXPERIENCE = "experience_not_expressed"
    CONCLUSION_GAP = "gap"
    CONCLUSION_INSUFFICIENT = "insufficient"
    CONCLUSION_CONFLICT = "conflict_review"
    CONCLUSION_CHOICES = [
        (CONCLUSION_EVIDENCED, "已体现"),
        (CONCLUSION_EXPERIENCE, "有经历但没写清"),
        (CONCLUSION_GAP, "明确缺口"),
        (CONCLUSION_INSUFFICIENT, "信息不足"),
        (CONCLUSION_CONFLICT, "材料矛盾，待核对"),
    ]

    run = models.ForeignKey(MatchRun, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveSmallIntegerField()
    model_kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    requirement = models.TextField()
    jd_quote = models.TextField()
    conclusion = models.CharField(max_length=32, choices=CONCLUSION_CHOICES)
    reason = models.TextField()
    corrected_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["run", "position"], name="match_item_position"),
        ]


class MatchEvidence(models.Model):
    RELATION_SUPPORTS = "supports"
    RELATION_CONTRADICTS = "contradicts"
    RELATION_CONFLICTS = "conflicts"
    RELATION_CHOICES = [
        (RELATION_SUPPORTS, "支持"),
        (RELATION_CONTRADICTS, "直接不符"),
        (RELATION_CONFLICTS, "存在矛盾"),
    ]

    item = models.ForeignKey(MatchItem, on_delete=models.CASCADE, related_name="evidence")
    position = models.PositiveSmallIntegerField()
    fact_version_pk = models.PositiveBigIntegerField()
    fact_version = models.ForeignKey(FactVersion, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="match_evidence")
    relation = models.CharField(max_length=16, choices=RELATION_CHOICES)
    resume_quote = models.TextField(blank=True)
    explanation = models.TextField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["item", "position"], name="match_evidence_position"),
        ]


class FollowUpQuestion(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "待回答"
        SKIPPED = "skipped", "已跳过"
        ANSWERED = "answered", "已回答"

    run = models.ForeignKey(MatchRun, on_delete=models.CASCADE, related_name="questions")
    item = models.ForeignKey(MatchItem, on_delete=models.CASCADE, related_name="questions")
    position = models.PositiveSmallIntegerField()
    question = models.TextField()
    why = models.TextField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["run", "position"], name="match_question_position"),
        ]


class FollowUpAnswer(models.Model):
    question = models.OneToOneField(FollowUpQuestion, on_delete=models.CASCADE,
                                    related_name="answer")
    answer = models.TextField()
    fact = models.ForeignKey(Fact, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="followup_answers")
    fact_pk = models.PositiveBigIntegerField()
    fact_version = models.ForeignKey(FactVersion, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="followup_answers")
    draft_version_pk = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def category_choices(self):
        return Category.choices
