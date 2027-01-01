import re
from pathlib import Path
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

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


@pytest.mark.parametrize("role", [None, "admin"])
def test_archive_navigation(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    url = reverse("archive")
    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    menus = response.text.split('<nav class="site-nav"')[1:]
    assert len(menus) == 2
    for menu in menus:
        links = menu.split("</nav>", 1)[0]
        assert links.index("Сезоны") < links.index("Архив") < links.index("Регламент")
        assert f'href="{url}" aria-current="page">Архив</a>' in links
    assert client.post(url).status_code == 405


@pytest.mark.parametrize("role", [None, "admin"])
def test_public_archive(client: Client, role: str | None, tmp_path: Path, settings) -> None:
    settings.MEDIA_ROOT = tmp_path
    (tmp_path / "track.webp").write_bytes(b"track")
    staff = make_user(role="admin")
    if role:
        client.force_login(staff)
    season = make_season(name="Sky <Cup>")
    race = make_race(season, name="HighPeak", track_image="track.webp")
    team = make_team(season, name="BlueTeam")
    pilot = make_account(nickname="FastPilot")
    make_membership(team, account=pilot)
    make_membership(team, account=make_account(nickname="HiddenReserve"), game_role="pit_stopper")
    store_result(race=race, account=pilot, actor=staff, time_ticks=22)
    earlier = make_race(season, archived_at=1, name="PreviousRace")
    season.archived_at = 2
    season.save()
    active = make_season(name="Summer")
    standalone = make_race(active, archived_at=3, name="SeparateRace", status="registration")
    other = make_race(active, name="CurrentRace", track_image="track.webp")
    args = [season.pk, race.pk]
    overview = reverse("archive_season", args=[season.pk])
    detail = reverse("archive_race", args=args)
    standalone_url = reverse("archive_race", args=[active.pk, standalone.pk])
    image = reverse("archive_track_image", args=[race.pk])
    index = client.get(reverse("archive")).text
    assert "Sky &lt;Cup&gt;" in index and overview in index
    assert standalone_url in index and "SeparateRace" in index
    assert "PreviousRace" not in index and "CurrentRace" not in index
    assert "SeparateRace" in client.get(standalone_url).text
    season_page = client.get(overview).text
    assert detail in season_page and "PreviousRace" in season_page
    assert reverse("archive_race", args=[season.pk, earlier.pk]) in season_page
    race_page = client.get(detail).text
    back = 'data-back href="/archive/"'
    assert back in season_page.split('class="profile-heading">', 1)[1].split("</div>", 1)[0]
    assert (
        race_page.index(back)
        < race_page.index(f'data-back href="{overview}"')
        < race_page.index('class="profile-card race-card"')
    )
    for html, csv in [
        (season_page, reverse("archive_season_csv", args=[season.pk])),
        (race_page, reverse("archive_race_csv", args=args)),
    ]:
        assert 'href="/archive/" aria-current="page"' in html
        assert html.count('data-back href="/archive/"') == 1
        assert "FastPilot" in html and "HighPeak" in html and image in html
        assert "HiddenReserve" not in html and "rosters" not in html
        assert "status-toggle" not in html and "result-actions" not in html
        assert "every 10s" not in html and csv in html
        download = client.get(csv)
        assert download["Content-Type"].startswith("text/csv")
        assert "FastPilot" in download.text and "HiddenReserve" not in download.text
        head = re.search(r"/minecraft/heads/[^']+/", html)
        assert head
        with patch("accounts.mojang.skin_url", return_value=None) as skin:
            assert client.get(head[0]).status_code == 204
            skin.assert_called_once_with(pilot.uuid)
    assert b"".join(client.get(image).streaming_content) == b"track"
    for path in [
        reverse("archive_season", args=[active.pk]),
        reverse("archive_season_csv", args=[active.pk]),
        reverse("archive_track_image", args=[other.pk]),
        reverse("season_detail", args=[season.pk]),
        reverse("race_detail", args=args),
        reverse("track_image", args=[race.pk]),
        reverse("race_results_csv", args=args),
    ]:
        assert client.get(path).status_code == 404
    for ids in [[active.pk, other.pk], [active.pk, race.pk], [season.pk, standalone.pk]]:
        for route in ["archive_race", "archive_race_csv"]:
            assert client.get(reverse(route, args=ids)).status_code == 404


def test_empty_archive(client: Client) -> None:
    make_race(make_season(status="finished"), status="finished")
    assert "В архиве пока ничего нет" in client.get(reverse("archive")).text
