from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models


def private_storage():
    return FileSystemStorage(location=settings.PRIVATE_DIR / "originals")


def pdf_name(instance, filename):
    return f"{uuid4().hex}.pdf"


class ModelConfig(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    base_url = models.URLField("接口地址", max_length=500)
    model = models.CharField("模型名称", max_length=160)
    encrypted_key = models.TextField(blank=True)
    enabled = models.BooleanField("启用模型", default=True)


class OwnedRecord(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["-updated_at", "-pk"]


class Resume(OwnedRecord):
    title = models.CharField(max_length=180)
    original = models.FileField(storage=private_storage, upload_to=pdf_name, blank=True)


class Job(OwnedRecord):
    pass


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
