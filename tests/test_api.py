from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from accounts.models import User
from core.models import ApiKey
from core.services import create_api_key, revoke_api_key
from tests.factories import make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor() -> User:
    call_command("createcachetable", verbosity=0)
    return make_user(role="admin")


def issue(actor: User, *, read: bool = True, write: bool = False) -> tuple[ApiKey, str]:
    return create_api_key(actor=actor, name="Bot", can_read=read, can_write_scores=write)


class ScoreProbe(APIView):
    accepts_scores = True

    def post(self, request: Request) -> Response:
        assert request.user.is_anonymous
        return Response({"key_id": request.auth.pk})


def test_api_requires_key_even_with_admin_session(client: Client, actor: User) -> None:
    key, secret = issue(actor)
    client.force_login(actor)
    url = reverse("api:version")
    assert url == "/api/v1"
    for header in ("", "Bearer", f"Basic {secret}", f"Bearer {secret} extra", "Bearer invalid"):
        response = client.get(url, HTTP_AUTHORIZATION=header)
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == "Bearer"
        assert response.json()["detail"]
        assert secret not in response.text
    assert client.get(url, {"key": secret}).status_code == 401
    key.refresh_from_db()
    assert key.last_used_at is None
    response = client.get(url, HTTP_AUTHORIZATION=f"bearer {secret}")
    assert response.status_code == 200
    assert response.json() == {"version": "v1"}
    key.refresh_from_db()
    assert key.last_used_at is not None
    revoke_api_key(actor=actor, key_id=key.pk)
    assert client.get(url, HTTP_AUTHORIZATION=f"Bearer {secret}").status_code == 401


@pytest.mark.parametrize(("read", "write"), [(True, False), (False, True), (True, True)])
def test_permissions_are_independent(actor: User, read: bool, write: bool) -> None:
    key, secret = issue(actor, read=read, write=write)
    client = Client(HTTP_AUTHORIZATION=f"Bearer {secret}")
    for method in (client.get, client.head, client.options):
        assert method("/api/v1").status_code == (200 if read else 403)
    assert client.post("/api/v1").status_code == 403
    request = APIRequestFactory().post("/", HTTP_AUTHORIZATION=f"Bearer {secret}")
    response = ScoreProbe.as_view()(request)
    assert response.status_code == (200 if write else 403)
    if write:
        assert response.data == {"key_id": key.pk}


def test_limit_is_shared_between_views_clients_and_methods_per_key(actor: User) -> None:
    _, secret = issue(actor, write=True)
    _, other = issue(actor)
    headers = {"HTTP_AUTHORIZATION": f"Bearer {secret}"}
    client = Client(**headers)
    with patch("api.access.ApiKeyThrottle.timer", return_value=1000) as timer:
        for _ in range(59):
            assert client.get("/api/v1").status_code == 200
        assert ScoreProbe.as_view()(APIRequestFactory().post("/", **headers)).status_code == 200
        response = Client(REMOTE_ADDR="192.0.2.1").get("/api/v1", **headers)
        assert response.status_code == 429
        assert response["Retry-After"] == "60"
        assert secret not in response.text
        assert Client().get("/api/v1", HTTP_AUTHORIZATION=f"Bearer {other}").status_code == 200
        timer.return_value = 1059
        assert client.get("/api/v1")["Retry-After"] == "1"
        timer.return_value = 1060
        assert client.get("/api/v1").status_code == 200
