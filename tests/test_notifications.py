from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.template import Context, Template
from django.utils.translation import override

from accounts.models import Notification, NotifyChannel
from accounts.services import create_notification, notification_text, notify_team_event
from core.time import now_ts
from tests.factories import make_user

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("channel", "expected_status"),
    [(NotifyChannel.SITE, None), (NotifyChannel.DM, "pending"), (NotifyChannel.CHANNEL, "pending")],
)
def test_notification_is_saved_for_recipient(channel: str, expected_status: str | None) -> None:
    user = make_user(notify_channel=channel)
    before = now_ts()
    event = create_notification(user, "team_added", {"team_name": "Ракета"})
    saved = user.notifications.get()
    assert saved.pk == event.pk
    assert saved.kind == "team_added"
    assert saved.payload == {"team_name": "Ракета"}
    assert before <= saved.created_at <= now_ts()
    assert saved.is_read == (channel != NotifyChannel.SITE)
    assert saved.discord_status == expected_status


def test_translation_is_selected_when_rendering() -> None:
    with override("en"):
        event = create_notification(make_user(), "team_added", {"team_name": "Rocket"})
        assert notification_text(event) == "You were added to team “Rocket”."
    with override("ru"):
        assert notification_text(event) == "Вас добавили в команду «Rocket»."


def test_same_template_handles_both_events_and_escapes_data() -> None:
    user = make_user()
    team = create_notification(user, "team_added", {"team_name": "<b>100%</b>"})
    transfer = create_notification(user, "minecraft_account_transferred")
    assert transfer.payload is None
    template = Template("{{ text }}")
    with override("ru"):
        assert template.render(Context({"text": notification_text(team)})) == (
            "Вас добавили в команду «&lt;b&gt;100%&lt;/b&gt;»."
        )
        assert template.render(Context({"text": notification_text(transfer)})) == (
            "Ваш Minecraft-аккаунт отвязан, поскольку другой игрок подтвердил, что владеет им."
        )


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("unknown", None),
        ("team_added", None),
        ("team_added", {"team_name": None}),
        ("minecraft_account_transferred", {"nickname": "Player"}),
    ],
)
def test_invalid_event_is_not_saved(kind: str, payload: dict | None) -> None:
    with pytest.raises(ValueError):
        create_notification(make_user(), kind, payload)
    assert not Notification.objects.exists()


def test_roster_messages_resolve_names_and_roles_at_display_time() -> None:
    player = make_user(display_name="Sky")
    event = create_notification(
        make_user(),
        "team_member_role",
        {"team_name": "Rocket", "player_id": player.pk, "role": "pit_stopper"},
    )
    assert "Sky" in notification_text(event) and "питстопер" in notification_text(event)
    player.is_anonymized = True
    player.display_name = None
    player.save()
    assert "Sky" not in notification_text(event)
    with override("en"):
        assert "Anonymous player" in notification_text(event)
        assert "pit stopper" in notification_text(event)
    with pytest.raises(ValueError):
        create_notification(make_user(), "team_role", {"team_name": "Rocket", "role": "admin"})


def test_team_event_limit_and_deduplication() -> None:
    player = make_user(notify_channel="dm")
    other = make_user()
    payload = {"team_name": "Rocket"}
    with patch("accounts.services.async_task") as task:
        for i in range(11):
            notify_team_event(player, f"kick:{i}", "team_kicked", payload)
            notify_team_event(player, f"kick:{i}", "team_kicked", payload)
        assert task.call_count == player.notifications.count() == 10
        notify_team_event(other, "kick:0", "team_kicked", payload)
        assert other.notifications.get().event_key == "kick:0"
        player.notifications.update(created_at=now_ts() - 60)
        notify_team_event(player, "kick:0", "team_kicked", payload)
        assert task.call_count == 10
        notify_team_event(player, "kick:11", "team_kicked", payload)
        assert task.call_count == 11
        with pytest.raises(IntegrityError), transaction.atomic():
            player.notifications.create(kind="team_kicked", event_key="kick:0")
