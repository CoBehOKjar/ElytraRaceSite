from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import Client

from core.services import create_api_key
from scores.services import store_result
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

PATHS = (
    "/api/v1/seasons",
    "/api/v1/seasons/1/races",
    "/api/v1/seasons/1/teams",
    "/api/v1/seasons/1/participants",
    "/api/v1/races/1/results",
)


def api_client(*, read: bool) -> Client:
    call_command("createcachetable", verbosity=0)
    _, secret = create_api_key(
        actor=make_user(role="organizer"), name="Bot", can_read=read, can_write_scores=not read
    )
    return Client(HTTP_AUTHORIZATION=f"Bearer {secret}")


@pytest.fixture
def reader() -> Client:
    return api_client(read=True)


def test_all_lists_require_read_access(client: Client) -> None:
    writer = api_client(read=False)
    for path in PATHS:
        assert client.get(path).status_code == 401
        assert writer.get(path).status_code == 403


def test_unknown_parent_returns_404(reader: Client) -> None:
    for path in PATHS[1:]:
        assert reader.get(path).status_code == 404


def test_results_include_unknown_and_anonymized_players(reader: Client) -> None:
    race = make_race(make_season())
    actor = make_user(role="organizer")
    account = make_account(nickname=None)
    store_result(race=race, actor=actor, account=account, time_ticks=0)
    url = f"/api/v1/races/{race.pk}/results"
    expected = {
        "place": 1000,
        "uuid": account.uuid,
        "nickname": None,
        "team": None,
        "points": 0,
        "time_ticks": 0,
        "penalty_ticks": 0,
    }
    assert reader.get(url).json() == [expected]
    account.uuid = None
    account.save(update_fields=["uuid"])
    assert reader.get(url).json() == [{**expected, "uuid": None}]


def test_visible_seasons_and_races(reader: Client) -> None:
    season = make_season(status="running")
    hidden = make_season(archived_at=1)
    archived = make_race(season, archived_at=1)
    hidden_race = make_race(hidden)
    later = make_race(season, starts_at=200)
    first = make_race(season, starts_at=100, status="registration", laps=5)
    assert reader.get("/api/v1/seasons").json() == [
        {"id": season.pk, "name": season.name, "status": "running"}
    ]
    assert reader.get(f"/api/v1/seasons/{season.pk}/races").json() == [
        {"id": first.pk, "name": first.name, "starts_at": 100, "laps": 5, "status": "registration"},
        {"id": later.pk, "name": later.name, "starts_at": 200, "laps": 3, "status": "building"},
    ]
    for suffix in ("races", "teams", "participants"):
        assert reader.get(f"/api/v1/seasons/{hidden.pk}/{suffix}").status_code == 404
    for race in (archived, hidden_race):
        assert reader.get(f"/api/v1/races/{race.pk}/results").status_code == 404
    assert reader.get(f"/api/v1/races/{first.pk}/results").json() == []


def test_team_and_participant_lists_use_the_same_active_places(reader: Client) -> None:
    season = make_season()
    team = make_team(season, color="blue", access_mode="invite")
    make_membership(make_team(make_season()), account=make_account())
    make_membership(team, account=make_account(), rebind_deadline_at=100)
    make_membership(team, user=make_user(), game_role="pit_stopper", rebind_deadline_at=101)
    account = make_account(verified=True)
    make_membership(team, account=account, is_captain=True)
    info = {"id": team.pk, "name": team.name, "color": "blue", "color_hex": "#3C44AA"}
    captain = {"uuid": account.uuid, "nickname": account.nickname, "game_role": "racer"}
    waiting = {"uuid": None, "nickname": None, "game_role": "pit_stopper"}
    url = f"/api/v1/seasons/{season.pk}"
    with patch("api.services.now_ts", return_value=100):
        assert reader.get(f"{url}/teams").json() == [
            {
                **info,
                "access_mode": "invite",
                "members": [{**captain, "is_captain": True}, {**waiting, "is_captain": False}],
            }
        ]
        assert reader.get(f"{url}/participants").json() == [
            {**captain, "team": info, "verified": True},
            {**waiting, "team": info, "verified": False},
        ]


def test_results_use_snapshot_and_current_nickname_in_place_order(reader: Client) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=15)
    race = make_race(season, status="finished", finished_at=200)
    actor = make_user(role="organizer")
    team = make_team(season, name="Original", color="blue")
    info = {"id": team.pk, "name": team.name, "color": "blue", "color_hex": "#3C44AA"}
    account = make_account()
    make_membership(team, account=account)
    store_result(race=race, actor=actor, account=make_account(), time_ticks=1)
    store_result(race=race, actor=actor, account=account, time_ticks=200, penalty_ticks=4)
    team.name = "Changed"
    team.color = "lime"
    team.save()
    account.nickname = "Updated"
    account.save()
    url = f"/api/v1/races/{race.pk}/results"
    results = reader.get(url).json()
    assert [row["place"] for row in results] == [1, 1000]
    assert results[0] == {
        "place": 1,
        "uuid": account.uuid,
        "nickname": "Updated",
        "team": info,
        "points": 15,
        "time_ticks": 200,
        "penalty_ticks": 4,
    }
    team.delete()
    assert reader.get(url).json() == results
