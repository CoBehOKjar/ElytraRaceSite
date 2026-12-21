from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from accounts.mojang import Profile
from accounts.services import verify_minecraft
from core.time import now_ts
from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db

CALLBACK = "/profile/minecraft/microsoft/callback/"


@pytest.fixture
def player(client: Client, settings) -> User:
    settings.MICROSOFT_CLIENT_ID = "test-client"
    settings.MICROSOFT_CLIENT_SECRET = "test-secret"
    user = make_user()
    client.force_login(user)
    return user


def start(client: Client) -> str:
    response = client.post(reverse("verify_minecraft"))
    assert response.status_code == 302
    parts = urlsplit(response.url)
    assert parts.netloc == "login.microsoftonline.com"
    query = parse_qs(parts.query)
    assert query["redirect_uri"] == ["http://testserver" + CALLBACK]
    assert query["code_challenge_method"] == ["S256"]
    return query["state"][0]


def mock_profile(monkeypatch: pytest.MonkeyPatch, uuid: str, nickname: str) -> None:
    replies = iter(
        [
            {"access_token": "private-ms"},
            {"Token": "private-xbox"},
            {"Token": "private-xsts", "DisplayClaims": {"xui": [{"uhs": "42"}]}},
            {"access_token": "private-minecraft"},
            {"id": uuid, "name": nickname},
        ]
    )

    def send(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, json=next(replies))

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(send), **kwargs)
    )


def test_verification_flow(client: Client, player: User, monkeypatch: pytest.MonkeyPatch) -> None:
    account = make_account(user=player, nickname="Original")
    url = reverse("verify_minecraft")
    assert url in client.get(reverse("profile")).content.decode()
    page = client.get(url)
    assert "Original" in page.content.decode() and "Войти через Microsoft" in page.content.decode()
    assert "Мы сравним UUID профилей и сохраним факт владения</p>" in page.content.decode()
    assert f'class="mc-back" href="{reverse("profile")}"' in page.content.decode()
    assert "minecraft_verification" not in client.session
    state = start(client)
    mock_profile(monkeypatch, account.uuid, "Renamed")
    before = now_ts()
    response = client.get(CALLBACK, {"code": "private-code", "state": state})
    assert response.url == reverse("profile")
    assert "no-store" in response["Cache-Control"]
    assert response["Referrer-Policy"] == "no-referrer"
    account.refresh_from_db()
    assert account.verified and before <= account.verified_at <= now_ts()
    assert account.nickname == "Original"
    assert "minecraft_verification" not in client.session
    html = client.get(response.url).content.decode()
    assert "Владение Minecraft-аккаунтом подтверждено." in html
    assert url not in html and "private-" not in html + str(dict(client.session))
    assert client.get(CALLBACK, {"code": "private-code", "state": state}).url == url


def test_wrong_uuid_never_verifies_either_account(
    client: Client, player: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = make_account(user=player)
    other = make_account(user=make_user())
    state = start(client)
    mock_profile(monkeypatch, other.uuid, account.nickname)
    response = client.get(CALLBACK, {"code": "abc", "state": state}, follow=True)
    assert "Войдите с другим аккаунтом Microsoft" in response.content.decode()
    assert not MinecraftAccount.objects.filter(verified=True).exists()
    assert not MinecraftAccount.objects.filter(verified_at__isnull=False).exists()


def test_link_changed_during_sign_in(
    client: Client, player: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = make_account(user=player)
    state = start(client)
    MinecraftAccount.objects.filter(pk=old.pk).update(user=None)
    make_account(user=player)
    mock_profile(monkeypatch, old.uuid, old.nickname)
    client.get(CALLBACK, {"code": "abc", "state": state})
    assert not MinecraftAccount.objects.filter(verified=True).exists()


def test_verification_requires_unverified_link(client: Client, player: User) -> None:
    url = reverse("verify_minecraft")
    assert client.post(url).url == reverse("profile")
    account = make_account(user=player, verified=True, verified_at=123)
    assert client.get(url).url == reverse("profile")
    assert client.post(url).url == reverse("profile")
    assert "minecraft_verification" not in client.session
    verify_minecraft(player, Profile(account.uuid, account.nickname))
    account.refresh_from_db()
    assert account.verified_at == 123


def test_guest_and_csrf_protection(player: User) -> None:
    client = Client(enforce_csrf_checks=True)
    url = reverse("verify_minecraft")
    assert client.get(url).status_code == 302
    guest = client.get(CALLBACK, {"code": "private-code", "state": "private-state"})
    assert guest.url == reverse("account_login")
    user = player
    make_account(user=user)
    client.force_login(user)
    client.get(url)
    assert client.post(url).status_code == 403
    assert (
        client.post(url, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}).status_code
        == 302
    )
    assert "minecraft_verification" in client.session


def test_cancel_invalid_state_and_missing_configuration(
    client: Client, player: User, settings
) -> None:
    account = make_account(user=player)
    state = start(client)
    response = client.get(CALLBACK, {"code": "abc", "state": "wrong"}, follow=True)
    assert "Начните подтверждение" in response.content.decode()
    cancelled = client.get(
        CALLBACK,
        {"state": state, "error": "access_denied", "error_description": "private-error"},
        follow=True,
    )
    assert "Вход через Microsoft отменён" in cancelled.content.decode()
    assert "private-error" not in cancelled.content.decode()
    assert "minecraft_verification" not in client.session
    settings.MICROSOFT_CLIENT_SECRET = None
    response = client.post(reverse("verify_minecraft"), follow=True)
    assert "Вход через Microsoft ещё не настроен" in response.content.decode()
    account.refresh_from_db()
    assert not account.verified and account.verified_at is None
