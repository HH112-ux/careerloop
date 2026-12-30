from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils import timezone


def private_storage():
    return FileSystemStorage(location=settings.PRIVATE_DIR / "originals")


def pdf_name(instance, filename):
    return f"{uuid4().hex}.pdf"


class ModelConfig(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    base_url = models.URLField("接口地址", max_length=500)
    model = models.CharField("模型名称", max_length=160)
    encrypted_key = models.TextField(blank=True)
    intent_scope = models.CharField(max_length=64, blank=True)
    consent_revision = models.PositiveIntegerField(default=0)
    enabled = models.BooleanField("启用模型", default=True)


class OwnedRecord(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["-updated_at", "-pk"]


class Resume(OwnedRecord):
    last_used_at = models.DateTimeField(default=timezone.now, db_index=True)
    # An empty provenance stub can outlive the document for independent facts.
    erased = models.BooleanField(default=False)
    title = models.CharField(max_length=180)
    original = models.FileField(storage=private_storage, upload_to=pdf_name, blank=True)


class Job(OwnedRecord):
    # Empty source identifies M1 user-provided records.
    source = models.CharField(max_length=40, blank=True)
    external_id = models.CharField(max_length=120, blank=True)
    verified_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField(null=True)

    class Meta(OwnedRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["user", "source", "external_id"],
                                    condition=~models.Q(source=""), name="owned_source_job")
        ]


class Revision(models.Model):
    number = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    text = models.TextField()

    class Meta:
        abstract = True
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["record", "number"], name="%(class)s_number")
        ]


class ResumeVersion(Revision):
    record = models.ForeignKey(Resume, related_name="versions", on_delete=models.CASCADE)


class JobVersion(Revision):
    record = models.ForeignKey(Job, related_name="versions", on_delete=models.CASCADE)
    title = models.CharField(max_length=160)
    company = models.CharField(max_length=160)
    link = models.URLField(max_length=1000, blank=True)
    metadata = models.JSONField(default=dict)


class SearchIntent(OwnedRecord):
    description = models.TextField()
    conditions = models.JSONField()
    confirmed_at = models.DateTimeField(auto_now_add=True)
    selected = models.ForeignKey(JobVersion, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-pk"]


class SourceRun(models.Model):
    intent = models.ForeignKey(SearchIntent, related_name="runs", on_delete=models.CASCADE)
    source = models.CharField(max_length=40)
    state = models.CharField(max_length=24, default="等待刷新")
    started = models.DateTimeField(null=True)
    succeeded = models.DateTimeField(null=True)
    due = models.DateTimeField(null=True)
    batches = models.PositiveIntegerField(default=0)
    progress = models.JSONField(default=dict)
    matches = models.ManyToManyField(Job)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["intent", "source"], name="intent_source")
        ]


class SourceGate(models.Model):
    """Shared throttle and access suspension across accounts."""
    source = models.CharField(max_length=40, unique=True)
    available = models.DateTimeField(null=True)
    paused = models.BooleanField(default=False)
    failures = models.PositiveIntegerField(default=0)
