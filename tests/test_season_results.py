import pytest

from scores.services import (
    delete_result,
    recalculate_season_points,
    season_results,
    set_penalty,
    store_result,
)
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


def test_season_results_follow_score_changes() -> None:
    season = make_season()
    rule = season.points_rules.create(place=1, points=10)
    race = make_race(season, status=Race.Status.FINISHED)
    actor = make_user(role="organizer")
    team = make_team(season)
    fast = make_account(nickname="Fast")
    slow = make_account(nickname="Slow")
    make_membership(team, account=fast)
    make_membership(team, account=slow)
    assert season_results(season) == []

    leader = store_result(race=race, actor=actor, account=fast, time_ticks=10)
    other = store_result(race=race, actor=actor, account=slow, time_ticks=20)
    assert [(row.player, row.points) for row in season_results(season)] == [
        ("Fast", 10),
        ("Slow", 0),
    ]
    set_penalty(entry=leader, actor=actor, penalty_ticks=15)
    assert [(row.player, row.points) for row in season_results(season)] == [
        ("Slow", 10),
        ("Fast", 0),
    ]
    rule.points = 25
    rule.save()
    recalculate_season_points(season=season, actor=actor)
    assert season_results(season)[0].points == 25
    delete_result(race_id=race.pk, season_id=season.pk, entry_id=other.pk, actor=actor)
    assert [(row.player, row.points) for row in season_results(season)] == [("Fast", 25)]


def test_all_races_of_one_season_including_archived(django_assert_num_queries) -> None:
    actor = make_user(role="organizer")
    season = make_season()
    season.points_rules.create(place=1, points=10)
    season.points_rules.create(place=2, points=6)
    team = make_team(season)
    regular = make_account(nickname="Regular")
    once = make_account(nickname="Once")
    reserve = make_account(nickname="Reserve")
    zero = make_account(nickname="Zero")
    outsider = make_account(nickname="Away")
    for account in (regular, once, zero):
        make_membership(team, account=account)
    make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    first = make_race(season, status=Race.Status.FINISHED)
    for time, account in enumerate((once, regular, zero, reserve, outsider), start=1):
        store_result(race=first, actor=actor, account=account, time_ticks=time)
    first.archived_at = 1
    first.save()
    second = make_race(season, status=Race.Status.RUNNING)
    store_result(race=second, actor=actor, account=regular, time_ticks=5)
    store_result(race=second, actor=actor, account=reserve, time_ticks=7)
    store_result(race=second, actor=actor, account=outsider, time_ticks=1)

    other = make_season()
    other.points_rules.create(place=1, points=100)
    make_membership(make_team(other), account=once)
    unrelated = make_race(other)
    store_result(race=unrelated, actor=actor, account=once, time_ticks=1)
    store_result(race=unrelated, actor=actor, account=make_account(), time_ticks=2)

    with django_assert_num_queries(1):
        rows = season_results(season)
    assert [(row.place, row.player, row.points) for row in rows] == [
        (1, "Regular", 16),
        (2, "Once", 10),
        (3, "Away", 0),
        (4, "Zero", 0),
    ]


def test_ties_use_current_nickname_then_account_id() -> None:
    actor = make_user(role="organizer")
    season = make_season()
    season.points_rules.create(place=1, points=10)
    team = make_team(season)
    unknown = make_account(nickname=None)
    anonymous = make_account(nickname=None, uuid=None)
    first = make_account(nickname="old")
    second = make_account(nickname="ALPHA")
    last = make_account(nickname="Beta")
    for account in (first, second, last):
        make_membership(team, account=account)
    for account in (last, second, first, anonymous, unknown):
        store_result(race=make_race(season), actor=actor, account=account, time_ticks=1)
    first.nickname = "alpha"
    first.save()
    rows = season_results(season)
    assert [(r.place, r.account_id, r.player, r.points) for r in rows] == [
        (1, first.pk, "alpha", 10),
        (2, second.pk, "ALPHA", 10),
        (3, last.pk, "Beta", 10),
        (4, unknown.pk, unknown.uuid, 0),
        (5, anonymous.pk, "Анонимный игрок", 0),
    ]


def test_pit_stopper_needs_a_result_as_racer_to_join_standings() -> None:
    season = make_season()
    actor = make_user(role="organizer")
    account = make_account()
    member = make_membership(make_team(season), account=account, game_role=GameRole.PIT_STOPPER)
    store_result(race=make_race(season), actor=actor, account=account, time_ticks=10)
    member.game_role = GameRole.RACER
    member.save()
    assert season_results(season) == []

    race = make_race(season)
    result = store_result(race=race, actor=actor, account=account, time_ticks=20)
    member.game_role = GameRole.PIT_STOPPER
    member.save()
    assert [(row.account_id, row.points) for row in season_results(season)] == [(account.pk, 0)]

    delete_result(race_id=race.pk, season_id=season.pk, entry_id=result.pk, actor=actor)
    assert season_results(season) == []
