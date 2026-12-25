from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.db.models import Q, QuerySet
from django.db.transaction import TransactionManagementError

from accounts.models import User, UserRole
from core.models import AuditLog
from core.time import valid_timezone

_ROLE_LEVEL = {
    UserRole.PLAYER: 0,
    UserRole.HELPER: 1,
    UserRole.ORGANIZER: 2,
    UserRole.ADMIN: 3,
}


def has_role(user: User | AnonymousUser, minimum: UserRole) -> bool:
    """Роль даёт доступ к действиям своего уровня и всех уровней ниже."""
    return (
        user.is_authenticated
        and user.is_active
        and minimum in _ROLE_LEVEL
        and _ROLE_LEVEL.get(user.role, -1) >= _ROLE_LEVEL[minimum]
    )


def record_audit(
    *,
    actor_user: User,
    action: str,
    object_type: str,
    object_id: int | None,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
) -> AuditLog:
    """Вызывать внутри того же блока atomic, в котором изменяется объект."""
    if not transaction.get_connection().in_atomic_block:
        raise TransactionManagementError("record_audit requires transaction.atomic()")

    return AuditLog.objects.create(
        actor_user=actor_user,
        action=action,
        object_type=object_type,
        object_id=object_id,
        before=before,
        after=after,
    )


def staff_audit_entries() -> QuerySet[AuditLog]:
    """Роль автора могла измениться. Личные действия не относятся к модерации."""
    return AuditLog.objects.filter(
        Q(object_type__in=("season", "race"))
        | Q(object_type="user", action="role_change")
        | Q(action__in=("ban", "unban", "kick", "move", "score_change"))
        | Q(object_type__in=("ban", "score_entry"))
    )


def filter_audit(
    entries: QuerySet[AuditLog],
    *,
    zone: str | None,
    action: str,
    actor: str,
    object_type: str,
    object_id: int | None,
    start: date | None,
    end: date | None,
) -> QuerySet[AuditLog]:
    if action:
        entries = entries.filter(action=action)
    if actor:
        entries = entries.filter(actor_user_id=None if actor == "unknown" else int(actor))
    if object_type:
        entries = entries.filter(object_type=object_type)
    if object_id is not None:
        entries = entries.filter(object_id=object_id)

    tz = ZoneInfo(zone if zone and valid_timezone(zone) else "Europe/Moscow")
    if start:
        entries = entries.filter(created_at__gte=datetime.combine(start, time.min, tz).timestamp())
    if end and end < date.max:
        tomorrow = end + timedelta(days=1)
        entries = entries.filter(
            created_at__lt=datetime.combine(tomorrow, time.min, tz).timestamp()
        )
    return entries.select_related("actor_user").order_by("-created_at", "-pk")
