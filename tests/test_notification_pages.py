import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import Notification
from accounts.services import create_notification
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def read_url(item: Notification) -> str:
    return reverse("read_notification", args=[item.pk])


def test_guest_has_no_notifications(client: Client) -> None:
    assert b"notification-link" not in client.get(reverse("home")).content
    assert client.get(reverse("notifications")).status_code == 302
    assert client.get(reverse("notification_count")).status_code == 286
    item = create_notification(make_user(), "minecraft_account_transferred")
    assert client.post(read_url(item)).status_code == 302
    item.refresh_from_db()
    assert not item.is_read


def test_private_list_and_counter(client: Client) -> None:
    user = make_user()
    client.force_login(user)
    other = create_notification(make_user(), "team_added", {"team_name": "Секрет"})
    assert "Уведомлений пока нет." in client.get(reverse("profile")).content.decode()
    assert client.post(read_url(other)).status_code == 404
    other.refresh_from_db()
    assert not other.is_read
    first = create_notification(user, "team_added", {"team_name": "<Rocket>"})
    second = create_notification(user, "minecraft_account_transferred")
    header = client.get(reverse("home")).content.decode()
    assert header.count('id="notification-count"') == 1
    assert 'href="/profile/#notifications"' in header and "<b>2</b>" in header
    page = client.get(reverse("profile")).content.decode()
    assert "Секрет" not in page
    assert page.index(read_url(second)) < page.index(read_url(first))
    assert "«&lt;Rocket&gt;»" in page
    assert b"<b>2</b>" in client.get(reverse("notification_count")).content


def test_read_is_post_only_and_idempotent(client: Client) -> None:
    user = make_user(notify_channel="dm")
    client.force_login(user)
    event = create_notification(user, "minecraft_account_transferred")
    url = read_url(event)
    assert client.get(url).status_code == 405
    for _ in range(2):
        response = client.post(url)
        assert response.status_code == 302 and response.url == reverse(
            "profile", fragment="notifications"
        )
    event.refresh_from_db()
    assert event.is_read and event.discord_status == "pending"
    html = client.get(reverse("profile")).content.decode()
    assert "Прочитано" in html and url not in html
    assert b"<b>" not in client.get(reverse("notification_count")).content


def test_htmx_updates_row_and_counter_with_csrf() -> None:
    client = Client(enforce_csrf_checks=True)
    user = make_user(timezone="Asia/Tokyo")
    client.force_login(user)
    item = create_notification(user, "minecraft_account_transferred")
    user.notifications.filter(pk=item.pk).update(created_at=1_704_038_400)
    create_notification(user, "team_added", {"team_name": "Rocket"})
    headers = {"HX-Request": "true"}
    assert client.post(read_url(item), headers=headers).status_code == 403
    client.get(reverse("profile"))
    headers["X-CSRFToken"] = client.cookies["csrftoken"].value
    response = client.post(read_url(item), headers=headers)
    html = response.content.decode()
    assert "Прочитано" in html and "Rocket" not in html and "<html" not in html
    assert 'id="notification-count"' in html and 'hx-swap-oob="true"' in html
    assert "<b>1</b>" in html
    assert "01.01.2024" in html and "01:00 (19:00 МСК)" in html


def test_popup_and_profile_share_notifications(client: Client) -> None:
    user = make_user()
    client.force_login(user)
    event = create_notification(user, "team_added", {"team_name": "Ветер"})
    target = reverse("profile", fragment="notifications")
    assert client.get(reverse("notifications")).url == target
    home = client.get(reverse("home")).content.decode()
    assert 'popovertarget="notification-popup"' in home
    assert f'href="{target}"' in home and "Все уведомления" in home
    assert "Ветер" not in home
    popup = client.get(reverse("notifications"), headers={"HX-Request": "true"}).content.decode()
    profile = client.get(reverse("profile")).content.decode()
    assert "<html" not in popup and 'id="notifications"' in profile
    assert "Ветер" in popup and "Ветер" in profile
    assert 'hx-swap-oob="outerHTML:.notification-list"' in popup
    assert 'id="notification-count"' in popup
    update = client.post(read_url(event), headers={"HX-Request": "true"}).content.decode()
    assert f'hx-swap-oob="outerHTML:.notification-{event.pk}"' in update
