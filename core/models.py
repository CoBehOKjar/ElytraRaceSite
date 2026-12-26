from typing import ClassVar

from django.conf import settings
from django.db import models

from core.time import now_ts


class AuditLog(models.Model):
    """Журнал действий. Записи добавляются вместе с изменением объекта."""

    actor_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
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
