from typing import TYPE_CHECKING

from django.db import transaction
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle

from core.models import ApiKey

if TYPE_CHECKING:
    from rest_framework.views import APIView


class ApiKeyPermission(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        key = request.auth
        if not isinstance(key, ApiKey):
            return False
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
