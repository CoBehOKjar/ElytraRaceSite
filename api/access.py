from typing import TYPE_CHECKING

from django.db import transaction
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle

from accounts.models import UserRole
from core.models import ApiKey
from core.services import has_role

if TYPE_CHECKING:
    from rest_framework.views import APIView


def may_change_status(key: ApiKey) -> bool:
    return (
        key.revoked_at is None
        and key.can_change_status
        and key.created_by is not None
        and has_role(key.created_by, UserRole.ADMIN)
    )


class ApiKeyPermission(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        key = request.auth
        if not isinstance(key, ApiKey):
            return False
        if request.method == "POST" and getattr(view, "changes_status", False):
            return may_change_status(key)
        if request.method in SAFE_METHODS:
            return key.can_read
        return (
            request.method == "POST"
            and getattr(view, "accepts_scores", False)
            and key.can_write_scores
        )


class ApiKeyThrottle(SimpleRateThrottle):
    scope = "api_key"

    def get_cache_key(self, request: Request, view: APIView) -> str:
        return self.cache_format % {"scope": self.scope, "ident": request.auth.pk}

    @transaction.atomic
    def allow_request(self, request: Request, view: APIView) -> bool:
        # SQLite IMMEDIATE защищает чтение и обновление общей истории от гонки воркеров.
        return super().allow_request(request, view)
