from unittest.mock import patch

import pytest
from allauth.socialaccount.models import SocialAccount
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_q.models import OrmQ, Schedule
from django_q.scheduler import scheduler

from accounts.models import Notification
from accounts.mojang import Profile
from accounts.services import (
    anonymize_player,
    create_notification,
    delete_anonymized_channel,
    notification_text,
)
from core.models import AuditLog
from core.services import staff_bans
from core.time import now_ts
from scores.models import RaceRoster, ScoreEntry
from scores.services import store_result
from teams.models import Ban, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_confirmation_is_private_and_requires_csrf() -> None:
    client = Client(enforce_csrf_checks=True)
    url = reverse("delete_data")
    assert client.get(url).status_code == 302
    user = make_user()
    other = make_user()
    client.force_login(user)
    assert url in client.get(reverse("profile")).text
    page = client.get(url)
    assert "Все ваши результаты будут обезличены" in page.text
    assert "профиль будет заменён анонимным" in page.text
    assert "Подтвердить удаление" in page.text
    assert client.post(url, {"confirm": user.pk}).status_code == 403
    token = client.cookies["csrftoken"].value
    for confirm in ("", other.pk):
        assert (
            client.post(url, {"confirm": confirm, "csrfmiddlewaretoken": token}).status_code == 400
        )
    user.refresh_from_db()
    other.refresh_from_db()
    assert not user.is_anonymized and not other.is_anonymized


def test_delete_keeps_history_and_erases_personal_data(client: Client) -> None:
    uid = "934812746722237102"
    avatar = f"https://cdn.discordapp.com/avatars/{uid}/avatar54.png"
    player = make_user(
        username="PrivateDiscordNick", display_name="SecretPlayerName", avatar_url=avatar
    )
    SocialAccount.objects.create(
        user=player,
        provider="discord",
        uid=uid,
        extra_data={"username": player.username, "avatar": avatar},
    )
    account = make_account(
        user=player,
        nickname="PrivatePilot",
        uuid="abcd5412" * 4,
        verified=True,
        verified_at=123,
        nickname_synced_at=123,
    )
    secrets = (uid, avatar, player.username, player.display_name, account.nickname, account.uuid)
    team = make_team(make_season())
    make_membership(team, user=player, account=account, is_captain=True)
    successor = make_user()
    seat = make_membership(team, user=successor, account=make_account(user=successor))
    race = make_race(team.season)
    organizer = make_user(role="organizer")
    store_result(race=race, account=account, actor=organizer, time_ticks=204)
    old_score = ScoreEntry.objects.values().get()
    old_roster = list(RaceRoster.objects.order_by("pk").values())
    ban = Ban.objects.create(
        account=account, issued_by=organizer, reason="test", expires_at=now_ts() + 600
    )
    AuditLog.objects.create(action="ban", object_type="ban", object_id=ban.pk, actor_user=organizer)
    history = list(AuditLog.objects.order_by("pk").values())
    create_notification(player, "team_added", {"team_name": team.name})
    for kind, field, target in [
        ("manual_entry_removed", "account_id", account.pk),
        ("rebind_waiting", "player_id", player.pk),
    ]:
        event = create_notification(successor, kind, {"team_name": team.name, field: target})
        assert "Анонимный игрок" not in notification_text(event)

    profile = Profile(account.uuid, account.nickname)
    cache.set("mojang:name:privatepilot", profile)
    cache.set(f"mojang:skin:{account.uuid}", "skin")
    cache.set("minecraft:link:500:preview", (profile, 1, player.pk, None))
    cache.set("mojang:name:other", Profile("e" * 32, "Other"))
    client.force_login(player)
    second = Client()
    second.force_login(player)
    other = Client()
    other.force_login(successor)
    session = other.session
    session["minecraft_verification"] = {"transfer": {"owner_id": player.pk, "uuid": account.uuid}}
    session.save()
    start = now_ts()
    response = client.post(
        reverse("delete_data"), {"confirm": player.pk, "user_id": successor.pk}, follow=True
    )
    assert "Ваши данные удалены" in response.text
    assert (
        client.get(reverse("profile")).status_code
        == second.get(reverse("profile")).status_code
        == 302
    )
    assert other.get(reverse("profile")).status_code == 200
    assert "minecraft_verification" not in other.session
    player.refresh_from_db()
    account.refresh_from_db()
    assert player.is_anonymized and start <= player.anonymized_at <= now_ts()
    assert player.reminder_minutes is None
    assert str(player) == str(account) == "Анонимный игрок"
    assert player.avatar_url is player.display_name is player.discord_channel_id is None
    assert account.user_id is account.uuid is account.nickname is account.verified_at is None
    assert not account.verified and not player.notifications.exists()
    assert not SocialAccount.objects.filter(user=player).exists()
    assert not player.memberships.exists()
    seat.refresh_from_db()
    assert seat.is_captain
    assert ScoreEntry.objects.values().get() == old_score
    assert list(RaceRoster.objects.order_by("pk").values()) == old_roster
    assert list(AuditLog.objects.order_by("pk").values()) == history
    assert staff_bans(organizer).get()["player"] == "Анонимный игрок"
    assert all("Анонимный игрок" in notification_text(n) for n in successor.notifications.all())
    assert (
        "Анонимный игрок" in client.get(reverse("race_detail", args=[race.season_id, race.pk])).text
    )
    client.force_login(organizer)
    entries = client.get(reverse("staff:moderation")).context["page"]
    assert {entry.object_name for entry in entries} == {"Анонимный игрок"}
    assert cache.get("mojang:name:other").nickname == "Other"
    assert not cache.get("mojang:name:privatepilot") and not cache.get("minecraft:link:500:preview")
    database = "\n".join(connection.connection.iterdump())
    sessions = str([s.get_decoded() for s in Session.objects.all()])
    for value in secrets:
        assert value not in database and value not in sessions


def test_disband_archived_team_with_manual_player_and_keep_legacy_notice() -> None:
    player = make_user(display_name="Echo")
    team = make_team(make_season(archived_at=1))
    make_membership(team, user=player, is_captain=True)
    make_membership(team, account=make_account())
    event = Notification.objects.create(
        user=make_user(), kind="rebind_waiting", payload={"team_name": team.name, "player": "Echo"}
    )
    anonymize_player(player)
    assert not Team.objects.filter(pk=team.pk).exists()
    event.refresh_from_db()
    assert "Echo" in notification_text(event)


def test_last_admin_protected_and_staff_action_logged(client: Client) -> None:
    player = make_user(role="admin")
    make_user(role="admin", is_anonymized=True)
    client.force_login(player)
    url = reverse("delete_data")
    assert "назначьте другого администратора" in client.post(url, {"confirm": player.pk}).text
    player.refresh_from_db()
    assert not player.is_anonymized and not AuditLog.objects.exists()
    make_user(role="admin")
    assert client.post(url, {"confirm": player.pk}).url == reverse("home")
    player.refresh_from_db()
    assert player.is_anonymized
    assert AuditLog.objects.get(actor_user=player).action == "anonymize"


def test_rollback_restores_team_account_sessions_and_queue(client: Client) -> None:
    player = make_user(discord_channel_id="50", role="helper")
    social = SocialAccount.objects.create(user=player, provider="discord", uid="30")
    account = make_account(user=player)
    seat = make_membership(make_team(make_season()), user=player, account=account, is_captain=True)
    create_notification(player, "minecraft_account_transferred")
    client.force_login(player)
    with (
        patch("accounts.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        anonymize_player(player)
    assert not OrmQ.objects.exists()
    assert player.notifications.exists() and player.memberships.get() == seat
    assert client.get(reverse("profile")).status_code == 200
    player.refresh_from_db()
    social.refresh_from_db()
    account.refresh_from_db()
    assert not player.is_anonymized and account.user == player and social.user == player


def test_channel_deletion_is_deferred_retried_and_not_saved(client: Client) -> None:
    player = make_user(discord_channel_id="50", notify_channel="channel")
    SocialAccount.objects.create(user=player, provider="discord", uid="30")
    client.force_login(player)
    assert "ваш Discord ID и ID канала" in client.get(reverse("delete_data")).text
    with patch("accounts.discord.delete_private_channel", side_effect=[False, True]) as delete:
        anonymize_player(player)
        delete.assert_not_called()
        player.refresh_from_db()
        assert player.is_anonymized and player.discord_channel_id is None
        assert not SocialAccount.objects.filter(user=player).exists()
        job = OrmQ.objects.get()
        assert job.func() == "accounts.services.delete_anonymized_channel"
        assert job.task["save"] is False
        delete_anonymized_channel(*job.task["args"])
        delete.assert_called_once_with("30", "50")
        retry = Schedule.objects.get()
        assert retry.func == job.func()
        Schedule.objects.update(next_run=timezone.now())
        with patch("django_q.scheduler.close_old_django_connections"):
            scheduler()
        next_job = OrmQ.objects.latest("pk")
        assert next_job.task["args"] == ("30", "50", 4)
        assert next_job.task["save"] is False
        delete_anonymized_channel(*next_job.task["args"])
        assert not Schedule.objects.exists()
