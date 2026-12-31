import uuid

from django.db import models
from django.utils import timezone


class Reminder(models.Model):
    owner_id = models.PositiveBigIntegerField(db_index=True)
    kind = models.CharField(max_length=12)
    resource_id = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField()
    days = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["owner_id", "kind", "resource_id", "expires_at", "days"],
            name="one_retention_notice",
        )]


class Deletion(models.Model):
    # Deliberately independent of auth and of the restored dataset.
    owner_id = models.PositiveBigIntegerField(db_index=True)
    kind = models.CharField(max_length=12)
    resource_id = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=12)
    deleted_at = models.DateTimeField(default=timezone.now)
    purge_by = models.DateTimeField(db_index=True)
    purged_at = models.DateTimeField(null=True)
    affected = models.JSONField(default=list)
    # Numeric edges severed by SET_NULL, plus snapshot IDs for repaired v1 receipts.
    # NULL denotes a receipt written before transitive split propagation.
    lineage = models.JSONField(null=True)
    pending_files = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["owner_id", "kind", "resource_id"], name="one_retention_deletion",
        )]


class Archive(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.PositiveBigIntegerField(db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    watermark = models.PositiveBigIntegerField(default=0)
    resources = models.JSONField()
