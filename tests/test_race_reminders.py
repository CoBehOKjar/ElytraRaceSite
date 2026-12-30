from datetime import timedelta
from unittest.mock import patch

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_q.models import OrmQ, Schedule
from django_q.scheduler import scheduler

from accounts.discord import DeliveryResult
from accounts.models import Notification, User
from accounts.services import deliver_direct_message, notification_text, send_race_reminders
from seasons.models import Race
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
def test_reminder_schedule_survives_restart() -> None:
    call_command("schedule_race_reminders")
    first = Schedule.objects.get()
    call_command("schedule_race_reminders")
    schedule = Schedule.objects.get()
    assert schedule.pk == first.pk and schedule.next_run == first.next_run
    assert schedule.schedule_type == Schedule.MINUTES
    assert schedule.minutes == 1 and schedule.repeats == -1
    Schedule.objects.update(next_run=timezone.now() - timedelta(seconds=2))
    scheduler()
    scheduler()
    assert OrmQ.objects.get().func() == "accounts.services.send_race_reminders"


def test_settings_are_private_and_csrf_protected() -> None:
    url = reverse("save_race_reminder")
    player = make_user(notify_channel="dm")
    other = make_user()
    client = Client(enforce_csrf_checks=True)
    assert Client().post(url, {"reminder": "off"}).status_code == 302
    client.force_login(player)
    assert client.get(url).status_code == 405
    page = client.get(reverse("profile")).text
    assert "Напоминание: За 1 час" in page and "Свой вариант" in page
    label = 'id="reminder-options-title">Напоминание о старте гонки</div>'
    assert page.index(label) < page.index('name="reminder" value="off"')
    assert client.post(url, {"reminder": "off"}).status_code == 403
    client.defaults["HTTP_X_CSRFTOKEN"] = client.cookies["csrftoken"].value
    for value, expected in [("00:01", 1), ("99:59", 5999), ("off", None), ("01:00", 60)]:
        response = client.post(
            url, {"reminder": value, "user_id": other.pk}, HTTP_HX_REQUEST="true"
        )
        assert response.status_code == 200 and "<html" not in response.text
        assert 'id="notification-settings"' in response.text
        assert "Отключено" in response.text and "Канал: Личные сообщения" in response.text
        player.refresh_from_db()
        assert player.reminder_minutes == expected
        other.refresh_from_db()
        assert other.reminder_minutes == 60
    assert client.post(url, {"reminder": "02:20"}).url == reverse(
        "profile", fragment="notifications"
    )
    client.post(reverse("save_notify_channel"), {"notify_channel": "site"})
    assert "Напоминание: За 02:20" in client.get(reverse("profile")).text


@pytest.mark.parametrize(
    "value", ["", "00:00", "01:60", "100:00", "-1:15", "01:-1", "1:30", "1200", "00:01:00"]
)
def test_invalid_interval(client: Client, value: str) -> None:
    player = make_user()
    client.force_login(player)
    assert client.post(reverse("save_race_reminder"), {"reminder": value}).status_code == 400
    player.refresh_from_db()
    assert player.reminder_minutes == 60


@pytest.mark.parametrize("minutes", [-1, 0, 6000])
def test_database_limits(minutes: int) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        make_user(reminder_minutes=minutes)


START = 1_704_038_400


def check_at(timestamp: int) -> int:
    with patch("core.time.time") as clock:
        clock.time.return_value = timestamp
        return send_race_reminders()


@pytest.fixture
def race() -> Race:
    return make_race(make_season(status="running"), status="registration", starts_at=START)


def test_reminders_for_current_roster_only(race: Race) -> None:
    team = make_team(race.season)
    captain = make_user(timezone="Asia/Tokyo")
    pit = make_user(reminder_minutes=1, timezone="Europe/Moscow")
    make_membership(team, user=captain, is_captain=True)
    make_membership(team, user=pit, game_role="pit_stopper")
    make_membership(team, user=make_user(reminder_minutes=None))
    make_membership(team, account=make_account())
    make_membership(make_team(make_season()), user=make_user())
    assert check_at(START - 3601) == 0
    assert check_at(START - 3600) == 1
    event = captain.notifications.get()
    assert "01.01.2024 01:00 (19:00 МСК)" in notification_text(event)
    assert event.kind == "race_reminder" and not event.is_read and event.discord_status is None
    assert check_at(START - 61) == 0
    assert check_at(START - 11) == 1
    assert "31.12.2023 19:00" in notification_text(pit.notifications.get())
    assert check_at(START - 1) == 0
    make_membership(team, user=make_user())
    assert check_at(START) == check_at(START + 1) == 0


@pytest.mark.parametrize(
    "state", ["soon", "finished", "archived_season", "archived_race", "started", "ended"]
)
def test_unavailable_races(race: Race, state: str) -> None:
    make_membership(make_team(race.season), user=make_user())
    if state == "archived_season":
        race.season.archived_at = 1
    elif state == "archived_race":
        race.archived_at = 1
    elif state in ("started", "ended"):
        race.status = "running" if state == "started" else "finished"
    else:
        race.season.status = state
    race.season.save()
    race.save()
    assert check_at(START - 10) == 0


def test_reschedule_and_five_minute_limit(race: Race) -> None:
    player = make_user()
    team = make_team(race.season)
    make_membership(team, user=player)
    assert check_at(START - 3600) == 1
    race.starts_at += 60
    race.save()
    make_membership(team, user=make_user())
    second = make_race(race.season, starts_at=START)
    assert check_at(START - 3540) == 3
    assert check_at(START - 3301) == 0
    assert check_at(START - 3300) == 1
    assert check_at(START - 3299) == 0
    assert player.notifications.filter(payload__race_id=second.pk).count() == 1
    assert player.notifications.filter(payload__starts_at=race.starts_at).count() == 1
    race.starts_at += 7200
    race.save()
    assert check_at(START - 200) == 0
    assert check_at(race.starts_at - 3600) == 2


@pytest.mark.parametrize("change", ["moved", "disabled", "left", "started", "unchanged"])
def test_discord_checks_again_before_delivery(race: Race, change: str) -> None:
    user = make_user(notify_channel="dm")
    SocialAccount.objects.create(user=user, provider="discord", uid="100")
    seat = make_membership(make_team(race.season), user=user)
    assert check_at(START - 3600) == 1
    assert check_at(START - 3500) == 0
    event = Notification.objects.get()
    assert event.is_read and OrmQ.objects.get().task["args"] == (event.pk,)
    if change == "moved":
        Race.objects.update(starts_at=START + 500)
    elif change == "disabled":
        User.objects.update(reminder_minutes=None)
    elif change == "left":
        seat.delete()
    now = START if change == "started" else START - 600
    with (
        patch("accounts.services.now_ts", return_value=now),
        patch("accounts.discord.send_direct_message", return_value=DeliveryResult.SENT) as send,
    ):
        deliver_direct_message(event.pk)
        deliver_direct_message(event.pk)
    assert send.call_count == int(change == "unchanged")
    event.refresh_from_db()
    assert event.discord_status == ("sent" if change == "unchanged" else "failed")


def test_max_interval_and_rollback(race: Race) -> None:
    user = make_user(notify_channel="channel", reminder_minutes=5999)
    make_membership(make_team(race.season), user=user)
    due = START - 5999 * 60
    assert check_at(due - 1) == 0
    with transaction.atomic():
        assert check_at(due) == 1
        assert OrmQ.objects.get().func() == "accounts.services.deliver_channel_message"
        transaction.set_rollback(True)
    assert not Notification.objects.exists() and not OrmQ.objects.exists()
    assert check_at(due + 10) == 1
    assert check_at(START - 10) == 0
