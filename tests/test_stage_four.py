"""Сквозная проверка двух гонок с ручным вводом и записью через API."""

import csv
from io import StringIO

import pytest
from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from core.models import AuditLog, IdempotencyKey
from core.time import now_ts
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)


def csv_rows(response: HttpResponse) -> list[list[str]]:
    assert response.status_code == 200
    return list(csv.reader(StringIO(response.content.decode("utf-8-sig")), delimiter=";"))


@pytest.mark.django_db
def test_stage_four() -> None:
    call_command("createcachetable", verbosity=0)
    staff = Client()
    staff.force_login(make_user(role="organizer"))
    admin = Client()
    admin.force_login(make_user(role="admin"))
    guest = Client()
    season = make_season(status="running")
    season.points_rules.create(place=1, points=25)
    season.points_rules.create(place=2, points=18)
    first = make_race(season, starts_at=now_ts() - 3600, status="finished")
    race = make_race(season, starts_at=now_ts() - 60, status="running")
    team = make_team(season, name="Соколы", color="blue")
    pilot = make_account(nickname="PilotOne")
    rival = make_account(nickname="PilotTwo")
    for account in (pilot, rival):
        make_membership(team, account=account)

    def manual(race_id: int, time: str) -> None:
        form = reverse("staff:race_result", args=[season.pk, race_id])
        assert staff.post(form, {"account": pilot.pk, "time_ticks": time}).status_code == 302

    manual(first.pk, "2:15")
    season_page = reverse("season_detail", args=[season.pk])
    race_page = reverse("race_detail", args=[season.pk, race.pk])
    version = guest.get(season_page).context["standings_version"]
    race_version = guest.get(race_page).context["results_version"]

    def poll(url: str, param: str, previous: str) -> str:
        response = guest.get(url, {param: previous}, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        assert '02:00<span class="milliseconds">:000</span>' in response.text
        return response.context[param]

    manual(race.pk, "0200")
    version = poll(season_page, "standings_version", version)
    race_version = poll(race_page, "results_version", race_version)
    team.name = "Новое имя"
    team.save(update_fields=["name"])

    def bot(permission: str) -> Client:
        response = admin.post(reverse("staff:api_keys"), {"name": permission, permission: "on"})
        return Client(HTTP_AUTHORIZATION=f"Bearer {response.context['secret']}")

    reader = bot("can_read")
    writer = bot("can_write_scores")
    url = f"/api/v1/races/{race.pk}/results"

    def finish(client: Client, ticks: int = 2100) -> HttpResponse:
        return client.post(
            url,
            {"uuid": rival.uuid, "time_ticks": ticks},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY="finish-2",
        )

    assert finish(reader).status_code == 403
    assert writer.get(url).status_code == 403
    response = finish(writer)
    assert response.status_code == 200 and response.json()["points"] == 25
    changes = AuditLog.objects.filter(action="score_change").count()
    assert finish(writer).content == response.content
    assert finish(writer, 2200).status_code == 409
    assert AuditLog.objects.filter(action="score_change").count() == changes
    assert IdempotencyKey.objects.count() == 1
    results = reader.get(url).json()
    assert [(r["nickname"], r["place"], r["points"]) for r in results] == [
        ("PilotTwo", 1, 25),
        ("PilotOne", 2, 18),
    ]
    assert all(r["team"]["name"] == "Соколы" for r in results)
    poll(season_page, "standings_version", version)
    poll(race_page, "results_version", race_version)
    race_csv = csv_rows(guest.get(reverse("race_results_csv", args=[season.pk, race.pk])))
    season_csv = csv_rows(guest.get(reverse("season_results_csv", args=[season.pk])))
    one = "PilotOne (Соколы, #3C44AA)"
    two = "PilotTwo (Соколы, #3C44AA)"
    assert race_csv[1:] == [
        ["1", two, "25", "01:45:000", "00:00:000"],
        ["2", one, "18", "02:00:000", "00:00:000"],
    ]
    assert season_csv[1:] == [
        ["1", one, "02:00:000", "43"],
        ["2", two, "01:45:000", "25"],
    ]
