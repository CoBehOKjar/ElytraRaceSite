import csv
from codecs import BOM_UTF8
from io import StringIO

import pytest
from django.test import Client
from django.urls import reverse

from scores.services import store_result
from seasons.models import Race
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def csv_url(race: Race) -> str:
    return reverse("race_results_csv", args=[race.season_id, race.pk])


def test_csv_only_for_visible_race_in_requested_season(client: Client) -> None:
    race = make_race(make_season())
    url = csv_url(race)
    wrong = reverse("race_results_csv", args=[make_season().pk, race.pk])
    assert client.get(wrong).status_code == 404
    assert client.post(url).status_code == 405
    race.archived_at = 1
    race.save()
    assert client.get(url).status_code == 404
    race.archived_at = None
    race.save()
    race.season.archived_at = 1
    race.season.save()
    assert client.get(url).status_code == 404


def test_public_csv_matches_standings_and_snapshot(client: Client) -> None:
    race = make_race(make_season(), status=Race.Status.FINISHED)
    race.season.points_rules.create(place=1, points=25)
    team = make_team(race.season, name='Кометы; "Север"', color="orange")
    racer = make_account(nickname="Pilot")
    make_membership(team, account=racer)
    actor = make_user(role="organizer", display_name="PrivateAuthor")
    page = reverse("race_detail", args=[race.season_id, race.pk])
    url = csv_url(race)
    html = client.get(page).text
    assert f'href="{url}" download' in html and "Скачать" in html
    assert 'popovertarget="csv-menu"' in html and ">CSV</span>" in html
    assert "data-copy-csv" in html and "Копировать" in html
    fragment = client.get(page, {"results_version": "old"}, HTTP_HX_REQUEST="true").text
    assert "data-copy-csv" in fragment and url in fragment
    headers = ["Место", "Игрок", "Очки", "Время", "Штраф"]
    assert client.get(url).content == BOM_UTF8 + (";".join(headers) + "\r\n").encode()
    outsider = make_account(nickname=None)
    store_result(race=race, account=outsider, actor=actor, time_ticks=1)
    store_result(race=race, account=racer, actor=actor, time_ticks=1242, penalty_ticks=5)
    team.delete()
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == f'attachment; filename="race-{race.pk}-results.csv"'
    assert response.content.startswith(BOM_UTF8)
    rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert rows == [
        headers,
        ["1", 'Pilot (Кометы; "Север", #F9801D)', "25", "01:02:100", "00:00:250"],
        ["999+", outsider.uuid, "0", "00:00:050", "00:00:000"],
    ]
    client.force_login(actor)
    assert client.get(url).content == response.content
    outsider.uuid = None
    outsider.save()
    assert "Анонимный игрок" in client.get(url).text


def test_csv_does_not_export_formulas(client: Client) -> None:
    race = make_race(make_season())
    actor = make_user(role="admin")
    store_result(race=race, account=make_account(nickname="=1+2"), actor=actor, time_ticks=10)
    assert ";'=1+2;" in client.get(csv_url(race)).text
