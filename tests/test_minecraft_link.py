from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from accounts.mojang import LookupFailure, Profile
from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db

FOUND = Profile("a" * 32, "SkyPilot")


@pytest.fixture
def player(client: Client) -> User:
    user = make_user()
    client.force_login(user)
    return user


@pytest.fixture(autouse=True)
def lookup() -> Iterator[Mock]:
    with patch("accounts.mojang.by_nickname", return_value=FOUND) as mock:
        yield mock


def search(client: Client) -> str:
    response = client.post(reverse("search_minecraft"), {"nickname": "skypilot"})
    html = response.content.decode()
    assert response.status_code == 200
    assert "SkyPilot" in html and "Привязать" in html
    assert FOUND.uuid not in html
    return response.context["token"]


def test_link_only_after_confirmation(client: Client, player: User, lookup: Mock) -> None:
    assert "Найти аккаунт" in client.get(reverse("profile")).content.decode()
    token = search(client)
    assert not MinecraftAccount.objects.exists()
    response = client.post(
        reverse("link_minecraft"),
        {"token": token, "uuid": "b" * 32, "verified": "1", "nickname": "Fake"},
        follow=True,
    )
    account = MinecraftAccount.objects.get()
    assert account.user == player
    assert account.uuid == FOUND.uuid and account.nickname == FOUND.nickname
    assert account.nickname_synced_at and not account.verified and account.verified_at is None
    assert response.redirect_chain == [(reverse("profile"), 302)]
    html = response.content.decode()
    assert "Аккаунт Minecraft привязан." in html and "SkyPilot" in html
    assert "Найти аккаунт" not in html
    lookup.assert_called_once_with("skypilot")
    repeated = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "Повторите поиск" in repeated.content.decode()
    assert MinecraftAccount.objects.count() == 1


def test_existing_unowned_account_is_reused(client: Client, player: User) -> None:
    account = make_account(uuid=FOUND.uuid, nickname="OldName")
    client.post(reverse("link_minecraft"), {"token": search(client)})
    account.refresh_from_db()
    assert account.user == player and account.nickname == FOUND.nickname
    assert MinecraftAccount.objects.count() == 1


@pytest.mark.parametrize("verified", [True, False])
def test_occupied_account(client: Client, player: User, verified: bool) -> None:
    owner = make_user(display_name="PrivateName")
    make_account(user=owner, uuid=FOUND.uuid, verified=verified)
    response = client.post(reverse("search_minecraft"), {"nickname": "SkyPilot"})
    html = response.content.decode()
    assert "уже привязан к другому игроку" in html
    assert "PrivateName" not in html and FOUND.uuid not in html
    if verified:
        assert "подтверждён через Microsoft" in html and 'name="token"' not in html
    else:
        assert "Войти через Microsoft" in html and reverse("verify_minecraft") in html
        client.post(reverse("link_minecraft"), {"token": response.context["token"]})
    assert MinecraftAccount.objects.get().user == owner


def test_owner_changed_between_search_and_confirmation(client: Client, player: User) -> None:
    token = search(client)
    owner = make_user()
    make_account(uuid=FOUND.uuid, user=owner)
    response = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "уже привязан к другому игроку" in response.content.decode()
    assert MinecraftAccount.objects.get().user == owner


def test_cannot_replace_account_from_another_tab(client: Client, player: User) -> None:
    token = search(client)
    existing = make_account(user=player)
    response = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "У вас уже есть" in response.content.decode()
    assert MinecraftAccount.objects.get() == existing


def test_confirmation_is_bound_to_player(client: Client, player: User) -> None:
    token = search(client)
    client.force_login(make_user())
    response = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "Повторите поиск" in response.content.decode()
    assert not MinecraftAccount.objects.exists()


@pytest.mark.parametrize("url", ["search_minecraft", "link_minecraft"])
def test_login_post_and_csrf_required(url: str) -> None:
    client = Client(enforce_csrf_checks=True)
    assert client.get(reverse(url)).status_code == 302
    client.force_login(make_user())
    assert client.get(reverse(url)).status_code == 405
    assert client.post(reverse(url)).status_code == 403


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (LookupFailure.INVALID, "Допустимы латинские буквы"),
        (LookupFailure.NOT_FOUND, "не найден"),
        (LookupFailure.UNAVAILABLE, "временно недоступен"),
    ],
)
def test_search_error(
    client: Client, player: User, lookup: Mock, error: LookupFailure, hint: str
) -> None:
    lookup.return_value = error
    html = client.post(reverse("search_minecraft"), {"nickname": "<img>"}).content.decode()
    assert hint in html and "&lt;img&gt;" in html
    assert 'name="token"' not in html
    assert not MinecraftAccount.objects.exists()


def test_search_rate_limit(client: Client, player: User, lookup: Mock) -> None:
    url = reverse("search_minecraft")
    data = {"nickname": "SkyPilot"}
    with patch("accounts.services.now_ts", return_value=1000) as clock:
        for i in range(10):
            clock.return_value = 1000 + i
            assert client.post(url, data).status_code == 200
        clock.return_value = 1059
        response = client.post(url, data)
        assert response.status_code == 429
        assert "через минуту" in response.content.decode()
        assert lookup.call_count == 10
        clock.return_value = 1060
        assert client.post(url, data).status_code == 200
        assert client.post(url, data).status_code == 429
        client.force_login(make_user())
        assert client.post(url, data).status_code == 200


def test_expired_confirmation_requires_new_search(client: Client, player: User) -> None:
    token = search(client)
    later = datetime.now(UTC) + timedelta(seconds=301)
    with patch("django.core.cache.backends.db.tz_now", return_value=later):
        response = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "Повторите поиск" in response.content.decode()
    assert not MinecraftAccount.objects.exists()
