from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from core.models import RulesVersion
from core.time import now_ts
from scores.services import store_result
from teams.models import Invite
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


class Metadata(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            values = dict(attrs)
            key = values.get("property") or values.get("name")
            if key and (key.startswith("og:") or key == "theme-color"):
                assert key not in self.tags
                self.tags[key] = values["content"]


def metadata(response: HttpResponse) -> dict[str, str]:
    assert response.status_code == 200
    parser = Metadata()
    parser.feed(response.text.split("</head>")[0])
    return parser.tags


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("/", "Какой то сайт"),
        ("/seasons/", "Сезоны"),
        ("/rules/", "Регламент"),
        ("/archive/", "Архив"),
    ],
)
def test_preview_keeps_site_name_separate(client: Client, url: str, title: str) -> None:
    tags = metadata(client.get(url))
    assert tags["og:site_name"] == "ElytraRace"
    assert tags["og:title"] == title


def test_overviews_select_upcoming_visible_start(client: Client) -> None:
    assert (
        metadata(client.get("/"))["og:description"]
        == "Для организации гонок на элитрах.\nВайбкод форева"
    )
    first = make_season(status="running", name="Первый")
    second = make_season(status="running", name="Второй")
    now = now_ts()
    make_race(make_season(status="running", archived_at=1), starts_at=now + 5)
    make_race(first, archived_at=1, starts_at=now + 10)
    make_race(first, status="finished", starts_at=now + 20)
    make_race(first, starts_at=now - 20)
    assert "Второй" in metadata(client.get("/"))["og:description"]
    make_race(first, starts_at=now + 80, name="Киев")
    make_race(second, starts_at=now + 150)
    page = metadata(client.get("/?code=secret", secure=True))
    assert page["og:url"] == "https://testserver/"
    assert page["og:image"] == "https://testserver/static/img/logos/site-logo-light.png"
    assert page["theme-color"] == "#83D72A"
    assert "Первый" in page["og:description"] and "Киев" in page["og:description"]
    assert page["og:description"].endswith("МСК\nВайбкод форева")
    seasons = metadata(client.get("/seasons/"))["og:description"]
    assert "Доступно сезонов - 2" in seasons and "Первый · Идёт" in seasons


def test_rules_and_private_pages(client: Client) -> None:
    admin = make_user(role="admin", display_name="PrivateAdmin")
    RulesVersion.objects.create(author=admin, body="SecretText", created_at=1704067200)
    rules = metadata(client.get("/rules/"))
    assert (
        rules["og:description"]
        == "Проблемы гонщиков, организаторов не волнуют.\nПоследнее изменение - 01.01.2024"
    )
    client.force_login(admin)
    assert metadata(client.get("/rules/")) == rules
    for url in ("/profile/", "/staff/", "/staff/api-keys/", "/rules/history/"):
        assert not metadata(client.get(url))


def test_season_race_results_and_archive(client: Client) -> None:
    season = make_season(name="Sky", status="running", max_teams=2, max_team_size=4)
    actor = make_user(role="organizer")
    race = make_race(
        season, name='Киев"><script>', status="registration", starts_at=now_ts() + 3600, laps=7
    )
    url = reverse("race_detail", args=[season.pk, race.pk])
    assert metadata(client.get(url))["og:image"].endswith("site-logo-light.png")
    race.track_image.save("track.webp", ContentFile(b"test track"))
    page = metadata(client.get(url))
    assert page["og:title"] == 'Киев"><script> · Запись'
    assert "Сложность - Средняя · Круги - 7" in page["og:description"]
    track = reverse("track_image", args=[race.pk])
    assert urlsplit(page["og:image"]).path == track
    assert client.get(track).status_code == 200
    team = make_team(season, name="PrivateTeam")
    season.points_rules.create(place=1, points=25)
    racers = [make_account(nickname=f"Pilot{i}") for i in range(4)]
    for account in racers:
        make_membership(team, account=account)
    race.status = "finished"
    race.save()
    for i, account in enumerate(racers):
        store_result(
            race=race, account=account, actor=actor, time_ticks=1440 + 10 * i, penalty_ticks=7
        )
    result = metadata(client.get(url))
    assert result["og:title"].startswith("Результаты · ")
    assert "1. Pilot0 - 01:12.350 · 25" in result["og:description"]
    assert "Pilot2" in result["og:description"] and "Pilot3" not in str(result)
    assert result["og:image"] == page["og:image"]
    current = metadata(client.get(reverse("season_detail", args=[season.pk])))
    assert "Команды - 1/2 · Свободные места - 4/8" in current["og:description"]
    assert "1. Pilot0 - 25" in current["og:description"]
    assert "Pilot3" not in str(current)
    season.role_limits.create(game_role="racer", max_per_team=2)
    season.role_limits.create(game_role="pit_stopper", max_per_team=1)
    limited = metadata(client.get(reverse("season_detail", args=[season.pk])))
    assert "Свободные места - 3/6" in limited["og:description"]
    season.archived_at = now_ts()
    season.save()
    assert client.get(url).status_code == 404 and client.get(track).status_code == 404
    assert "Сезоны - 1 · Гонки - 1" in metadata(client.get("/archive/"))["og:description"]
    archived = metadata(client.get(reverse("archive_season", args=[season.pk])))
    old = metadata(client.get(reverse("archive_race", args=[season.pk, race.pk])))
    for item in (archived, old):
        assert item["og:title"].startswith("Архив · ")
        assert "PrivateTeam" not in str(item) and "Pilot0" in str(item)
    assert urlsplit(old["og:image"]).path == reverse("archive_track_image", args=[race.pk])
    assert client.get(old["og:image"]).status_code == 200


def test_invitation_bot_requires_active_code_and_never_joins(client: Client) -> None:
    season = make_season(status="running", max_team_size=4)
    team = make_team(season, name="Wind", access_mode="invite", color="blue")
    make_membership(team, account=make_account(nickname="HiddenPlayer"))
    invite = Invite.objects.create(team=team, code="private-code", expires_at=now_ts() + 600)
    path = reverse("team_join", args=[season.pk, team.pk])
    url = f"{path}?code={invite.code}"
    bot = Client(
        HTTP_USER_AGENT="Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"
    )
    assert client.get(url).status_code == 302
    assert bot.post(url, {"game_role": "racer"}).status_code == 302
    response = bot.get(url)
    assert "no-store" in response["Cache-Control"]
    preview = metadata(response)
    assert preview["theme-color"] == "#3C44AA"
    assert preview["og:title"] == "Приглашение в команду «Wind»"
    assert (
        "Участники - 1/4" in preview["og:description"]
        and "Действует до" in preview["og:description"]
    )
    for forbidden in ("Свободные места", "HiddenPlayer", invite.code, "og:url", "<form"):
        assert forbidden not in response.text
    for invalid in (path, path + "?code=wrong"):
        assert bot.get(invalid).status_code == 404
    invite.is_active = False
    invite.save()
    assert bot.get(url).status_code == 404
    invite.is_active = True
    invite.expires_at = now_ts() - 1
    invite.save()
    assert bot.get(url).status_code == 404
    assert team.memberships.count() == 1
