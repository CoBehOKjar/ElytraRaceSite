import pytest
from django.test import Client
from django.urls import reverse

from accounts.services import create_notification
from tests.factories import make_user

pytestmark = pytest.mark.django_db

INVITE = "https://discord.gg/example"


def test_signup_and_profile_offer_current_channels(client: Client, settings) -> None:
    settings.DISCORD_INVITE_URL = INVITE
    login = client.get(reverse("account_login")).content.decode()
    assert "<legend>Где получать уведомления</legend>" in login and INVITE in login
    assert "Discord сервер" in login and "img/logos/discord-logo.svg" in login
    client.force_login(make_user())
    profile = client.get(reverse("profile")).content.decode()
    assert "Канал: Сайт" in profile and INVITE not in profile.partition("<footer")[0]
    for html in (profile, login):
        assert 'value="dm"' in html and 'value="site"' in html
    assert 'value="channel"' not in login
    assert 'value="channel"' in profile


def test_switch_keeps_history_and_only_counts_site_notifications(client: Client, settings) -> None:
    settings.DISCORD_INVITE_URL = INVITE
    user = make_user()
    other = make_user()
    client.force_login(user)
    first = create_notification(user, "minecraft_account_transferred")
    url = reverse("save_notify_channel")
    response = client.post(
        url, {"notify_channel": "dm", "user_id": other.pk}, headers={"HX-Request": "true"}
    )
    fragment = response.content.decode()
    assert "Канал: Личные сообщения" in fragment and INVITE in fragment and "<html" not in fragment
    assert 'class="secondary-action"' in fragment and "img/logos/discord-logo.svg" in fragment
    assert "Discord сервер" in fragment and "Копии на сайте" not in fragment
    user.refresh_from_db()
    other.refresh_from_db()
    assert user.notify_channel == "dm" and other.notify_channel == "site"
    copy = create_notification(user, "team_added", {"team_name": "Ветер"})
    assert copy.is_read and copy.discord_status == "pending"
    profile = client.get(reverse("profile")).content.decode()
    assert "Ветер" in profile and "Прочитано" in profile and "<b>1</b>" in profile
    response = client.post(url, {"notify_channel": "site"})
    assert response.url == reverse("profile", fragment="notifications")
    user.refresh_from_db()
    assert user.notify_channel == "site"
    first.refresh_from_db()
    copy.refresh_from_db()
    assert not first.is_read and copy.is_read
    assert not create_notification(user, "minecraft_account_transferred").is_read


def test_rejects_guest_get_invalid_channel_and_missing_csrf(client: Client) -> None:
    url = reverse("save_notify_channel")
    assert client.post(url, {"notify_channel": "dm"}).status_code == 302
    user = make_user()
    client.force_login(user)
    assert client.get(url).status_code == 405
    for choice in ("bad", ""):
        assert client.post(url, {"notify_channel": choice}).status_code == 400
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(user)
    assert strict.post(url, {"notify_channel": "dm"}).status_code == 403
    user.refresh_from_db()
    assert user.notify_channel == "site"


@pytest.mark.parametrize("channel", ["site", "dm", "channel"])
def test_profile_discord_invite(client: Client, settings, channel: str) -> None:
    settings.DISCORD_INVITE_URL = INVITE
    client.force_login(make_user(notify_channel=channel))
    html = client.get(reverse("profile")).content.decode()
    expected = 0 if channel == "site" else 1
    assert html.partition("<footer")[0].count(f'href="{INVITE}"') == expected
    assert html.count("Чтобы получать уведомления от бота, вступите на сервер Discord.") == expected
