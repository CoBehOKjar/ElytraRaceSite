import json
import re
from html import unescape

import pytest
from django.contrib.staticfiles import finders
from django.test import Client
from django.urls import reverse

from accounts.services import create_notification
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_browser_controls_are_at_the_bottom_of_the_bell(client: Client) -> None:
    assert finders.find("sounds/notification.mp3")
    guest = client.get(reverse("account_login")).text
    assert "browser-notifications.js" not in guest and "desktop-alerts" not in guest
    client.force_login(make_user())
    for route in ("profile", "home"):
        page = client.get(reverse(route)).text
        assert "browser-notifications.js" in page and "sounds/notification.mp3" in page
        popup = page.split('id="notification-popup"', 1)[1].split("</aside>", 1)[0]
        assert popup.index("notification-preview") < popup.index("desktop-alerts")
        assert 'role="switch"' in popup and "Уведомления на рабочем столе" in popup
        assert 'type="range" id="alert-volume" min="0" max="100"' in popup
        assert "Уведомления заблокированы. Разрешите их в настройках браузера." in popup
        assert "requestPermission(" not in page
        assert page.count('id="desktop-alerts"') == page.count('id="alert-volume"') == 1


def test_poll_returns_only_new_unread_messages_for_current_account(client: Client) -> None:
    user = make_user()
    client.force_login(user)
    url = reverse("notification_count")
    first = create_notification(user, "team_added", {"team_name": "Старая"})
    initial = client.get(reverse("home")).text
    assert f'data-latest="{first.pk}"' in initial
    assert "Старая" not in initial and "data-alerts" not in initial
    first.is_read = True
    first.save()
    other = make_user()
    create_notification(other, "team_added", {"team_name": "Чужая"})
    team = '<b>"&</b>'
    new = create_notification(user, "team_added", {"team_name": team})
    last = create_notification(user, "team_deleted", {"team_name": "Финиш"})
    headers = {"X-Notification-Owner": str(user.pk), "X-Notification-After": str(first.pk)}
    response = client.get(url, headers=headers)
    assert "no-store" in response["Cache-Control"]
    assert "<b>2</b>" in response.text and f'data-latest="{last.pk}"' in response.text
    assert "Чужая" not in response.text and team not in response.text
    match = re.search(r'data-alerts="([^"]+)"', response.text)
    assert match
    assert json.loads(unescape(match[1])) == [
        {"id": new.pk, "text": f"Вас добавили в команду «{team}»."},
        {"id": last.pk, "text": "Команда «Финиш» расформирована."},
    ]
    assert not user.notifications.filter(pk=new.pk, is_read=True).exists()
    for cursor in (str(last.pk), "-1", "", "a", "1" * 100):
        headers["X-Notification-After"] = cursor
        assert "data-alerts" not in client.get(url, headers=headers).text
    client.logout()
    assert client.get(url, headers=headers).status_code == 286
    client.force_login(other)
    headers["X-Notification-After"] = "0"
    for route in ("notification_count", "notifications"):
        stale = client.get(reverse(route), headers=headers)
        assert stale.status_code == 286 and not stale.content


def test_browser_alerts_follow_channel_and_keep_csrf() -> None:
    client = Client(enforce_csrf_checks=True)
    user = make_user()
    client.force_login(user)
    client.get(reverse("profile"))
    token = client.cookies["csrftoken"].value
    session = client.session.session_key
    headers = {"X-Notification-Owner": str(user.pk), "X-Notification-After": "0"}
    url = reverse("notification_count")
    create_notification(user, "team_added", {"team_name": "Ветер"})
    assert "data-alerts" not in client.get(url).text
    assert f'data-latest="{user.notifications.get().pk}"' in client.get(url).text
    assert "data-alerts" in client.get(url, headers=headers).text
    change = reverse("save_notify_channel")
    assert client.post(change, {"notify_channel": "dm"}).status_code == 403
    for channel in ("dm", "site"):
        fragment = client.post(
            change,
            {"notify_channel": channel},
            headers={"HX-Request": "true", "X-CSRFToken": token},
        )
        assert f'data-channel="{channel}"' in fragment.text
        assert "desktop-alerts" not in fragment.text and "alert-volume" not in fragment.text
        result = client.get(url, headers=headers)
        assert ("data-alerts" in result.text) == (channel == "site")
        assert client.session.session_key == session
        assert client.cookies["csrftoken"].value == token
