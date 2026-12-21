from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from django.test import Client
from django.urls import reverse
from django_q.models import OrmQ

from accounts.models import MinecraftAccount, Notification, User
from accounts.mojang import Profile
from accounts.services import verify_minecraft
from core.time import now_ts
from tests.factories import make_account, make_membership, make_season, make_team, make_user

pytestmark = pytest.mark.django_db

CALLBACK = "/profile/minecraft/microsoft/callback/"


@pytest.fixture
def player(client: Client, settings) -> User:
    settings.MICROSOFT_CLIENT_ID = "test-client"
    settings.MICROSOFT_CLIENT_SECRET = "test-secret"
    user = make_user()
    client.force_login(user)
    return user


def start(client: Client, token: str | None = None) -> str:
    response = client.post(reverse("verify_minecraft"), {"token": token} if token else {})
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
    assert (
        f'class="btn btn--ghost btn--sm" data-back href="{reverse("profile")}"'
        in page.content.decode()
    )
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


def occupied_search(client: Client, account: MinecraftAccount) -> str:
    with patch("accounts.mojang.by_nickname", return_value=Profile(account.uuid, account.nickname)):
        page = client.post(reverse("search_minecraft"), {"nickname": account.nickname})
    assert "Войти через Microsoft" in page.text
    return page.context["token"]


@pytest.mark.parametrize("channel", ["site", "dm"])
def test_transfer_keeps_previous_seat_and_notifies_once(
    client: Client, player: User, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    owner = make_user(notify_channel=channel)
    account = make_account(user=owner)
    seat = make_membership(make_team(make_season()), user=owner, account=account, is_captain=True)
    state = start(client, occupied_search(client, account))
    mock_profile(monkeypatch, account.uuid, "Renamed")
    params = {"code": "private-code", "state": state}
    before = now_ts()
    response = client.get(CALLBACK, params)
    assert response.url == reverse("profile")
    assert "minecraft_verification" not in client.session
    client.get(CALLBACK, params)
    account.refresh_from_db()
    seat.refresh_from_db()
    assert account.user == player and account.verified and account.nickname == "Renamed"
    assert before <= account.verified_at <= now_ts()
    assert seat.user == owner and seat.account is None and seat.is_captain
    notice = Notification.objects.get(kind="minecraft_account_transferred")
    assert notice.user == owner and notice.kind == "minecraft_account_transferred"
    assert notice.is_read == (channel == "dm")
    deadline = Notification.objects.get(kind="rebind_required")
    assert deadline.user == owner and deadline.payload["deadline_at"] == seat.rebind_deadline_at
    assert seat.rebind_deadline_at == account.verified_at + 86400
    assert OrmQ.objects.count() == 2 * int(channel == "dm")


@pytest.mark.parametrize("change", ["uuid", "owner", "verified", "linked"])
def test_stale_transfer_is_rejected(
    client: Client, player: User, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    account = make_account(user=make_user())
    state = start(client, occupied_search(client, account))
    if change == "owner":
        account.user = make_user()
        account.save()
    elif change == "verified":
        account.verified = True
        account.verified_at = now_ts()
        account.save()
    elif change == "linked":
        make_account(user=player)
    mock_profile(monkeypatch, "f" * 32 if change == "uuid" else account.uuid, account.nickname)
    response = client.get(CALLBACK, {"code": "abc", "state": state}, follow=True)
    expected = {"uuid": "не совпадает", "linked": "У вас уже есть"}
    assert expected.get(change, "Повторите поиск") in response.text
    assert MinecraftAccount.objects.get(pk=account.pk).user == account.user
    assert not Notification.objects.exists()


def test_transfer_requires_own_current_search(client: Client, player: User) -> None:
    account = make_account(user=make_user())
    token = occupied_search(client, account)
    client.force_login(make_user())
    url = reverse("verify_minecraft")
    assert client.post(url, {"token": token}).url == reverse("profile")
    client.force_login(player)
    account.verified = True
    account.save()
    assert client.post(url, {"token": token}).url == reverse("profile")
    assert "minecraft_verification" not in client.session


def test_transfer_rolls_back_if_notification_fails(
    client: Client, player: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = make_user()
    account = make_account(user=owner)
    seat = make_membership(make_team(make_season()), user=owner, account=account)
    state = start(client, occupied_search(client, account))
    mock_profile(monkeypatch, account.uuid, account.nickname)
    with (
        patch("accounts.services.create_notification", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.get(CALLBACK, {"code": "abc", "state": state})
    account.refresh_from_db()
    seat.refresh_from_db()
    assert account.user == owner and not account.verified
    assert seat.account == account
