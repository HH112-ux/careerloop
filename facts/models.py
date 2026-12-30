from django.db import models
from django.db.models import Q

from workspace.models import JobVersion, ResumeVersion


class Category(models.TextChoices):
    EDUCATION = "education", "教育"
    SKILL = "skill", "技能"
    PROJECT = "project", "项目"
    INTERNSHIP = "internship", "实习"
    CONTRIBUTION = "contribution", "个人贡献"
    EXPERIENCE = "experience", "其他经历"


class Fact(models.Model):
    # Ownership follows the immutable source version, never a job.
    source = models.ForeignKey(ResumeVersion, on_delete=models.CASCADE)
    line = models.PositiveIntegerField(null=True)
    origin = models.CharField(max_length=12, choices=[
        ("local", "本地提取"), ("model", "模型分类"), ("manual", "用户补充"), ("split", "用户拆分"),
    ])
    split_from = models.ForeignKey("FactVersion", null=True, on_delete=models.SET_NULL, related_name="+")
    last_used_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "line"], condition=Q(origin__in=["local", "model"]),
                                    name="one_extraction_per_line"),
        ]

    @property
    def quote(self):
        if self.line and not self.source.record.erased:
            return self.source.text.splitlines()[self.line - 1]


class FactVersion(models.Model):
    fact = models.ForeignKey(Fact, related_name="versions", on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    category = models.CharField(max_length=16, choices=Category)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True)
    action = models.CharField(max_length=12, choices=[
        ("create", "初稿"), ("edit", "用户修正"), ("split", "用户拆分"),
        ("confirm", "逐项确认"), ("withdraw", "撤回确认"),
    ])

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["fact", "number"], name="unique_fact_revision"),
            models.CheckConstraint(condition=(Q(action="confirm", confirmed_at__isnull=False)
                                              | (~Q(action="confirm") & Q(confirmed_at__isnull=True))),
                                   name="fact_confirmation_time"),
        ]


class Selection(models.Model):
    version = models.ForeignKey(FactVersion, on_delete=models.CASCADE, related_name="selections")
    jd = models.ForeignKey(JobVersion, on_delete=models.CASCADE)
    resume = models.ForeignKey(ResumeVersion, on_delete=models.CASCADE)
    selected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["version", "jd", "resume"], name="unique_fact_selection"),
        ]


class ParseConsent(models.Model):
    source = models.OneToOneField(ResumeVersion, on_delete=models.CASCADE)
    lines = models.JSONField(default=list)
    scope = models.CharField(max_length=64)
    granted_at = models.DateTimeField(auto_now=True)
