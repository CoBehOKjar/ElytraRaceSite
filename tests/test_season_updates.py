import csv
from codecs import BOM_UTF8
from io import StringIO

import pytest
from django.test import Client
from django.urls import reverse

from scores.services import delete_result, store_result
from seasons.models import Race
from teams.models import TEAM_COLOR_HEX
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_season_poll_updates_independently_of_team_cards(client: Client) -> None:
    actor = make_user(role="organizer")
    season = make_season()
    season.points_rules.create(place=1, points=10)
    account = make_account(nickname="Pilot")
    make_membership(make_team(season), account=account)
    url = reverse("season_detail", args=[season.pk])
    page = client.get(url)
    assert 'hx-trigger="every 10s"' in page.text
    old = page.context["standings_version"]
    assert f'hx-get="{url}?standings_version={old}"' in page.text
    headers = {"HTTP_HX_REQUEST": "true"}
    store_result(race=make_race(make_season()), actor=actor, account=account, time_ticks=1)
    unchanged = client.get(url, {"standings_version": old}, **headers)
    assert unchanged.status_code == 204 and not unchanged.content

    for total, time in [(10, 40), (20, 30)]:
        entry = store_result(race=make_race(season), actor=actor, account=account, time_ticks=time)
        update = client.get(url, {"standings_version": old}, **headers)
        assert update.status_code == 200 and "no-store" in update["Cache-Control"]
        assert f"<b>{total}</b>" in update.text and 'class="season-results"' in update.text
        assert 'class="season-teams"' not in update.text and "<header" not in update.text
        assert "data-copy-csv" in update.text
        old = update.context["standings_version"]
        assert client.get(url, {"standings_version": old}, **headers).status_code == 204

    store_result(race=entry.race, actor=actor, account=account, time_ticks=25)
    updated = client.get(url, {"standings_version": old}, **headers)
    assert '00:01<span class="milliseconds">:250</span>' in updated.text
    assert updated.text.index("Сумма очков") < updated.text.index("Лучшее время")
    assert updated.text.index("<b>20</b>") < updated.text.index('<span class="milliseconds">')
    delete_result(race_id=entry.race_id, season_id=season.pk, entry_id=entry.pk, actor=actor)
    after = client.get(url, {"standings_version": updated.context["standings_version"]}, **headers)
    assert '00:02<span class="milliseconds">:000</span>' in after.text and "<b>10</b>" in after.text
    season.archived_at = 1
    season.save()
    assert client.get(url, {"standings_version": old}, **headers).status_code == 404


def test_public_season_csv_includes_hidden_places_and_each_team(client: Client) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=12)
    actor = make_user(role="admin")
    url = reverse("season_results_csv", args=[season.pk])
    header = ["Место", "Игрок", "Лучшее время", "Сумма очков"]
    assert client.get(url).content == BOM_UTF8 + (";".join(header) + "\r\n").encode()
    assert client.post(url).status_code == 405
    player = make_account(nickname="Pilot")
    member = make_membership(make_team(season, name='Лёд; "А"', color="orange"), account=player)
    first = make_race(season, status=Race.Status.FINISHED)
    store_result(race=first, actor=actor, account=player, time_ticks=25, penalty_ticks=50)
    for name in ("Zulu", "Beta", "Alpha"):
        store_result(race=first, actor=actor, account=make_account(nickname=name), time_ticks=40)
    first.archived_at = 1
    first.save()
    member.team = make_team(season, name="Север", color="blue")
    member.save()
    store_result(race=make_race(season), actor=actor, account=player, time_ticks=40)
    page = client.get(reverse("season_detail", args=[season.pk]))
    assert f'href="{url}" download' in page.text and "standings-toggle" in page.text
    response = client.get(url)
    assert (
        response["Content-Disposition"] == f'attachment; filename="season-{season.pk}-results.csv"'
    )
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert list(csv.reader(StringIO(response.content.decode("utf-8-sig")), delimiter=";")) == [
        header,
        ["1", f'Pilot (Лёд; "А", #F9801D) (Север, {TEAM_COLOR_HEX["blue"]})', "00:01:250", "24"],
        ["2", "Alpha", "00:02:000", "0"],
        ["3", "Beta", "00:02:000", "0"],
        ["4", "Zulu", "00:02:000", "0"],
    ]
    season.archived_at = 1
    season.save()
    assert client.get(url).status_code == 404
