import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError

from accounts.models import MinecraftAccount, User
from core.models import ApiKey, AuditLog
from core.time import now_ts
from scores.models import ScoreEntry
from scores.services import set_penalty, store_result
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
def race() -> Race:
    season = make_season()
    for place, points in [(1, 25), (2, 15), (4, 5)]:
        season.points_rules.create(place=place, points=points)
    return make_race(season, status=Race.Status.FINISHED)


def register(race: Race, *names: str | None) -> list[MinecraftAccount]:
    team = make_team(race.season)
    accounts = [make_account(nickname=name) for name in names]
    for account in accounts:
        make_membership(team, account=account)
    return accounts


def standings(race: Race) -> list[tuple[int, int, int]]:
    return list(race.scores.order_by("place").values_list("account_id", "place", "points"))


def test_results_use_season_rules_with_gaps_and_replacements(race: Race, organizer: User) -> None:
    a, b, c, d = register(race, "A", "B", "C", "D")
    make_season().points_rules.create(place=3, points=99)
    other = make_race(race.season)
    store_result(race=other, account=d, actor=organizer, time_ticks=10)
    for account, ticks in [(d, 40), (b, 20), (c, 30), (a, 0)]:
        store_result(race=race, account=account, actor=organizer, time_ticks=ticks)
    assert standings(race) == [(a.pk, 1, 25), (b.pk, 2, 15), (c.pk, 3, 0), (d.pk, 4, 5)]
    updated = store_result(race=race, account=a, actor=organizer, time_ticks=50)
    assert (updated.place, updated.points) == (4, 5)
    assert standings(race) == [(b.pk, 1, 25), (c.pk, 2, 15), (d.pk, 3, 0), (a.pk, 4, 5)]
    assert standings(other) == [(d.pk, 1, 25)]


def test_penalty_reorders_results_and_survives_replacement(race: Race, organizer: User) -> None:
    a, b = register(race, "A", "B")
    first = store_result(race=race, account=a, actor=organizer, time_ticks=20)
    second = store_result(race=race, account=b, actor=organizer, time_ticks=30)
    referee = make_user(role=User.Role.ADMIN)
    penalized = set_penalty(entry=first, actor=referee, penalty_ticks=11)
    assert (penalized.place, penalized.points) == (2, 15)
    assert standings(race) == [(b.pk, 1, 25), (a.pk, 2, 15)]
    second.refresh_from_db()
    assert second.created_by_user == organizer
    logs = AuditLog.objects.filter(actor_user=referee, action="score_change")
    assert logs.get(object_id=first.pk).after["penalty_ticks"] == 11
    promoted = logs.get(object_id=second.pk)
    assert promoted.before["points"] == 15 and promoted.after["points"] == 25
    replaced = store_result(race=race, account=a, actor=organizer, time_ticks=18)
    assert replaced.penalty_ticks == 11
    assert standings(race) == [(a.pk, 1, 25), (b.pk, 2, 15)]
    assert set_penalty(entry=first, actor=referee, penalty_ticks=0).time_ticks == 18


def test_tie_uses_total_then_casefolded_name_then_account_id(race: Race, organizer: User) -> None:
    missing, zulu, alpha, duplicate = register(race, None, "Zulu", "alpha", "ALPHA")
    for account in (missing, zulu, duplicate):
        store_result(race=race, account=account, actor=organizer, time_ticks=30)
    entry = store_result(race=race, account=alpha, actor=organizer, time_ticks=20)
    set_penalty(entry=entry, actor=organizer, penalty_ticks=10)
    assert standings(race) == [
        (alpha.pk, 1, 25),
        (duplicate.pk, 2, 15),
        (zulu.pk, 3, 0),
        (missing.pk, 4, 5),
    ]


def test_outsiders_rank_separately_even_with_points_rule(race: Race, organizer: User) -> None:
    race.season.points_rules.create(place=1000, points=100)
    (racer,) = register(race, "Racer")
    fast, slow = make_account(), make_account()
    for account, ticks in [(slow, 5), (racer, 50), (fast, 1)]:
        store_result(race=race, account=account, actor=organizer, time_ticks=ticks)
    assert standings(race) == [(racer.pk, 1, 25), (fast.pk, 1000, 0), (slow.pk, 1001, 0)]


def test_api_uses_frozen_pit_stopper_role(race: Race, organizer: User) -> None:
    race.status = Race.Status.RUNNING
    race.starts_at = now_ts()
    race.save()
    racer, reserve = register(race, "Racer", "Reserve")
    seat = reserve.memberships.get()
    seat.game_role = GameRole.PIT_STOPPER
    seat.save()
    store_result(race=race, account=racer, actor=organizer, time_ticks=30)
    seat.game_role = GameRole.RACER
    seat.save()
    key = ApiKey.objects.create(
        name="Server", prefix="abc", key_hash="hash", can_read=False, can_write_scores=True
    )
    entry = store_result(race=race, account=reserve, actor=key, time_ticks=10)
    assert (entry.place, entry.points) == (1, 0)
    assert standings(race) == [(reserve.pk, 1, 0), (racer.pk, 2, 15)]
    assert AuditLog.objects.filter(actor_api_key=key).count() == 2


def test_invalid_penalties_leave_results_unchanged(race: Race, organizer: User) -> None:
    (account,) = register(race, "Player")
    entry = store_result(race=race, account=account, actor=organizer, time_ticks=20)
    with pytest.raises(PermissionDenied):
        set_penalty(entry=entry, actor=make_user(role=User.Role.HELPER), penalty_ticks=3)
    with pytest.raises(ValidationError):
        set_penalty(entry=entry, actor=organizer, penalty_ticks=-1)
    race.status = Race.Status.RUNNING
    race.save()
    with pytest.raises(ValidationError):
        set_penalty(entry=entry, actor=organizer, penalty_ticks=3)
    entry.refresh_from_db()
    assert entry.penalty_ticks == 0 and AuditLog.objects.count() == 1


def test_failed_recalculation_rolls_back_all_changes(
    race: Race, organizer: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = register(race, "A", "B")
    entry = store_result(race=race, account=a, actor=organizer, time_ticks=10)
    store_result(race=race, account=b, actor=organizer, time_ticks=20)
    create = AuditLog.objects.create

    def fail_second_log(**kwargs: object) -> AuditLog:
        if kwargs["object_id"] == entry.pk:
            raise IntegrityError("audit failure")
        return create(**kwargs)

    monkeypatch.setattr(AuditLog.objects, "create", fail_second_log)
    with pytest.raises(IntegrityError, match="audit failure"):
        set_penalty(entry=entry, actor=organizer, penalty_ticks=15)
    assert standings(race) == [(a.pk, 1, 25), (b.pk, 2, 15)]
    assert ScoreEntry.objects.get(pk=entry.pk).penalty_ticks == 0
    assert AuditLog.objects.count() == 2
