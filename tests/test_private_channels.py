import json

import httpx
import pytest
from allauth.socialaccount.models import SocialAccount
from django.test import Client
from django.urls import reverse
from django_q.models import OrmQ

from accounts.models import DiscordStatus, NotifyChannel, User
from accounts.services import (
    create_notification,
    deliver_channel_message,
    ensure_notification_channel,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db

CATEGORY = {"id": "20", "guild_id": "10", "type": 4}
RULES = [
    {"type": 0, "id": "10", "allow": "0", "deny": "1024"},
    {"type": 1, "id": "30", "allow": "66560", "deny": "0"},
    {"type": 1, "id": "40", "allow": "3072", "deny": "0"},
]
CHANNEL = {
    "type": 0,
    "id": "50",
    "guild_id": "10",
    "parent_id": "20",
    "permission_overwrites": RULES[::-1],
}


@pytest.fixture
def player() -> User:
    user = make_user(notify_channel=NotifyChannel.CHANNEL)
    SocialAccount.objects.create(user=user, provider="discord", uid="30")
    return user


@pytest.fixture
def api(settings, monkeypatch: pytest.MonkeyPatch) -> dict:
    settings.DISCORD_BOT_TOKEN = "test-token"
    settings.DISCORD_GUILD_ID = "10"
    settings.DISCORD_NOTIFICATION_CATEGORY_ID = "20"
    calls = []
    replies = {
        "GET guilds/10/members/30": {"user": {"id": "30"}},
        "GET users/@me": {"id": "40"},
        "GET guilds/10/channels": [CATEGORY],
        "POST guilds/10/channels": CHANNEL,
        "GET channels/50": CHANNEL,
        "POST channels/50/messages": {"id": "60"},
    }

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bot test-token"
        route = f"{request.method} {request.url.path.removeprefix('/api/v10/')}"
        calls.append((route, json.loads(request.content) if request.content else None))
        reply = replies[route]
        if isinstance(reply, int):
            return httpx.Response(reply, json={})
        return httpx.Response(200, json=reply)

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)
    )
    return {"calls": calls, "replies": replies}


def test_create_once_and_deliver(player: User, api: dict) -> None:
    assert ensure_notification_channel(player) == "50"
    player.refresh_from_db()
    assert player.discord_channel_id == "50"
    assert ensure_notification_channel(player) == "50"
    assert len(api["calls"]) == 4
    route, data = api["calls"][-1]
    assert route == "POST guilds/10/channels"
    assert data["parent_id"] == "20" and data["type"] == 0
    assert data["permission_overwrites"] == RULES
    event = create_notification(player, "team_added", {"team_name": "@everyone"})
    assert event.discord_status == DiscordStatus.PENDING
    assert OrmQ.objects.get().task["args"] == (event.pk,)
    deliver_channel_message(event.pk)
    deliver_channel_message(event.pk)
    event.refresh_from_db()
    assert event.discord_status == DiscordStatus.SENT and event.is_read
    assert len(api["calls"]) == 8
    assert api["calls"][-1] == (
        "POST channels/50/messages",
        {
            "content": "Вас добавили в команду «@everyone».",
            "allowed_mentions": {"parse": []},
        },
    )


def test_recover_existing_channel(player: User, api: dict) -> None:
    api["replies"]["GET guilds/10/channels"] = [CATEGORY, CHANNEL]
    assert ensure_notification_channel(player) == "50"
    assert all(route.startswith("GET") for route, _ in api["calls"])


@pytest.mark.parametrize(
    "category", [CATEGORY | {"type": 0}, CATEGORY | {"id": "21"}, CATEGORY | {"guild_id": "11"}]
)
def test_invalid_category(player: User, api: dict, category: dict) -> None:
    api["replies"]["GET guilds/10/channels"] = [category]
    assert ensure_notification_channel(player) is None
    assert all(route.startswith("GET") for route, _ in api["calls"])


@pytest.mark.parametrize(
    ("route", "reply"),
    [
        ("GET guilds/10/members/30", 404),
        ("GET channels/50", 403),
        ("GET channels/50", 404),
        ("GET channels/50", CHANNEL | {"parent_id": "21"}),
        ("GET channels/50", CHANNEL | {"guild_id": "11"}),
        ("GET channels/50", CHANNEL | {"permission_overwrites": RULES[1:]}),
        ("GET channels/50", CHANNEL | {"permission_overwrites": [*RULES, RULES[1] | {"id": "31"}]}),
        ("POST channels/50/messages", 403),
    ],
)
def test_failed_delivery(player: User, api: dict, route: str, reply: object) -> None:
    player.discord_channel_id = "50"
    player.save()
    api["replies"][route] = reply
    event = create_notification(player, "minecraft_account_transferred")
    deliver_channel_message(event.pk)
    saved = player.notifications.get()
    assert saved.is_read and saved.discord_status == DiscordStatus.FAILED
    assert api["calls"][-1][0] == route


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"is_anonymized": True, "discord_channel_id": "50"},
        {"notify_channel": NotifyChannel.DM, "discord_channel_id": "50"},
    ],
)
def test_no_recipient(player: User, api: dict, change: dict) -> None:
    event = create_notification(player, "minecraft_account_transferred")
    User.objects.filter(pk=player.pk).update(**change)
    deliver_channel_message(event.pk)
    event.refresh_from_db()
    assert event.discord_status == DiscordStatus.FAILED
    assert not api["calls"]


def test_profile_creates_channel_on_selection(client: Client, player: User, api: dict) -> None:
    player.notify_channel = NotifyChannel.SITE
    player.save(update_fields=["notify_channel"])
    client.force_login(player)
    url = reverse("save_notify_channel")
    profile = client.get(reverse("profile")).content.decode()
    assert "Discord сервер" in profile and "Приватный канал" not in profile
    assert not api["calls"]
    response = client.post(url, {"notify_channel": "channel"}, headers={"HX-Request": "true"})
    assert response.status_code == 200
    fragment = response.content.decode()
    assert "Канал: Discord сервер" in fragment and "<html" not in fragment
    player.refresh_from_db()
    assert player.notify_channel == NotifyChannel.CHANNEL
    assert player.discord_channel_id == "50"
    assert api["calls"][-1][0] == "POST guilds/10/channels"
    client.post(url, {"notify_channel": "site"})
    response = client.post(url, {"notify_channel": "channel"})
    assert response.url == reverse("profile", fragment="notifications")
    player.refresh_from_db()
    assert player.notify_channel == NotifyChannel.CHANNEL
    assert sum(route.startswith("POST") for route, _ in api["calls"]) == 1


@pytest.mark.parametrize("htmx", [True, False])
@pytest.mark.parametrize(
    ("existing", "route"),
    [
        (None, "GET guilds/10/members/30"),
        (None, "POST guilds/10/channels"),
        ("50", "GET guilds/10/members/30"),
        ("50", "GET channels/50"),
    ],
)
def test_profile_falls_back_to_site(
    client: Client, player: User, api: dict, htmx: bool, existing: str | None, route: str
) -> None:
    player.notify_channel = NotifyChannel.DM
    player.discord_channel_id = existing
    player.save()
    api["replies"][route] = 403
    client.force_login(player)
    response = client.post(
        reverse("save_notify_channel"),
        {"notify_channel": "channel"},
        headers={"HX-Request": "true"} if htmx else {},
        follow=True,
    )
    html = response.content.decode()
    assert "Канал: Сайт" in html
    assert "Не удалось подключиться к каналу Discord" in html
    assert ("<html" not in html) == htmx
    player.refresh_from_db()
    assert player.notify_channel == NotifyChannel.SITE
    assert player.discord_channel_id == existing
    assert api["calls"][-1][0] == route
