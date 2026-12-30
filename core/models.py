from typing import ClassVar

from django.conf import settings
from django.db import models

from core.time import now_ts


class AuditLog(models.Model):
    """Журнал действий. Записи добавляются вместе с изменением объекта."""

    actor_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    actor_api_key = models.ForeignKey("ApiKey", on_delete=models.SET_NULL, null=True)
    action = models.CharField(max_length=64)
    object_type = models.CharField(max_length=64)
    object_id = models.BigIntegerField(null=True)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    created_at = models.BigIntegerField(default=now_ts, db_index=True)

    class Meta:
        db_table = "audit_log"
        default_permissions = ("view",)
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["object_type", "object_id"], name="audit_object_idx")
        ]

    def __str__(self) -> str:
        return f"{self.action} {self.object_type} #{self.object_id}"


class RulesVersion(models.Model):
    body = models.TextField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        db_table = "rules_version"
        ordering = ("-pk",)

    def __str__(self) -> str:
        return f"rules_version #{self.pk}"


class ApiKey(models.Model):
    name = models.TextField()
    prefix = models.TextField(unique=True)
    key_hash = models.TextField(unique=True)
    can_read = models.BooleanField()
    can_write_scores = models.BooleanField()
    can_change_status = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.BigIntegerField(default=now_ts)
    last_used_at = models.BigIntegerField(null=True)
    revoked_at = models.BigIntegerField(null=True)

    class Meta:
        db_table = "api_key"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(can_read__in=[False, True]), name="api_key_read_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(can_write_scores__in=[False, True]), name="api_key_write_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(can_change_status__in=[False, True]), name="api_key_status_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix})"


class IdempotencyKey(models.Model):
    api_key = models.ForeignKey(ApiKey, on_delete=models.CASCADE)
    key = models.TextField()
    request_hash = models.TextField()
    response_status = models.IntegerField()
    response_body = models.TextField()
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        db_table = "idempotency_key"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["api_key", "key"], name="idempotency_per_api_key")
        ]

    def __str__(self) -> str:
        return f"idempotency_key #{self.pk}"
