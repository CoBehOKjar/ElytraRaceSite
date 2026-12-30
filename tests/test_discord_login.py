"""Вход через Discord (задача 1.5). Запросы к Discord подменяются, остальной путь настоящий."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from allauth.socialaccount.models import SocialAccount, SocialToken
from allauth.socialaccount.providers.discord.views import DiscordOAuth2Adapter
from allauth.socialaccount.providers.oauth2.client import OAuth2Client
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import User
from accounts.services import discord_avatar_url, discord_display_name

pytestmark = pytest.mark.django_db

LOGIN_URL = "/accounts/discord/login/"
CALLBACK_URL = "/accounts/discord/login/callback/"


def discord_profile(**overrides: Any) -> dict[str, Any]:
    profile = {
        "id": "80351110224678912",
        "username": "nelly",
        "global_name": "Nelly",
        "avatar": "8342729096ea3675442027381ff50dfe",
        "discriminator": "0",
    }
    return profile | overrides


@pytest.fixture
def fake_discord() -> Iterator[dict[str, Any]]:
    """Подменяет обмен кода на токен и запрос /users/@me. Профиль меняется через словарь."""
    state: dict[str, Any] = {"profile": discord_profile()}

    def complete_login(
        self: DiscordOAuth2Adapter, request: Any, app: Any, token: Any, **kwargs: Any
    ) -> Any:
        return self.get_provider().sociallogin_from_response(request, state["profile"])

    token = {"access_token": "discord-access-token", "token_type": "Bearer", "expires_in": 600}
    with (
        patch.object(OAuth2Client, "get_access_token", return_value=token),
        patch.object(DiscordOAuth2Adapter, "complete_login", complete_login),
    ):
        yield state


def login_via_discord(client: Client, channel: str | None = None) -> Any:
    start = client.post(LOGIN_URL, {"notify_channel": channel} if channel else {})
    assert start.status_code == 302
    authorize = urlparse(start["Location"])
    assert authorize.netloc == "discord.com"
    query = parse_qs(authorize.query)
    assert query["scope"] == ["identify"]
    assert query["client_id"] == ["test-client-id"]
    return client.get(CALLBACK_URL, {"code": "auth-code", "state": query["state"][0]})


def test_new_player_is_created_with_name_and_avatar(client: Client, fake_discord: dict) -> None:
    response = login_via_discord(client)

    assert response.status_code == 302
    assert response["Location"] == reverse("home")
    user = User.objects.get()
    assert user.display_name == "Nelly"
    assert user.avatar_url == (
        "https://cdn.discordapp.com/avatars/80351110224678912/"
        "8342729096ea3675442027381ff50dfe.png?size=128"
    )
    assert user.role == User.Role.PLAYER
    assert not user.has_usable_password()
    assert SocialAccount.objects.get(user=user, provider="discord").uid == "80351110224678912"
    assert client.session["_auth_user_id"] == str(user.pk)


def test_discord_tokens_are_not_stored(client: Client, fake_discord: dict) -> None:
    login_via_discord(client)
    assert not SocialToken.objects.exists()


def test_repeat_login_uses_same_user_and_refreshes_profile(
    client: Client, fake_discord: dict
) -> None:
    login_via_discord(client)
    first = User.objects.get()
    client.post(reverse("account_logout"))

    fake_discord["profile"] = discord_profile(global_name="Nelly Racer", avatar=None)
    login_via_discord(client)

    assert User.objects.count() == 1
    user = User.objects.get()
    assert user.pk == first.pk
    assert user.created_at == first.created_at
    assert user.display_name == "Nelly Racer"
    assert user.avatar_url.startswith("https://cdn.discordapp.com/embed/avatars/")
    assert client.session["_auth_user_id"] == str(user.pk)


def test_different_discord_users_with_same_username(client: Client, fake_discord: dict) -> None:
    login_via_discord(client)
    client.post(reverse("account_logout"))
    fake_discord["profile"] = discord_profile(id="90351110224678913", global_name=None)
    login_via_discord(client)

    assert User.objects.count() == 2
    assert len(set(User.objects.values_list("username", flat=True))) == 2
    assert User.objects.get(socialaccount__uid="90351110224678913").display_name == "nelly"


def test_login_starts_only_by_post(client: Client) -> None:
    """GET на адрес входа не уводит на Discord сразу, а показывает страницу подтверждения."""
    response = client.get(LOGIN_URL)
    assert response.status_code == 200
    assert 'class="site-header"' in response.content.decode()


def test_login_page_offers_discord(client: Client) -> None:
    html = client.get(reverse("account_login")).content.decode()
    assert f'action="{LOGIN_URL}?process=login"' in html
    assert "Войти через Discord" in html


@override_settings(SOCIALACCOUNT_PROVIDERS={"discord": {"APPS": []}})
def test_login_page_without_discord_config(client: Client) -> None:
    html = client.get(reverse("account_login")).content.decode()
    assert "Вход через Discord ещё не настроен." in html


def test_password_login_is_disabled(client: Client) -> None:
    user = User.objects.create_user("admin", password="secret-password-123")
    client.post(reverse("account_login"), {"login": "admin", "password": "secret-password-123"})
    assert "_auth_user_id" not in client.session
    assert user.has_usable_password()


def test_local_signup_is_closed(client: Client) -> None:
    response = client.post("/accounts/signup/", {"username": "intruder"})
    assert not User.objects.filter(username="intruder").exists()
    assert response.status_code in {200, 302, 404}


def test_header_shows_sign_in_and_sign_out(client: Client, fake_discord: dict) -> None:
    html = client.get(reverse("home")).content.decode()
    assert "Войти" in html and "Выйти" not in html

    login_via_discord(client)
    html = client.get(reverse("home")).content.decode()
    assert "Nelly" in html and "Выйти" in html

    client.post(reverse("account_logout"))
    assert "_auth_user_id" not in client.session


# --- сервис профиля Discord ---


def test_default_avatar_for_new_username_system() -> None:
    url = discord_avatar_url({"id": "80351110224678912", "avatar": None, "discriminator": "0"})
    assert url == f"https://cdn.discordapp.com/embed/avatars/{(80351110224678912 >> 22) % 6}.png"


def test_default_avatar_for_legacy_discriminator() -> None:
    url = discord_avatar_url({"id": "1", "avatar": None, "discriminator": "1337"})
    assert url == "https://cdn.discordapp.com/embed/avatars/2.png"


def test_display_name_falls_back_to_username() -> None:
    assert discord_display_name({"username": "nelly", "global_name": None}) == "nelly"
    assert discord_display_name({"username": "nelly", "global_name": "Nelly"}) == "Nelly"


@pytest.mark.parametrize("choice", ["dm", "site", "channel", None])
def test_signup_ignores_notification_choice(
    client: Client, fake_discord: dict, choice: str | None
) -> None:
    login_via_discord(client, choice)
    assert User.objects.get().notify_channel == User.NotifyChannel.SITE


def test_login_csrf_and_saved_notification_channel(fake_discord: dict) -> None:
    client = Client(enforce_csrf_checks=True)
    client.get(reverse("account_login"))
    assert client.post(LOGIN_URL).status_code == 403
    token = client.cookies["csrftoken"].value
    client.defaults["HTTP_X_CSRFTOKEN"] = token
    login_via_discord(client)
    user = User.objects.get()
    assert client.session["_auth_user_id"] == str(user.pk)
    url = reverse("save_notify_channel")
    assert client.post(url, {"notify_channel": "dm"}).status_code == 403
    client.defaults["HTTP_X_CSRFTOKEN"] = client.cookies["csrftoken"].value
    assert client.post(url, {"notify_channel": "dm"}).status_code == 302
    assert client.post(reverse("account_logout")).status_code == 302
    assert "_auth_user_id" not in client.session
    client.get(reverse("account_login"))
    client.defaults["HTTP_X_CSRFTOKEN"] = client.cookies["csrftoken"].value
    login_via_discord(client, "site")
    assert client.session["_auth_user_id"] == str(user.pk)
    user.refresh_from_db()
    assert user.notify_channel == User.NotifyChannel.DM


def test_login_after_deletion_creates_a_new_player(client: Client, fake_discord: dict) -> None:
    login_via_discord(client)
    original = User.objects.get()
    response = client.post(reverse("delete_data"), {"confirm": original.pk})
    assert response.url == reverse("home")
    assert "_auth_user_id" not in client.session
    assert not SocialAccount.objects.exists()
    login_via_discord(client)
    original.refresh_from_db()
    current = SocialAccount.objects.get().user
    assert original.is_anonymized and not original.is_active
    assert original.username != current.username
    assert current.pk != original.pk and current.display_name == "Nelly"
    assert client.session["_auth_user_id"] == str(current.pk)
