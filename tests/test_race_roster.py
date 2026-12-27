import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError

from accounts.models import MinecraftAccount, User
from core.models import ApiKey, AuditLog
from core.time import now_ts
from scores.models import ScoreEntry, ScoreSource
from scores.services import store_result
from seasons.models import Race
from teams.models import GameRole
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def organizer() -> User:
    return make_user(role=User.Role.ORGANIZER)


@pytest.fixture
def key() -> ApiKey:
    return ApiKey.objects.create(
        name="Server", prefix="prefix", key_hash="hash", can_read=False, can_write_scores=True
    )


def submit(race: Race, account: MinecraftAccount, actor: User | ApiKey) -> ScoreEntry:
    return store_result(race=race, account=account, actor=actor, time_ticks=20, place=1, points=5)


@pytest.mark.parametrize("source", list(ScoreSource))
def test_first_result_freezes_season_roster(
    source: ScoreSource, organizer: User, key: ApiKey
) -> None:
    season = make_season()
    race = make_race(season, starts_at=now_ts(), status="running")
    team = make_team(season)
    captain = make_user()
    account = make_account(user=captain)
    make_membership(team, user=captain, account=account, is_captain=True)
    reserve = make_account()
    make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    other = make_team(season)
    waiting = make_user()
    make_membership(other, user=waiting, is_captain=True, rebind_deadline_at=now_ts() + 600)
    make_membership(make_team(make_season()), user=captain, account=account)

    result = submit(race, account, key if source == ScoreSource.API else organizer)

    assert result.source == source
    assert race.roster.count() == 3
    assert result.roster == race.roster.get(account=account)
    assert result.roster.user == captain and result.roster.is_captain
    assert result.roster.game_role == GameRole.RACER
    assert result.roster.team == team
    assert result.roster.team_name == team.name and result.roster.team_color == team.color
    pit = race.roster.get(account=reserve)
    assert pit.user is None and not pit.is_captain and pit.game_role == GameRole.PIT_STOPPER
    assert race.roster.get(user=waiting).account is None
    assert set(race.roster.values_list("created_at", flat=True)) == {result.created_at}
    log = AuditLog.objects.get(action="score_change", object_id=result.pk)
    assert log.actor_api_key == (key if source == ScoreSource.API else None)
    assert log.actor_user == (organizer if source == ScoreSource.MANUAL else None)


def test_changes_only_affect_next_race(organizer: User, key: ApiKey) -> None:
    season = make_season()
    race = make_race(season, starts_at=now_ts(), status="running")
    team = make_team(season, name="First", color="red")
    user = make_user()
    captain = make_account(user=user)
    make_membership(team, user=user, account=captain, is_captain=True)
    reserve = make_account()
    member = make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    first = submit(race, captain, organizer)
    frozen = list(race.roster.order_by("pk").values())

    team.name = "Second"
    team.color = "blue"
    team.save()
    member.game_role = GameRole.RACER
    member.save()
    late = make_account()
    make_membership(team, account=late)
    assert submit(race, captain, key).pk == first.pk
    assert submit(race, reserve, key).roster.game_role == GameRole.PIT_STOPPER
    outsider = store_result(
        race=race, account=late, actor=organizer, time_ticks=25, place=1000, points=0
    )
    assert outsider.roster is None
    assert list(race.roster.order_by("pk").values()) == frozen

    next_race = make_race(season)
    current = submit(next_race, reserve, organizer).roster
    assert current.game_role == GameRole.RACER
    assert (current.team_name, current.team_color) == ("Second", "blue")
    assert next_race.roster.filter(account=late).exists()
    team.delete()
    first.refresh_from_db()
    assert first.roster.team_id is None
    assert (first.roster.team_name, first.roster.team_color) == ("First", "red")


def test_expired_captain_is_skipped_without_changing_team(
    organizer: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = now_ts()
    monkeypatch.setattr("scores.services.now_ts", lambda: at)
    race = make_race(make_season())
    team = make_team(race.season)
    captain = make_membership(team, user=make_user(), is_captain=True, rebind_deadline_at=at)
    make_membership(team, user=make_user(), account=make_account(), rebind_deadline_at=at - 1)
    account = make_account()
    make_membership(team, user=make_user(), account=account, rebind_deadline_at=at + 1)
    submit(race, account, organizer)
    assert race.roster.get().account == account
    assert not race.roster.get().is_captain
    assert team.memberships.count() == 3
    assert team.memberships.get(is_captain=True) == captain


def test_empty_snapshot_stays_empty(organizer: User) -> None:
    race = make_race(make_season())
    for i in range(2):
        account = make_account()
        if i:
            make_membership(make_team(race.season), account=account)
        result = store_result(
            race=race, account=account, actor=organizer, time_ticks=20 + i, place=1000 + i, points=0
        )
        assert result.roster is None
    assert not race.roster.exists()


def test_failed_first_result_rolls_back_snapshot(organizer: User) -> None:
    race = make_race(make_season())
    team = make_team(race.season)
    account = make_account()
    make_membership(team, account=account)
    with pytest.raises(IntegrityError, match="score_time_nonnegative"):
        store_result(race=race, account=account, actor=organizer, time_ticks=-1, place=1, points=5)
    assert not race.roster.exists() and not race.scores.exists()
    assert not AuditLog.objects.exists()
    team.name = "Retry"
    team.save()
    assert submit(race, account, organizer).roster.team_name == "Retry"


def test_rejected_writes_do_not_freeze_roster(key: ApiKey) -> None:
    race = make_race(make_season(), starts_at=now_ts() + 60)
    account = make_account()
    make_membership(make_team(race.season), account=account)
    earlier = make_race(race.season, starts_at=now_ts())
    with pytest.raises(PermissionDenied):
        submit(race, account, key)
    with pytest.raises(PermissionDenied):
        submit(race, account, make_user())
    assert not race.roster.exists()
    ApiKey.objects.filter(pk=key.pk).update(revoked_at=now_ts())
    with pytest.raises(PermissionDenied):
        submit(earlier, account, key)
    assert not earlier.roster.exists()


def test_outsider_first_still_freezes_members(key: ApiKey, organizer: User) -> None:
    race = make_race(make_season(), starts_at=now_ts(), status="running")
    team = make_team(race.season)
    account = make_account()
    member = make_membership(team, account=account)
    outsider = store_result(
        race=race, account=make_account(), actor=key, time_ticks=25, place=1000, points=0
    )
    assert outsider.roster is None
    frozen = race.roster.get(account=account)
    member.delete()
    assert submit(race, account, organizer).roster == frozen


def test_audit_error_rolls_back_both_writes(
    organizer: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    race = make_race(make_season())
    account = make_account()
    make_membership(make_team(race.season), account=account)

    def fail_audit(**kwargs: object) -> None:
        assert race.scores.get().roster == race.roster.get()
        raise IntegrityError("audit failure")

    monkeypatch.setattr(AuditLog.objects, "create", fail_audit)
    with pytest.raises(IntegrityError, match="audit failure"):
        submit(race, account, organizer)
    assert not race.roster.exists() and not race.scores.exists()
