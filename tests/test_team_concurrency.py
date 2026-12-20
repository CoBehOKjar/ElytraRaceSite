from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection, connections
from django.test import Client
from django.urls import reverse

from core.time import now_ts
from tests.factories import make_account, make_race, make_season, make_user


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("other_name", "other_color", "message"),
    [
        ("Ветер", "blue", "Это название команды уже занято."),
        ("ВЕТЕР", "blue", "Это название команды уже занято."),
        ("Искра", "orange", "Этот цвет команды уже занят."),
    ],
)
def test_concurrent_team_creation(other_name: str, other_color: str, message: str) -> None:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts(), status="registration")
    url = reverse("team_create", args=[season.pk])
    clients = []
    accounts = []
    for _ in range(2):
        user = make_user()
        accounts.append(make_account(user=user))
        client = Client()
        client.force_login(user)
        clients.append(client)

    start = Barrier(2, timeout=10)

    def submit(index: int, name: str, color: str) -> tuple[int, str]:
        synchronized = False

        def synchronize_writes(
            execute: Callable[..., object], sql: str, params: object, many: bool, context: dict
        ) -> object:
            nonlocal synchronized
            if not synchronized and sql == "BEGIN IMMEDIATE":
                synchronized = True
                start.wait()
            return execute(sql, params, many, context)

        try:
            with connection.execute_wrapper(synchronize_writes):
                response = clients[index].post(
                    url, {"name": name, "color": color, "game_role": "racer"}
                )
            assert synchronized
            return response.status_code, response.text
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, 0, "Ветер", "orange")
        second = pool.submit(submit, 1, other_name, other_color)
        results = [first.result(), second.result()]

    assert sorted(status for status, _ in results) == [200, 302]
    winner = next(i for i, (status, _) in enumerate(results) if status == 302)
    assert message in results[1 - winner][1]
    team = season.teams.get()
    member = season.memberships.get()
    assert member.team == team and member.is_captain
    assert member.account == accounts[winner] and member.user == accounts[winner].user
    assert (team.name, team.color) == [("Ветер", "orange"), (other_name, other_color)][winner]
