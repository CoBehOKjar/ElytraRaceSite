from unittest.mock import patch

import pytest
from allauth.socialaccount.models import SocialAccount
from django.db import OperationalError, transaction
from django_q.models import OrmQ

from accounts.discord import DeliveryResult
from accounts.models import DiscordStatus, Notification, NotifyChannel, User
from accounts.services import create_notification, deliver_direct_message, notification_text
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def dm_user() -> User:
    user = make_user(notify_channel=NotifyChannel.DM)
    SocialAccount.objects.create(user=user, provider="discord", uid="12345")
    return user


def test_dm_queued_by_id_and_rolled_back_with_notification() -> None:
    user = dm_user()
    with transaction.atomic():
        event = create_notification(user, "team_added", {"team_name": "Rocket"})
        queued = OrmQ.objects.get()
        assert queued.func() == "accounts.services.deliver_direct_message"
        assert queued.task["args"] == (event.pk,)
        assert queued.task["kwargs"] == {}
        assert event.discord_status == DiscordStatus.PENDING
        transaction.set_rollback(True)
    assert not Notification.objects.exists()
    assert not OrmQ.objects.exists()


@pytest.mark.parametrize("channel", [NotifyChannel.SITE, NotifyChannel.CHANNEL])
def test_other_channels_do_not_queue_dms(channel: str) -> None:
    create_notification(make_user(notify_channel=channel), "minecraft_account_transferred")
    if channel == NotifyChannel.CHANNEL:
        assert OrmQ.objects.get().func() == "accounts.services.deliver_channel_message"
    else:
        assert not OrmQ.objects.exists()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (DeliveryResult.SENT, DiscordStatus.SENT),
        (DeliveryResult.FAILED, DiscordStatus.FAILED),
        (DeliveryResult.RATE_LIMITED, DiscordStatus.FAILED),
        (DeliveryResult.UNDELIVERABLE, DiscordStatus.FAILED),
    ],
)
def test_delivery_keeps_site_notification_and_skips_replays(
    result: DeliveryResult, expected: DiscordStatus
) -> None:
    user = dm_user()
    event = create_notification(user, "team_added", {"team_name": "Ветер"})
    with patch("accounts.discord.send_direct_message", return_value=result) as send:
        deliver_direct_message(event.pk)
        deliver_direct_message(event.pk)
        send.assert_called_once_with("12345", "Вас добавили в команду «Ветер».", color=0x3AA6C8)
    saved = user.notifications.get()
    assert saved.discord_status == expected
    assert saved.is_read
    assert notification_text(saved) == notification_text(event)


def test_queue_error_keeps_site_copy() -> None:
    with patch("accounts.services.async_task", side_effect=OperationalError):
        event = create_notification(dm_user(), "minecraft_account_transferred")
    assert event.discord_status == DiscordStatus.FAILED
    assert Notification.objects.get().discord_status == DiscordStatus.FAILED


@pytest.mark.parametrize("change", ["site", "missing_account", "anonymized", "deleted"])
def test_worker_rechecks_recipient(change: str) -> None:
    user = dm_user()
    event = create_notification(user, "minecraft_account_transferred")
    if change == "site":
        User.objects.filter(pk=user.pk).update(notify_channel=NotifyChannel.SITE)
    elif change == "missing_account":
        SocialAccount.objects.filter(user=user).delete()
    elif change == "anonymized":
        User.objects.filter(pk=user.pk).update(is_anonymized=True)
    else:
        user.notifications.all().delete()
    with patch("accounts.discord.send_direct_message") as send:
        deliver_direct_message(event.pk)
        send.assert_not_called()
    if change != "deleted":
        event.refresh_from_db()
        assert event.discord_status == DiscordStatus.FAILED
    else:
        assert not user.notifications.exists()
