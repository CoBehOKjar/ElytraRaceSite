from django.db import transaction
from django.db.transaction import TransactionManagementError

from accounts.models import User
from core.models import AuditLog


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
