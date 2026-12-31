from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError

from accounts.models import MinecraftAccount, Notification, User
from accounts.mojang import Profile
from accounts.services import (
    link_minecraft,
    notification_text,
    prepare_transfer,
    search_minecraft,
    transfer_minecraft,
)
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Season
from teams.models import Ban, Membership, Team
from teams.services import restore_memberships
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def manual_entry(account: MinecraftAccount, season: Season) -> Membership:
    team = make_team(season, access_mode="manual")
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    return make_membership(team, account=account, game_role="pit_stopper", joined_at=123)


def link(player: User, account: MinecraftAccount, *, replace_id: int | None = None) -> None:
    profile = Profile(account.uuid, account.nickname)
    with patch("accounts.mojang.by_nickname", return_value=profile):
        _, token, occupied = search_minecraft(player, profile.nickname, replace_id=replace_id)
    assert not occupied
    link_minecraft(player, token)


def test_seasons_resolved_independently() -> None:
    player = make_user()
    account = make_account()
    manual = manual_entry(account, make_season(status="running"))
    other = manual_entry(account, make_season(status="running"))
    captain = other.team.memberships.get(is_captain=True).user
    existing = make_membership(
        make_team(other.season),
        user=player,
        account=None,
        is_captain=True,
        joined_at=321,
        rebind_deadline_at=now_ts() + 600,
    )
    link(player, account)
    restore_memberships(player, account, at=now_ts())
    manual.refresh_from_db()
    existing.refresh_from_db()
    assert manual.user == player and manual.game_role == "pit_stopper" and manual.joined_at == 123
    assert existing.account == account and existing.is_captain and existing.joined_at == 321
    assert existing.game_role == "racer" and existing.rebind_deadline_at is None
    assert not Membership.objects.filter(pk=other.pk).exists()
    assert player.notifications.get().payload == {
        "team_name": manual.team.name,
        "team_id": manual.team_id,
        "season_id": manual.season_id,
    }
    message = notification_text(captain.notifications.get())
    assert other.team.name in message and account.nickname in message
    assert Notification.objects.count() == 2


def test_expired_seat_loses_priority() -> None:
    player = make_user()
    account = make_account()
    manual = manual_entry(account, make_season(status="running"))
    old = make_team(manual.season)
    make_membership(old, user=player, account=None, is_captain=True, rebind_deadline_at=now_ts())
    link(player, account)
    assert not Team.objects.filter(pk=old.pk).exists()
    assert player.memberships.get() == manual
    assert player.notifications.get().kind == "team_added"


def test_replacement_preserves_player_role() -> None:
    player = make_user()
    original = make_account(user=player)
    account = make_account()
    season = make_season(status="running")
    make_race(season, starts_at=now_ts() + 3600, status="registration")
    manual = manual_entry(account, season)
    seat = make_membership(make_team(season), account=original, user=player, is_captain=True)
    link(player, account, replace_id=original.pk)
    assert player.memberships.get() == seat
    assert player.memberships.get().account == account
    assert not Membership.objects.filter(pk=manual.pk).exists()
    assert not player.notifications.exists()


@pytest.mark.parametrize("captain", [True, False])
def test_same_team_keeps_original_seat(captain: bool) -> None:
    player = make_user()
    account = make_account()
    team = make_team(make_season(status="running"))
    leader = player if captain else make_user()
    if not captain:
        make_membership(team, user=leader, account=make_account(user=leader), is_captain=True)
    seat = make_membership(team, user=player, account=None, is_captain=captain, joined_at=341)
    manual = make_membership(team, account=account, game_role="pit_stopper")
    link(player, account)
    restore_memberships(player, account, at=now_ts())
    seat.refresh_from_db()
    assert seat.account == account and seat.game_role == "racer" and seat.joined_at == 341
    assert seat.is_captain == captain
    assert not Membership.objects.filter(pk=manual.pk).exists()
    assert Notification.objects.get().user == leader
    assert leader.notifications.get().kind == "manual_entry_removed"


@pytest.mark.parametrize("has_successor", [True, False])
def test_expired_captain_same_team(has_successor: bool) -> None:
    player = make_user()
    account = make_account()
    team = make_team(make_season(status="running"))
    make_membership(
        team, user=player, account=None, is_captain=True, rebind_deadline_at=now_ts() - 1
    )
    if has_successor:
        other = make_user()
        make_membership(team, user=other, account=make_account(user=other))
    manual = make_membership(team, account=account, game_role="pit_stopper")
    link(player, account)
    account.refresh_from_db()
    assert account.user == player
    if has_successor:
        assert team.memberships.get(is_captain=True).user == other
        assert player.memberships.get() == manual
        assert player.notifications.get().kind == "team_added"
    else:
        assert not Team.objects.filter(pk=team.pk).exists()
        assert not player.memberships.exists()
        assert not Notification.objects.exists()


@pytest.mark.parametrize(
    "history", [{"status": "finished"}, {"status": "running", "archived_at": 123}]
)
def test_history_unchanged(history: dict) -> None:
    account = make_account()
    manual = manual_entry(account, make_season(**history))
    link(make_user(), account)
    manual.refresh_from_db()
    assert manual.user_id is None and not Notification.objects.exists()


def test_verified_replacement_keeps_seat() -> None:
    player = make_user()
    original = make_account(user=player, verified=True)
    account = make_account()
    season = make_season(status="running", require_verification=True)
    make_race(season, status="registration", starts_at=now_ts() + 600)
    manual = manual_entry(account, season)
    seat = make_membership(make_team(season), account=original, user=player, is_captain=True)
    profile = Profile(account.uuid, account.nickname)
    with patch("accounts.mojang.by_nickname", return_value=profile):
        _, token, _occupied = search_minecraft(player, profile.nickname, replace_id=original.pk)
    transfer_minecraft(player, profile, prepare_transfer(player, token))
    seat.refresh_from_db()
    assert seat.account == account and seat.account.verified and seat.is_captain
    assert not Membership.objects.filter(pk=manual.pk).exists()
    assert Notification.objects.get().kind == "manual_entry_removed"


def test_immediate_verification_expiry_does_not_send_team_added() -> None:
    player = make_user()
    account = make_account()
    season = make_season(status="running", require_verification=True)
    make_race(season, status="registration", starts_at=now_ts() + 600)
    manual = manual_entry(account, season)
    link(player, account)
    assert not Membership.objects.filter(pk=manual.pk).exists()
    assert player.notifications.get().kind == "verification_removed"


def test_ban_rolls_back_all_seasons() -> None:
    player = make_user()
    account = make_account()
    manual = manual_entry(account, make_season(status="running"))
    existing = make_membership(make_team(manual.season), user=player, account=None, is_captain=True)
    banned = manual_entry(account, make_season(status="running"))
    Ban.objects.create(season=banned.season, user=player, expires_at=now_ts() + 600)
    with pytest.raises(ValidationError):
        link(player, account)
    existing.refresh_from_db()
    account.refresh_from_db()
    assert existing.account_id is None and account.user_id is None
    assert account.memberships.filter(user=None).count() == 2
    assert not Notification.objects.exists()


def test_notification_failure_rolls_back_deletion() -> None:
    player = make_user(role="helper")
    account = make_account()
    manual = manual_entry(account, make_season(status="running"))
    make_membership(make_team(manual.season), user=player, account=None, is_captain=True)
    with (
        patch("accounts.services.create_notification", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        link(player, account)
    manual.refresh_from_db()
    account.refresh_from_db()
    assert account.user_id is None and manual.user_id is None
    assert not AuditLog.objects.exists()
    link(player, account)
    assert AuditLog.objects.get(actor_user=player).object_id == manual.pk
