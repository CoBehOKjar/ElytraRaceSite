from unittest.mock import patch

import pytest
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from scores.services import set_penalty, store_result
from seasons.models import Race, Season
from seasons.services import save_season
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


def edit_rules(season: Season, actor: User, points: dict[int, int]) -> None:
    save_season(
        actor=actor,
        season_id=season.pk,
        name="Updated",
        max_teams=season.max_teams,
        max_team_size=season.max_team_size,
        require_verification=season.require_verification,
        racer=None,
        pit_stopper=None,
        points=points,
    )


def test_settings_form_recalculates_all_races_of_one_season(
    client: Client, organizer: User
) -> None:
    season = make_season()
    other = make_season()
    account = make_account()
    for event in (season, other):
        event.points_rules.create(place=1, points=10)
        make_membership(make_team(event), account=account)
    races = [make_race(season, status=Race.Status.FINISHED), make_race(season)]
    author = make_user(role=User.Role.ADMIN)
    first, second, unrelated = [
        store_result(race=race, account=account, actor=author, time_ticks=20)
        for race in [*races, make_race(other)]
    ]
    set_penalty(entry=first, actor=author, penalty_ticks=5)
    races[0].archived_at = now_ts()
    races[0].save()

    client.force_login(organizer)
    response = client.post(
        reverse("staff:season_edit", args=[season.pk]),
        {
            "name": season.name,
            "max_teams": 16,
            "max_team_size": 4,
            "points-INITIAL_FORMS": 1,
            "points-TOTAL_FORMS": 1,
            "points-0-place": 1,
            "points-0-points": 30,
        },
    )
    assert response.status_code == 302
    for result in (first, second, unrelated):
        result.refresh_from_db()
        assert result.created_by_user == author
        assert (result.time_ticks, result.place) == (20, 1)
    assert first.penalty_ticks == 5
    assert (first.points, second.points, unrelated.points) == (30, 30, 10)
    changes = AuditLog.objects.filter(actor_user=organizer, action="score_change")
    assert set(changes.values_list("object_id", flat=True)) == {first.pk, second.pk}
    for change in changes:
        assert change.before["points"] == 10
        assert change.after == {**change.before, "points": 30}
    assert AuditLog.objects.get(action="settings_change").object_id == season.pk


def test_add_remove_and_clear_rules_preserve_places(organizer: User) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=25)
    race = make_race(season)
    team = make_team(season)
    winner, reserve, third, outsider = [make_account() for _ in range(4)]
    make_membership(team, account=winner)
    make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    make_membership(team, account=third)
    for ticks, account in enumerate((winner, reserve, third, outsider)):
        store_result(race=race, account=account, actor=organizer, time_ticks=ticks)

    def standings() -> list[tuple[int, int]]:
        return list(race.scores.order_by("place").values_list("place", "points"))

    assert standings() == [(1, 25), (2, 0), (3, 0), (1000, 0)]
    edit_rules(season, organizer, {2: 15, 3: 8, 1000: 1})
    assert standings() == [(1, 0), (2, 0), (3, 8), (1000, 0)]
    assert AuditLog.objects.filter(action="score_change").count() == 6
    edit_rules(season, organizer, {})
    assert standings() == [(1, 0), (2, 0), (3, 0), (1000, 0)]
    assert AuditLog.objects.filter(action="score_change").count() == 7


def test_other_settings_do_not_trigger_recalculation(organizer: User) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=10)
    with patch("scores.services.recalculate_season_points") as recalculate:
        edit_rules(season, organizer, {1: 10})
        recalculate.assert_not_called()


def test_season_audit_failure_rolls_back_rules_and_scores(organizer: User) -> None:
    season = make_season()
    account = make_account()
    make_membership(make_team(season), account=account)
    result = store_result(race=make_race(season), account=account, actor=organizer, time_ticks=20)

    def fail_audit(**kwargs: object) -> None:
        result.refresh_from_db()
        assert result.points == 10
        assert AuditLog.objects.filter(action="score_change").count() == 2
        raise IntegrityError("audit failure")

    with (
        patch("seasons.services.record_audit", side_effect=fail_audit),
        pytest.raises(IntegrityError, match="audit failure"),
    ):
        edit_rules(season, organizer, {1: 10})
    result.refresh_from_db()
    assert result.points == 0
    assert not season.points_rules.exists()
    assert AuditLog.objects.count() == 1
