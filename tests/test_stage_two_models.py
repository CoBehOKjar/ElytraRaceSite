import pytest
from django.db import IntegrityError, connection, transaction

from accounts.models import Notification
from core.time import now_ts
from teams.models import GameRole, Invite, RoleLimit
from tests.factories import make_season, make_team, make_user

pytestmark = pytest.mark.django_db


def test_role_limit_per_season_and_role() -> None:
    season = make_season()
    for role in GameRole:
        season.role_limits.create(game_role=role, max_per_team=2)
    make_season().role_limits.create(game_role=GameRole.RACER, max_per_team=1)

    with pytest.raises(IntegrityError), transaction.atomic():
        season.role_limits.create(game_role=GameRole.RACER, max_per_team=3)
    with pytest.raises(IntegrityError), transaction.atomic():
        season.role_limits.create(game_role="unknown", max_per_team=1)

    season.delete()
    assert RoleLimit.objects.count() == 1


def test_invite_unique_code_and_deletion() -> None:
    author = make_user()
    team = make_team(make_season())
    expires = now_ts() + 600
    invite = team.invites.create(code="abc", expires_at=expires, created_by=author)
    other = make_team(team.season)
    with pytest.raises(IntegrityError), transaction.atomic():
        other.invites.create(code="abc", expires_at=expires)

    author.delete()
    invite.refresh_from_db()
    assert invite.created_by_id is None
    assert invite.is_active and invite.expires_at == expires
    assert isinstance(invite.created_at, int)
    team.delete()
    assert not Invite.objects.filter(pk=invite.pk).exists()


def test_notification_storage_and_recipient_deletion() -> None:
    user = make_user()
    local = user.notifications.create(kind="local")
    local.refresh_from_db()
    assert local.discord_status is None and local.payload is None
    assert not local.is_read and isinstance(local.created_at, int)
    for status in ("pending", "sent", "failed"):
        event = user.notifications.create(kind="event", payload={"id": 1}, discord_status=status)
        event.refresh_from_db()
        assert event.payload == {"id": 1} and event.discord_status == status

    with pytest.raises(IntegrityError), transaction.atomic():
        user.notifications.update(discord_status="invalid")
    user.delete()
    assert not Notification.objects.exists()


def test_notification_inbox_index() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name FROM pragma_index_info('notification_inbox_idx') ORDER BY seqno"
        )
        assert cursor.fetchall() == [("user_id",), ("is_read",), ("created_at",)]


def test_database_checks_boolean_flags_and_json() -> None:
    make_team(make_season()).invites.create(code="abc", expires_at=now_ts() + 60)
    make_user().notifications.create(kind="event")
    with connection.cursor() as cursor:
        with pytest.raises(IntegrityError), transaction.atomic():
            cursor.execute("UPDATE teams_invite SET is_active = 2")
        with pytest.raises(IntegrityError), transaction.atomic():
            cursor.execute("UPDATE accounts_notification SET is_read = 2")
        with pytest.raises(IntegrityError), transaction.atomic():
            cursor.execute("UPDATE accounts_notification SET payload = 'invalid'")
