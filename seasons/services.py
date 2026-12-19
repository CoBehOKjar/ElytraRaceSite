"""Изменения сезонов и гонок из временной админки."""

from django.db import transaction

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Race, Season


@transaction.atomic
def save_with_audit(obj: Season | Race, actor: User) -> None:
    model = type(obj)
    before = model.objects.values().get(pk=obj.pk) if obj.pk is not None else None
    status_changed = before is not None and before["status"] != obj.status
    if isinstance(obj, Race) and (before is None or status_changed):
        obj.finished_at = now_ts() if obj.status == Race.Status.FINISHED else None

    obj.save()
    after = model.objects.values().get(pk=obj.pk)
    if before == after:
        return
    action = "create" if before is None else "settings_change"
    AuditLog.objects.create(
        actor_user=actor,
        action="status_change" if status_changed else action,
        object_type=obj._meta.model_name,
        object_id=obj.pk,
        before=before,
        after=after,
    )
