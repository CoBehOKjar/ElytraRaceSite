from collections.abc import Callable

from django.contrib.auth.decorators import user_passes_test
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied

from accounts.models import User, UserRole
from core.services import has_role


def role_required(minimum: UserRole) -> Callable:
    """Гостя направляем на вход, вошедшему без нужной роли возвращаем 403."""

    def check(user: User | AnonymousUser) -> bool:
        if not user.is_authenticated:
            return False
        if not has_role(user, minimum):
            raise PermissionDenied
        return True

    return user_passes_test(check)
