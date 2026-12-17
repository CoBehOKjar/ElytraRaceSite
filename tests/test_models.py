"""Ограничения моделей этапа 1 (задача 1.4) проверяются самой базой, а не Python."""

import re
import time
from collections.abc import Callable

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from accounts.models import MinecraftAccount, User
from core.time import now_ts
from seasons.models import Race
from teams.models import TEAM_COLOR_HEX, Membership, Team, TeamColor
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def assert_db_rejects(action: Callable[[], object]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        action()


# --- время ---


def test_now_ts_is_unix_seconds() -> None:
    assert abs(now_ts() - time.time()) < 2
    assert isinstance(now_ts(), int)


def test_created_at_defaults_to_now() -> None:
    before = now_ts()
    assert before <= make_user().created_at <= now_ts()
    assert before <= make_season().created_at <= now_ts()


# --- user ---


def test_user_defaults_and_unusable_password() -> None:
    user = make_user()
    assert user.role == User.Role.PLAYER
    assert user.notify_channel == User.NotifyChannel.SITE
    assert not user.is_anonymized
    assert not user.has_usable_password()


def test_user_has_no_datetime_last_login() -> None:
    assert "last_login" not in {f.name for f in User._meta.get_fields()}


def test_user_username_unique() -> None:
    make_user(username="dup")
    assert_db_rejects(lambda: make_user(username="dup"))


@pytest.mark.parametrize("field", ["role", "notify_channel"])
def test_user_enum_checked_in_db(field: str) -> None:
    user = make_user()
    assert_db_rejects(lambda: User.objects.filter(pk=user.pk).update(**{field: "bogus"}))


def test_only_admin_role_is_staff() -> None:
    assert make_user(role=User.Role.ADMIN).is_staff
    assert not make_user(role=User.Role.ORGANIZER).is_staff


# --- minecraft_account ---


def test_account_uuid_unique_but_many_nulls_allowed() -> None:
    make_account(uuid="a" * 32)
    assert_db_rejects(lambda: make_account(uuid="a" * 32))
    make_account(uuid=None)
    make_account(uuid=None)
    assert MinecraftAccount.objects.filter(uuid__isnull=True).count() == 2


def test_one_account_per_user() -> None:
    user = make_user()
    make_account(user=user)
    assert_db_rejects(lambda: make_account(user=user))


def test_account_may_have_no_owner() -> None:
    assert make_account().user is None


# --- season и race ---


@pytest.mark.parametrize("max_teams", [0, 17])
def test_season_max_teams_range(max_teams: int) -> None:
    assert_db_rejects(lambda: make_season(max_teams=max_teams))


def test_season_max_teams_bounds_accepted() -> None:
    make_season(max_teams=1)
    make_season(max_teams=16)


def test_season_max_team_size_positive() -> None:
    assert_db_rejects(lambda: make_season(max_team_size=0))


def test_season_status_checked() -> None:
    assert_db_rejects(lambda: make_season(status="bogus"))


def test_race_status_and_laps_checked() -> None:
    season = make_season()
    assert make_race(season).status == Race.Status.BUILDING
    assert_db_rejects(lambda: make_race(season, status="bogus"))
    assert_db_rejects(lambda: make_race(season, laps=0))


def test_race_season_starts_at_index_exists() -> None:
    from django.db import connection

    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, Race._meta.db_table)
    assert constraints["race_season_starts_at_idx"]["columns"] == ["season_id", "starts_at"]


def test_season_delete_cascades_to_races_and_teams() -> None:
    season = make_season()
    make_race(season)
    make_membership(make_team(season), user=make_user())
    season.delete()
    assert not Race.objects.exists()
    assert not Team.objects.exists()
    assert not Membership.objects.exists()


# --- team ---


def test_team_name_unique_in_season_case_insensitive() -> None:
    season = make_season()
    make_team(season, name="Rocket")
    assert_db_rejects(lambda: make_team(season, name="ROCKET"))
    # В другом сезоне то же название допустимо.
    make_team(make_season(), name="Rocket")


def test_team_color_unique_in_season() -> None:
    season = make_season()
    make_team(season, color="red")
    assert_db_rejects(lambda: make_team(season, color="red"))
    make_team(make_season(), color="red")


def test_team_name_max_length_in_db() -> None:
    season = make_season()
    make_team(season, name="x" * 30)
    assert_db_rejects(lambda: make_team(season, name="y" * 31))


def test_team_colors_are_minecraft_dye_colors() -> None:
    assert TeamColor.values == [
        "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
        "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
    ]  # fmt: skip


def test_every_team_color_has_hex() -> None:
    assert set(TEAM_COLOR_HEX) == set(TeamColor.values)
    assert all(re.fullmatch(r"#[0-9A-F]{6}", value) for value in TEAM_COLOR_HEX.values())


def test_all_sixteen_colors_fit_in_one_season() -> None:
    season = make_season()
    for color in TeamColor.values:
        make_team(season, color=color)
    assert season.teams.count() == 16


def test_text_colors_rejected_by_db() -> None:
    assert_db_rejects(lambda: make_team(make_season(), color="dark_blue"))


@pytest.mark.parametrize("field", ["color", "access_mode"])
def test_team_enum_checked_in_db(field: str) -> None:
    team = make_team(make_season())
    assert_db_rejects(lambda: Team.objects.filter(pk=team.pk).update(**{field: "bogus"}))


# --- membership ---


def test_membership_needs_user_or_account() -> None:
    team = make_team(make_season())
    assert_db_rejects(lambda: make_membership(team))
    make_membership(team, user=make_user())
    make_membership(team, account=make_account())


def test_one_team_per_user_in_season() -> None:
    season = make_season()
    user = make_user()
    make_membership(make_team(season), user=user)
    assert_db_rejects(lambda: make_membership(make_team(season), user=user))
    # В другом сезоне можно.
    make_membership(make_team(make_season()), user=user)


def test_one_team_per_account_in_season() -> None:
    season = make_season()
    account = make_account()
    make_membership(make_team(season), account=account)
    assert_db_rejects(lambda: make_membership(make_team(season), account=account))


def test_many_unregistered_or_unbound_rows_allowed() -> None:
    """Частичные индексы не мешают нескольким строкам с NULL в user или account."""
    team = make_team(make_season())
    make_membership(team, account=make_account())
    make_membership(team, account=make_account())
    make_membership(team, user=make_user())
    make_membership(team, user=make_user())
    assert team.memberships.count() == 4


def test_one_captain_per_team() -> None:
    season = make_season()
    team = make_team(season)
    make_membership(team, user=make_user(), is_captain=True)
    assert_db_rejects(lambda: make_membership(team, user=make_user(), is_captain=True))
    make_membership(team, user=make_user(), is_captain=False)
    make_membership(make_team(season), user=make_user(), is_captain=True)


def test_membership_game_role_checked() -> None:
    team = make_team(make_season())
    assert_db_rejects(lambda: make_membership(team, user=make_user(), game_role="bogus"))


def test_team_delete_cascades_to_memberships() -> None:
    team = make_team(make_season())
    make_membership(team, user=make_user())
    team.delete()
    assert not Membership.objects.exists()


def test_user_with_membership_cannot_be_deleted() -> None:
    """Игроки не удаляются, а обезличиваются: строки состава защищены."""
    user = make_user()
    make_membership(make_team(make_season()), user=user)
    with pytest.raises(ProtectedError):
        user.delete()
