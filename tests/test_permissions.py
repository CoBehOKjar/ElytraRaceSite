import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest, HttpResponse
from django.test import Client
from django.urls import include, path, reverse

from accounts.models import User, UserRole
from core.decorators import role_required
from core.services import has_role
from tests.factories import make_user

pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]


def protected(request: HttpRequest, item_id: int) -> HttpResponse:
    return HttpResponse(str(item_id))


urlpatterns = [
    path("", include("config.urls")),
    *[
        path(f"protected/{role}/<int:item_id>/", role_required(role)(protected))
        for role in UserRole
    ],
]


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("player", {"player"}),
        ("helper", {"player", "helper"}),
        ("organizer", {"player", "helper", "organizer"}),
        ("admin", {"player", "helper", "organizer", "admin"}),
    ],
)
@pytest.mark.parametrize("minimum", UserRole)
def test_role_access(client: Client, role: str, allowed: set[str], minimum: UserRole) -> None:
    user = make_user(role=role)
    client.force_login(user)
    url = f"/protected/{minimum}/42/"
    expected = 200 if minimum in allowed else 403
    assert client.get(url).status_code == expected
    assert client.post(url, headers={"HX-Request": "true"}).status_code == expected


@pytest.mark.parametrize("minimum", UserRole)
def test_guest_must_sign_in(client: Client, minimum: UserRole) -> None:
    assert not has_role(AnonymousUser(), minimum)
    url = f"/protected/{minimum}/42/"
    response = client.post(url)
    assert response.status_code == 302
    assert response.url == f"{reverse('account_login')}?next={url}"


def test_role_change_applies_on_next_request(client: Client) -> None:
    user = make_user(role=UserRole.ADMIN)
    client.force_login(user)
    url = "/protected/organizer/42/"
    assert client.get(url).content == b"42"
    user.role = UserRole.HELPER
    user.save(update_fields=["role"])
    assert client.post(url).status_code == 403


def test_inactive_or_unknown_role_denied() -> None:
    user = User(role=UserRole.ADMIN)
    user.is_active = False
    assert not has_role(user, UserRole.PLAYER)
    assert not has_role(User(role="unknown"), UserRole.PLAYER)
