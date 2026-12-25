from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import connections
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from accounts.mojang import Profile
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Season
from teams.models import Team
from teams.services import swap_roles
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
def season() -> Season:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts() + 3600, status="registration")
    return season


def player_client(**kwargs: str) -> Client:
    user = make_user(**kwargs)
    make_account(user=user)
    client = Client()
    client.force_login(user)
    return client


def captain(team: Team) -> User:
    user = make_user()
    make_membership(team, user=user, account=make_account(user=user), is_captain=True)
    return user


def test_captain_uses_first_role_slot(season: Season) -> None:
    client = player_client(role="helper")
    url = reverse("team_create", args=[season.pk])
    data = {"name": "Ветер", "color": "red", "game_role": "pit_stopper"}
    client.get(url)
    limit = season.role_limits.create(game_role="pit_stopper", max_per_team=0)
    assert "«Питстопер». Лимит на команду — 0" in client.post(url, data).text
    assert not season.teams.exists() and not season.memberships.exists()
    assert not AuditLog.objects.exists()
    limit.max_per_team = 1
    limit.save()
    assert client.post(url, data).status_code == 302
    assert season.memberships.get(game_role="pit_stopper").is_captain


@pytest.mark.parametrize("mode", ["invite", "open"])
def test_join_counts_reserved_and_manual_seats(season: Season, mode: str) -> None:
    team = make_team(season, access_mode=mode)
    make_membership(team, user=make_user(), is_captain=True, rebind_deadline_at=now_ts() + 300)
    make_membership(team, account=make_account())
    season.role_limits.create(game_role="racer", max_per_team=2)
    make_season().role_limits.create(game_role="pit_stopper", max_per_team=0)
    client = player_client()
    url = reverse("team_join", args=[season.pk, team.pk])
    if mode == "invite":
        team.invites.create(code="test", expires_at=now_ts() + 3600)
        url += "?code=test"
    page = client.post(url, {"game_role": "racer"}).text
    assert "«Гонщик». Лимит на команду — 2" in page
    assert 'value="pit_stopper"' in page and team.memberships.count() == 2
    assert client.post(url, {"game_role": "pit_stopper"}).status_code == 302


def test_manual_retry_without_new_search(client: Client, season: Season) -> None:
    team = make_team(season, access_mode="manual")
    client.force_login(captain(team))
    url = reverse("team_add", args=[season.pk, team.pk])
    profile = Profile("a" * 32, "SkyPilot")
    with patch("accounts.mojang.by_nickname", return_value=profile) as lookup:
        token = client.post(url, {"nickname": profile.nickname}).context["token"]
        season.role_limits.create(game_role="racer", max_per_team=1)
        result = client.post(url, {"token": token, "game_role": "racer"})
        assert "«Гонщик». Лимит на команду — 1" in result.text
        assert result.context["token"] == token and profile.nickname in result.text
        assert not MinecraftAccount.objects.filter(uuid=profile.uuid).exists()
        assert client.post(url, {"token": token, "game_role": "pit_stopper"}).status_code == 302
        lookup.assert_called_once()
    assert team.memberships.get(game_role="pit_stopper").account.uuid == profile.uuid


@pytest.mark.parametrize("reduced", [False, True])
def test_swap_does_not_increase_usage(season: Season, reduced: bool) -> None:
    team = make_team(season)
    user = captain(team)
    racer = team.memberships.get()
    reserve = make_membership(team, account=make_account(), game_role="pit_stopper")
    season.max_team_size = 1 if reduced else 2
    season.save()
    for role in ("racer", "pit_stopper"):
        season.role_limits.create(game_role=role, max_per_team=0 if reduced else 1)
    swap_roles(
        season_id=season.pk, team_id=team.pk, user=user, racer=racer.pk, pit_stopper=reserve.pk
    )
    assert team.memberships.get(game_role="racer") == reserve
    assert team.memberships.get(game_role="pit_stopper") == racer


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("limit", "message"),
    [
        ("teams", "достигнут лимит команд"),
        ("size", "В команде нет свободных мест"),
        ("role", "«Гонщик». Лимит на команду — 2"),
    ],
)
def test_concurrent_last_slot(season: Season, limit: str, message: str) -> None:
    season.max_teams = 1
    if limit == "size":
        season.max_team_size = 2
    season.save()
    if limit == "teams":
        url = reverse("team_create", args=[season.pk])
    else:
        team = make_team(season)
        captain(team)
        url = reverse("team_join", args=[season.pk, team.pk])
        if limit == "role":
            season.role_limits.create(game_role="racer", max_per_team=2)
    clients = [player_client(), player_client()]
    start = Barrier(2, timeout=10)

    def submit(index: int) -> tuple[int, str]:
        try:
            data = {"game_role": "racer"}
            if limit == "teams":
                data.update(name=f"Team {index}", color=("blue", "red")[index])
            start.wait()
            response = clients[index].post(url, data)
            return response.status_code, response.text
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(submit, range(2)))
    assert [status for status, _ in results] == [200, 302]
    assert message in results[0][1]
    assert season.teams.get().memberships.count() == (1 if limit == "teams" else 2)
