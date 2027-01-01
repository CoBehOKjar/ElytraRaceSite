import pytest
from django.test import Client
from django.urls import reverse

from seasons.services import season_teams
from teams.models import GameRole, TeamColor
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_season_navigation(client):
    index = reverse("season_list")
    assert index in client.get("/").text
    assert "Сезонов пока нет" in client.get(index).text
    season = make_season()
    archived = make_season(archived_at=123)
    page = client.get(index).text
    url = reverse("season_detail", args=[season.pk])
    assert url in page and season.name in page and archived.name not in page
    assert client.get(reverse("season_detail", args=[archived.pk])).status_code == 404
    assert "Команд пока нет" in client.get(url).text


def test_public_roster(client):
    season = make_season()
    team = make_team(season, name="<Orange>", color=TeamColor.ORANGE)
    make_membership(team, account=make_account(nickname="Mechanic"), game_role=GameRole.PIT_STOPPER)
    user = make_user()
    captain = make_account(user=user, nickname="Pilot", verified=True, verified_at=123)
    make_membership(team, user=user, account=captain, is_captain=True)
    make_membership(team, user=make_user())
    other = make_team(make_season(), name="OtherTeam")
    make_membership(other, account=make_account(nickname="Outsider"))
    html = client.get(reverse("season_detail", args=[season.pk])).text
    assert "&lt;Orange&gt;" in html and "#F9801D" in html
    assert 'class="btn btn--ghost btn--sm"' in html and 'class="team-color"' in html
    assert html.count('class="verified"') == 1
    assert 'aria-label="Подтверждён через Microsoft" title="Подтверждён через Microsoft"' in html
    assert (
        html.index('class="verified"')
        < html.index("Pilot")
        < html.index("Гонщик")
        < html.index("Капитан")
    )
    assert (
        html.index("Капитан") < html.index("●") < html.index("Mechanic") < html.index("Питстопер")
    )
    assert "Участник не зарегистрирован на сайте и добавлен вручную" in html
    assert "Ник недоступен" in html
    assert "OtherTeam" not in html and "Outsider" not in html
    assert captain.uuid not in html and user.username not in html


def test_racers_above_pit_stopper_captain(client: Client) -> None:
    team = make_team(make_season())
    make_membership(team, account=make_account(nickname="PitCrew"), game_role=GameRole.PIT_STOPPER)
    captain = make_user()
    make_membership(
        team,
        user=captain,
        account=make_account(user=captain, nickname="PitCaptain"),
        game_role=GameRole.PIT_STOPPER,
        is_captain=True,
    )
    make_membership(team, account=make_account(nickname="LateRacer"), joined_at=20)
    make_membership(team, account=make_account(nickname="EarlyRacer"), joined_at=10)
    url = reverse("season_detail", args=[team.season_id])
    for response in (
        client.get(url),
        client.get(url, {"teams_version": "old"}, HTTP_HX_REQUEST="true"),
    ):
        html = response.text
        assert html.index("EarlyRacer") < html.index("LateRacer") < html.index("PitCaptain")
        assert html.index("PitCaptain") < html.index("PitCrew")


def test_roster_queries(django_assert_num_queries):
    season = make_season()
    for _ in range(4):
        make_membership(make_team(season), account=make_account())
    with django_assert_num_queries(2):
        names = [
            m.account.nickname for team, _ in season_teams(season) for m in team.memberships.all()
        ]
    assert len(names) == 4


def test_public_race_switcher(client: Client) -> None:
    season = make_season()
    url = reverse("season_detail", args=[season.pk])
    assert "Гонок пока нет" in client.get(url).text
    late = make_race(season, name="Later", starts_at=1_704_240_000)
    first = make_race(season, name="<First>", starts_at=1_704_067_200, status="registration")
    hidden = make_race(season, name="Hidden", archived_at=123)
    other = make_race(make_season(), name="Outside")
    page = client.get(url).text
    assert "←" not in page and "data-back" in page
    assert page.index("&lt;First&gt;") < page.index("Later")
    assert "Hidden" not in page and "Outside" not in page
    first_url = reverse("race_detail", args=[season.pk, first.pk])
    second_url = reverse("race_detail", args=[season.pk, late.pk])
    assert first_url in page and second_url in page
    assert page.count('<details name="season-race"') == 2
    assert page.count("<summary ") == 2
    for link in (first_url, second_url):
        assert page.count(f'href="{link}"') == 1
        assert f'href="{link}"><span>Подробнее</span>' in page
    assert "01.01.2024" in page and "03:00" in page and "Запись" in page
    assert "Число кругов" in page and f"<dd>{first.laps}</dd>" in page
    html = client.get(first_url).text
    assert f'href="{first_url}" aria-current="page"' in html
    assert second_url in html and f'data-back href="{url}"' in html
    assert "01.01.2024" in html and "03:00" in html and "Запись" in html
    client.force_login(make_user(timezone="America/New_York"))
    preview = client.get(url).text
    assert "31.12.2023" in preview and "19:00 (03:00 МСК)" in preview
    local = client.get(first_url).text
    assert "31.12.2023" in local and "19:00 (03:00 МСК)" in local
    assert client.post(first_url).status_code == 405
    for race in (other, hidden):
        assert client.get(reverse("race_detail", args=[season.pk, race.pk])).status_code == 404
    season.archived_at = 123
    season.save()
    assert client.get(first_url).status_code == 404


def test_initial_race_preview(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("seasons.views.now_ts", lambda: 200)
    season = make_season(status="running")
    url = reverse("season_detail", args=[season.pk])
    make_race(season, starts_at=100, name="Old")
    current = make_race(season, starts_at=200, name="Current", status="running")
    make_race(season, starts_at=201, archived_at=1)
    make_race(season, starts_at=210, status="finished")
    later = make_race(season, starts_at=400, name="Later")
    upcoming = make_race(season, starts_at=300, name="Upcoming")

    def opened_names() -> list[str]:
        html = client.get(url).text
        return [
            part.split("<bdi>", 1)[1].split("</bdi>", 1)[0]
            for part in html.split('<details name="season-race" open>')[1:]
        ]

    assert opened_names() == ["Current"]
    current.status = "finished"
    current.save()
    assert opened_names() == ["Upcoming"]
    upcoming.status = "finished"
    upcoming.save()
    assert opened_names() == ["Later"]
    later.status = "finished"
    later.save()
    assert opened_names() == []


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer", "admin"])
def test_season_heading_and_capacity_order(client: Client, role: str | None) -> None:
    season = make_season(name="Sky <Cup>", max_teams=3, max_team_size=4)
    if role:
        client.force_login(make_user(role=role))
    html = client.get(reverse("season_detail", args=[season.pk])).text
    heading, rest = html.split('class="profile-heading">', 1)[1].split("</a>", 1)
    assert heading.endswith("Все сезоны</span>")
    assert "</div>" not in heading.split("</form>")[-1]
    assert "<bdi>Sky &lt;Cup&gt;</bdi>" in heading
    assert str(season.get_status_display()) in heading
    manages = role in ("organizer", "admin")
    assert ('class="season-badge"' in heading) != manages
    assert (f'popovertarget="status-season-{season.pk}"' in heading) == manages
    assert rest.index("standings-title") < rest.index("season-capacity") < rest.index("rosters")
    assert "Мест для новых команд</dt><dd>3</dd>" in rest
    assert "Свободных мест в сезоне</dt><dd>12</dd>" in rest


def test_capacity_updates_with_teams_and_limits(client: Client) -> None:
    season = make_season(max_teams=3, max_team_size=5)
    team = make_team(season)
    make_membership(team, account=make_account())
    make_membership(team, user=make_user())
    url = reverse("season_detail", args=[season.pk])
    page = client.get(url)
    assert page.context["remaining_places"] == 13
    season.role_limits.create(game_role=GameRole.RACER, max_per_team=1)
    season.role_limits.create(game_role=GameRole.PIT_STOPPER, max_per_team=1)
    headers = {"HTTP_HX_REQUEST": "true"}
    update = client.get(url, {"teams_version": page.context["teams_version"]}, **headers)
    # Два гонщика при лимите в одного не занимают свободное место питстопера.
    assert "Мест для новых команд</dt><dd>2</dd>" in update.text
    assert "Свободных мест в сезоне</dt><dd>5</dd>" in update.text
    version = update.context["teams_version"]
    assert client.get(url, {"teams_version": version}, **headers).status_code == 204
    make_membership(team, account=make_account(), game_role=GameRole.PIT_STOPPER)
    changed = client.get(url, {"teams_version": version}, **headers)
    assert "Свободных мест в сезоне</dt><dd>4</dd>" in changed.text
    season.role_limits.update(max_per_team=0)
    blocked = client.get(url)
    assert blocked.context["remaining_teams"] == blocked.context["remaining_places"] == 0


def test_overfilled_team_does_not_reduce_other_places(client: Client) -> None:
    season = make_season(max_teams=2, max_team_size=2)
    season.role_limits.create(game_role=GameRole.RACER, max_per_team=0)
    team = make_team(season)
    for _ in range(3):
        make_membership(team, account=make_account())
    make_membership(make_team(season), account=make_account(), game_role=GameRole.PIT_STOPPER)
    response = client.get(reverse("season_detail", args=[season.pk]))
    assert response.context["remaining_teams"] == 0
    assert response.context["remaining_places"] == 1


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer", "admin"])
def test_event_settings_shortcuts(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    season = make_season()
    make_race(season)
    race = make_race(season)
    args = [season.pk, race.pk]
    for page, target in [
        (reverse("season_list"), reverse("staff:events")),
        (
            reverse("season_detail", args=[season.pk]),
            reverse("staff:season_edit", args=[season.pk]),
        ),
        (reverse("race_detail", args=args), reverse("staff:race_edit", args=args)),
    ]:
        response = client.get(page)
        assert "no-store" in response["Cache-Control"]
        if role in ("organizer", "admin"):
            link = (
                f'class="btn btn--secondary event-settings" href="{target}"><span>Настройки</span>'
            )
            assert response.text.count(link) == 1
            assert client.get(target).status_code == 200
        else:
            assert "event-settings" not in response.text
            assert client.get(target).status_code == (403 if role else 302)
    season.archived_at = 1
    season.save()
    assert "event-settings" not in client.get(reverse("archive_season", args=[season.pk])).text
    assert "event-settings" not in client.get(reverse("archive_race", args=args)).text
