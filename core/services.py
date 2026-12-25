from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.db.transaction import TransactionManagementError

from accounts.models import User, UserRole
from core.models import AuditLog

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
