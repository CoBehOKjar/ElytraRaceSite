import pytest
from django.test import Client
from django.urls import reverse

from scores.services import race_results, store_result
from seasons.models import Race
from teams.models import TEAM_COLOR_HEX, GameRole
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def race_url(race: Race) -> str:
    return reverse("race_detail", args=[race.season_id, race.pk])


def test_public_results_use_snapshot_and_current_names(
    client: Client, django_assert_num_queries
) -> None:
    race = make_race(make_season(), status=Race.Status.FINISHED)
    race.season.points_rules.create(place=1, points=25)
    team = make_team(race.season, name="<Comets>", color="blue")
    winner = make_account(nickname="Before")
    reserve = make_account(nickname="Reserve")
    make_membership(team, account=winner)
    make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    actor = make_user(role="organizer", display_name="PrivateAuthor")
    store_result(race=race, account=reserve, actor=actor, time_ticks=1300)
    store_result(race=race, account=winner, actor=actor, time_ticks=1242, penalty_ticks=5)
    store_result(race=race, account=make_account(nickname="GuestPilot"), actor=actor, time_ticks=1)
    store_result(race=race, account=make_account(nickname="OtherGuest"), actor=actor, time_ticks=2)
    team.delete()
    winner.nickname = "<NewPilot>"
    winner.save()
    with django_assert_num_queries(1):
        rows = race_results(race)
    assert [row.place for row in rows] == [1, 2, 1000, 1001]
    assert [row.points for row in rows] == [25, 0, 0, 0]

    response = client.get(race_url(race))
    assert response.status_code == 200
    html = response.text.split('id="results-title"', 1)[1]
    assert "Результаты гонки" in html
    assert all(title in html for title in ("Место", "Игрок", "Очки", "Время", "Штраф"))
    assert html.index("&lt;NewPilot&gt;") < html.index("Reserve") < html.index("GuestPilot")
    assert html.index("GuestPilot") < html.index("OtherGuest")
    assert "Before" not in html and "<NewPilot>" not in html
    assert "PrivateAuthor" not in html and winner.uuid not in html
    assert html.count('role="tooltip"') == 2
    assert html.count("&lt;Comets&gt;") == 2 and "<Comets>" not in html
    assert html.count('class="team-color"') == 2
    assert html.count(TEAM_COLOR_HEX["blue"]) == 2
    assert "<b>25</b>" in html and html.count("<b>0</b>") == 3
    assert (
        '01:02<span class="milliseconds">:100</span>' in html
        and '00:00<span class="milliseconds">:250</span>' in html
        and '00:00<span class="milliseconds">:000</span>' in html
    )
    assert html.count('class="outside-roster"') == 2 and html.count("999+") == 2


def test_pending_nickname_and_anonymized_account(client: Client) -> None:
    race = make_race(make_season())
    actor = make_user(role="organizer")
    account = make_account(nickname=None)
    store_result(race=race, account=account, actor=actor, time_ticks=0)
    uuid = account.uuid
    assert uuid in client.get(race_url(race)).text
    account.uuid = None
    account.save()
    html = client.get(race_url(race)).text
    assert "Анонимный игрок" in html and uuid not in html


def test_results_are_scoped_to_visible_race(client: Client) -> None:
    season = make_season()
    race = make_race(season)
    other = make_race(season)
    store_result(
        race=other,
        actor=make_user(role="admin"),
        account=make_account(nickname="HiddenPilot"),
        time_ticks=10,
    )
    html = client.get(race_url(race)).text
    assert "Результатов пока нет." in html and "HiddenPilot" not in html
    other.archived_at = 1
    other.save()
    assert client.get(race_url(other)).status_code == 404
    season.archived_at = 1
    season.save()
    assert client.get(race_url(race)).status_code == 404
