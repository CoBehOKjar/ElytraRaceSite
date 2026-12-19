from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.services import update_timezone
from core.templatetags.event_time import player_time
from tests.factories import make_user

WINTER = int(datetime(2026, 1, 15, 14, 30, tzinfo=UTC).timestamp())
SUMMER = int(datetime(2026, 7, 15, 14, 30, tzinfo=UTC).timestamp())


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("Europe/Moscow", "17:30"),
        (None, "17:30"),
        ("Bad/Name", "17:30"),
        ("UTC", "14:30 (17:30 МСК)"),
        ("Asia/Kathmandu", "20:15 (17:30 МСК)"),
        ("Asia/Vladivostok", "00:30 (17:30 МСК)"),
    ],
)
def test_player_time(zone: str | None, expected: str) -> None:
    assert player_time(WINTER, zone) == expected


def test_dst_depends_on_event_date() -> None:
    assert player_time(WINTER, "Europe/London") == "14:30 (17:30 МСК)"
    assert player_time(SUMMER, "Europe/London") == "15:30 (17:30 МСК)"


@pytest.mark.django_db
def test_guest_gets_moscow_fallback_and_no_write_access(client: Client) -> None:
    with patch("core.views.now_ts", return_value=WINTER):
        html = client.get("/").content.decode()
    assert f'data-timestamp="{WINTER}" data-live>17:30</time>' in html
    assert "js/event-time.js" in html
    url = reverse("save_timezone")
    assert url not in html
    assert client.post(url, {"timezone": "UTC"}).status_code == 302


@pytest.mark.django_db
def test_browser_zone_saved_only_for_session_owner() -> None:
    client = Client(enforce_csrf_checks=True)
    player = make_user(timezone="Asia/Tokyo")
    other = make_user()
    client.force_login(player)
    url = reverse("save_timezone")
    client.get("/")
    data = {"timezone": "UTC", "user_id": other.pk}
    assert client.get(url).status_code == 405
    assert client.post(url, data).status_code == 403
    response = client.post(url, data, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
    assert response.status_code == 204
    player.refresh_from_db()
    other.refresh_from_db()
    assert player.timezone == "UTC"
    assert other.timezone is None
    with patch("core.views.now_ts", return_value=WINTER):
        html = client.get("/").content.decode()
    assert 'data-zone="UTC"' in html
    assert "14:30 (17:30 МСК)" in html


@pytest.mark.django_db
def test_unchanged_zone_skips_write(django_assert_num_queries) -> None:
    player = make_user(timezone="Europe/Moscow")
    with django_assert_num_queries(0):
        update_timezone(player, "Europe/Moscow")


@pytest.mark.django_db
@pytest.mark.parametrize("zone", ["", "Mars/Phobos", "../UTC", "X" * 65])
def test_bad_zone_does_not_replace_valid_zone(client: Client, zone: str) -> None:
    player = make_user(timezone="Asia/Tokyo")
    client.force_login(player)
    assert client.post(reverse("save_timezone"), {"timezone": zone}).status_code == 400
    player.refresh_from_db()
    assert player.timezone == "Asia/Tokyo"
