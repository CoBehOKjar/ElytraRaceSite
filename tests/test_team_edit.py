from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import connections
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from core.time import now_ts
from teams.models import Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def edit_url(team: Team) -> str:
    return reverse("team_edit", args=[team.season_id, team.pk])


def login_captain(client: Client, team: Team) -> None:
    user = make_user()
    make_membership(team, user=user, account=make_account(user=user), is_captain=True)
    client.force_login(user)


@pytest.fixture
def team(client: Client) -> Team:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts(), status="registration")
    team = make_team(season, name="Ветер", color="red", access_mode="invite")
    login_captain(client, team)
    return team


def test_edit_form(client: Client, team: Team) -> None:
    make_team(team.season, color="blue")
    detail = reverse("season_detail", args=[team.season_id])
    card = client.get(detail).text
    assert f'class="btn btn--primary btn--icon team-edit" href="{edit_url(team)}"' in card
    assert 'aria-label="Изменить название и цвет команды · Красный"' in card
    assert 'data-color="red"' in card
    assert card.count('class="btn btn--primary btn--icon team-edit"') == 1
    assert 'class="btn btn--primary btn--icon team-edit"' not in Client().get(detail).text
    page = client.get(edit_url(team)).text
    assert 'value="Ветер"' in page and 'maxlength="30"' in page
    assert page.count('name="color"') == 16
    assert 'value="red" required checked' in page
    assert 'value="blue" disabled' in page
    assert 'name="access_mode"' not in page and 'name="game_role"' not in page


@pytest.mark.parametrize(
    "changes", [{"name": "ВЕТЕР"}, {"color": "orange"}, {"name": "  Искра  ", "color": "blue"}]
)
def test_edit_details(client: Client, team: Team, changes: dict[str, str]) -> None:
    make_team(make_season(), name="Искра", color="blue")
    captain = team.memberships.get()
    response = client.post(
        edit_url(team), changes | {"access_mode": "manual", "game_role": "pit_stopper"}
    )
    assert response.url == reverse("season_detail", args=[team.season_id])
    team.refresh_from_db()
    assert team.name == changes.get("name", "Ветер").strip()
    assert team.color == changes.get("color", "red")
    assert team.access_mode == "invite"
    assert team.memberships.get(is_captain=True, game_role="racer") == captain
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize(
    ("name", "color", "message"),
    [
        ("  рАкЕТа  ", "blue", "Это название команды уже занято."),
        ("Новое", "lime", "Этот цвет команды уже занят."),
        ("   ", "blue", "Обязательное поле"),
        ("x" * 31, "blue", "30"),
        ("Новое", "gold", "списка"),
    ],
)
def test_conflict_keeps_both_values(
    client: Client, team: Team, name: str, color: str, message: str
) -> None:
    client.get(edit_url(team))
    make_team(team.season, name="Ракета", color="lime")
    response = client.post(edit_url(team), {"name": name, "color": color})
    assert response.status_code == 200 and message in response.text
    team.refresh_from_db()
    assert (team.name, team.color) == ("Ветер", "red")


def test_access_rechecked(client: Client, team: Team) -> None:
    url = edit_url(team)
    assert Client().post(url, {"name": "Guest"}).status_code == 302
    assert client.get(url).status_code == 200
    other = make_team(team.season)
    client.post(edit_url(other), {"name": "Foreign"})
    client.post(reverse("team_edit", args=[make_season().pk, team.pk]), {"name": "Wrong season"})
    team.memberships.update(is_captain=False)
    assert url not in client.get(reverse("season_detail", args=[team.season_id])).text
    assert "Только капитан" in client.post(url, {"name": "New"}, follow=True).text
    team.refresh_from_db()
    other.refresh_from_db()
    assert team.name == "Ветер" and other.name != "Foreign"


@pytest.mark.parametrize("closed", ["running", "finished", "archived", "no_races"])
def test_registration_closed(client: Client, team: Team, closed: str) -> None:
    url = edit_url(team)
    assert client.get(url).status_code == 200
    if closed == "running":
        team.season.races.update(status="running")
    elif closed == "no_races":
        team.season.races.update(archived_at=now_ts())
    elif closed == "finished":
        team.season.status = "finished"
        team.season.save()
    else:
        team.season.archived_at = now_ts()
        team.season.save()
    response = client.post(url, {"name": "Новое"})
    assert response.status_code == (404 if closed == "archived" else 302)
    team.refresh_from_db()
    assert team.name == "Ветер"


def test_staff_captain_and_audit(client: Client, team: Team) -> None:
    user = team.memberships.get().user
    user.role = "helper"
    user.save()
    team.season.races.update(status="running")
    url = edit_url(team)
    data = {"name": "Искра", "color": "green"}
    with (
        patch("teams.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url, data)
    team.refresh_from_db()
    assert (team.name, team.color) == ("Ветер", "red")
    for _ in range(2):
        assert client.post(url, data).status_code == 302
    log = AuditLog.objects.get(actor_user=user, object_type="team", object_id=team.pk)
    assert log.before == {"name": "Ветер", "color": "red"} and log.after == data


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("other", "message"),
    [
        ({"name": "РАКЕТА", "color": "orange"}, "Это название команды уже занято."),
        ({"name": "Искра", "color": "lime"}, "Этот цвет команды уже занят."),
    ],
)
def test_concurrent_edits(other: dict[str, str], message: str) -> None:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts(), status="registration")
    teams = [make_team(season, color=color) for color in ("blue", "red")]
    clients = [Client(), Client()]
    for client, team in zip(clients, teams, strict=True):
        login_captain(client, team)
    start = Barrier(2, timeout=10)

    def submit(index: int, data: dict[str, str]) -> tuple[int, str]:
        try:
            start.wait()
            response = clients[index].post(edit_url(teams[index]), data)
            return response.status_code, response.text
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, 0, {"name": "Ракета", "color": "lime"})
        second = pool.submit(submit, 1, other)
        results = [first.result(), second.result()]
    assert sorted(status for status, _ in results) == [200, 302]
    loser = next(i for i, (status, _) in enumerate(results) if status == 200)
    assert message in results[loser][1]
    unchanged = teams[loser]
    assert Team.objects.filter(pk=unchanged.pk, name=unchanged.name, color=unchanged.color).exists()
