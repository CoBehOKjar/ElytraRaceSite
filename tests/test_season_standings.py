import pytest
from django.test import Client
from django.urls import reverse

from scores.models import RaceRoster
from scores.services import StandingTeam, season_standings, store_result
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


def test_public_standings_between_caption_and_teams(client: Client) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=25)
    url = reverse("season_detail", args=[season.pk])
    empty = client.get(url).text
    assert "Результатов пока нет" in empty and "standings-toggle" not in empty
    actor = make_user(role="organizer")
    race = make_race(season)
    player = make_account(nickname="Pilot")
    make_membership(make_team(season, name="<Comets>", color="blue"), account=player)
    for account in (player, make_account(), make_account()):
        store_result(race=race, actor=actor, account=account, time_ticks=20)
    assert 'class="standings-toggle"' not in client.get(url).text
    unknown = make_account(nickname=None)
    store_result(race=race, actor=actor, account=unknown, time_ticks=10)
    html = client.get(url).text
    assert (
        html.index('class="season-caption"')
        < html.index('id="standings-title"')
        < html.index('class="season-teams"')
    )
    section = html.split('id="standings-title"', 1)[1].split("</section>", 1)[0]
    assert all(text in section for text in ("Результаты сезона", "Место", "Игрок", "Сумма очков"))
    assert section.index("Игрок") < section.index("Сумма очков") < section.index("Лучшее время")
    assert section.index("<b>25</b>") < section.index('00:01<span class="milliseconds">:000</span>')
    assert (
        section.count('00:01<span class="milliseconds">:000</span>') == 3
        and '00:00<span class="milliseconds">:500</span>' in section
    )
    assert section.count('class="result-place"') == 4 and "999+" not in section
    assert "<b>25</b>" in section and section.count("<b>0</b>") == 3
    assert "Pilot" in section and unknown.uuid in section and player.uuid not in section
    assert section.count('class="team-color"') == 1
    assert "&lt;Comets&gt;" in section and "<Comets>" not in section
    assert '<details class="standings-toggle" id="standings-toggle" hx-preserve>' in section
    assert 'class="btn btn--ghost btn--sm" aria-controls="season-standings"' in section
    assert "Развернуть" in section and "Свернуть" in section


def test_last_racer_finish_per_team_survives_disbanding(django_assert_num_queries) -> None:
    season = make_season()
    actor = make_user(role="organizer")
    player = make_account()
    team = make_team(season, name="Latest", color="blue")
    member = make_membership(team, account=player)
    latest = make_race(season, starts_at=200)
    store_result(race=latest, actor=actor, account=player, time_ticks=30)
    latest.archived_at = 1
    latest.save()
    team.name = "Earlier"
    team.color = "orange"
    team.save()
    store_result(race=make_race(season, starts_at=100), actor=actor, account=player, time_ticks=22)
    member.game_role = GameRole.PIT_STOPPER
    member.save()
    store_result(race=make_race(season, starts_at=300), actor=actor, account=player, time_ticks=20)
    original_id = team.pk
    team.delete()
    assert RaceRoster.objects.filter(team=None, original_team_id=original_id).count() == 3
    second = make_team(season, name="Second", color="red")
    make_membership(second, account=player)
    store_result(race=make_race(season, starts_at=400), actor=actor, account=player, time_ticks=5)
    second.delete()
    with django_assert_num_queries(2):
        [(result, teams)] = season_standings(season)
    assert result.account_id == player.pk
    assert teams == [
        StandingTeam("Latest", TEAM_COLOR_HEX["blue"]),
        StandingTeam("Second", TEAM_COLOR_HEX["red"]),
    ]


def test_legacy_snapshots_group_by_name_and_color() -> None:
    season = make_season()
    actor = make_user(role="organizer")
    player = make_account()
    team = make_team(season, name="Old", color="blue")
    make_membership(team, account=player)
    for color in ("blue", "blue", "red"):
        team.color = color
        team.save()
        store_result(race=make_race(season), actor=actor, account=player, time_ticks=20)
    team.delete()
    RaceRoster.objects.filter(account=player).update(original_team_id=None)
    [(_, teams)] = season_standings(season)
    assert teams == [
        StandingTeam("Old", TEAM_COLOR_HEX["blue"]),
        StandingTeam("Old", TEAM_COLOR_HEX["red"]),
    ]


def test_best_time_is_fastest_unpenalized_time_in_season(client: Client) -> None:
    season = make_season()
    actor = make_user(role="organizer")
    player = make_account()
    member = make_membership(make_team(season), account=player)
    fastest = make_race(season, status=Race.Status.FINISHED)
    store_result(race=fastest, actor=actor, account=player, time_ticks=1242, penalty_ticks=100)
    fastest.archived_at = 1
    fastest.save()
    store_result(race=make_race(season), actor=actor, account=player, time_ticks=1300)
    member.game_role = GameRole.PIT_STOPPER
    member.save()
    store_result(race=make_race(season), actor=actor, account=player, time_ticks=100)
    store_result(race=make_race(make_season()), actor=actor, account=player, time_ticks=5)

    [(row, _teams)] = season_standings(season)
    assert row.best_time_ticks == 1242
    assert (
        '01:02<span class="milliseconds">:100</span>'
        in client.get(reverse("season_detail", args=[season.pk])).text
    )
