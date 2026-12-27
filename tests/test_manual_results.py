import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from core.time import now_ts
from scores.forms import RaceTimeField
from scores.services import store_result
from seasons.models import Race
from teams.models import GameRole
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def result_url(race: Race) -> str:
    return reverse("staff:race_result", args=[race.season_id, race.pk])


@pytest.mark.parametrize(
    ("value", "ticks"),
    [
        ("00:00:000", 0),
        ("00:00:001", 1),
        ("00:00:049", 1),
        ("00:00:050", 1),
        ("00:00:051", 2),
        ("00:59:999", 1200),
        ("02:15:075", 2702),
        ("2:15:075", 2702),
        ("2:15", 2700),
        ("25:04", 30080),
        ("00:01.000", 20),
        ("2.04,5", 2490),
        ("2,04.05", 2481),
        ("2504,5", 30090),
        ("2,04", 2480),
        ("2504", 30080),
        ("02045", 2490),
        ("250405", 30081),
        ("2504051", 30082),
        ("0:00", 0),
        ("01:00:00", 1200),
        ("0:00:5", 10),
        ("0:00:05", 1),
        ("0:00:01", 1),
        ("0:00:1", 2),
        ("5s", 100),
        ("5с", 100),
        ("14ms", 1),
        ("14мс", 1),
        ("430s", 8600),
        ("430с", 8600),
        ("0с", 0),
        ("60001мс", 1201),
        ("1250MS", 25),
        ("5999999мс", 120000),
    ],
)
def test_times_round_up_to_whole_ticks(value: str, ticks: int) -> None:
    assert RaceTimeField().clean(value) == ticks


@pytest.mark.parametrize(
    "value",
    [
        "-01:00:000",
        "00:-1:000",
        "00:00:-01",
        "00:60:000",
        "00:00:1000",
        "00:01..000",
        "abc",
        "204",
        "20:4",
        "2560",
        "125:01",
        "25040000",
        "-5s",
        "5.5s",
        "14м",
        "6000с",
        "6000000ms",
    ],
)
def test_invalid_race_time(value: str) -> None:
    with pytest.raises(ValidationError):
        RaceTimeField().clean(value)


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_manual_result_access(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    race = make_race(make_season())
    url = result_url(race)
    page = client.get(reverse("race_detail", args=[race.season_id, race.pk]))
    assert url not in page.text
    for response in (client.get(url), client.post(url, {})):
        assert response.status_code == (403 if role else 302)
    assert not race.scores.exists()


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_submit_result_and_penalty(client: Client, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    season = make_season()
    season.points_rules.create(place=1, points=25)
    race = make_race(season, status="finished")
    team = make_team(season)
    a, b = make_account(), make_account()
    for account in (a, b):
        make_membership(team, account=account)
    url = result_url(race)
    assert url in client.get(reverse("staff:events")).text
    assert url in client.get(reverse("race_detail", args=[season.pk, race.pk])).text
    page = client.get(url)
    assert "Внести результат" in page.text and "Штраф" in page.text
    assert "csrfmiddlewaretoken" in page.text

    data = {
        "account": a.pk,
        "time_ticks": "00:01:001",
        "penalty_ticks": "00:00:051",
        "place": 9,
        "points": 77,
    }
    response = client.post(url, data, follow=True)
    assert "Результат сохранён." in response.text
    first = race.scores.get()
    assert (first.time_ticks, first.penalty_ticks, first.place, first.points) == (21, 2, 1, 25)
    assert first.created_by_user == actor and first.roster.account == a
    assert AuditLog.objects.get().after["penalty_ticks"] == 2

    assert client.post(url, {"account": b.pk, "time_ticks": "00:01:100"}).status_code == 302
    first.refresh_from_db()
    assert (first.place, first.points) == (2, 0)
    assert (
        client.post(
            url, {"account": a.pk, "time_ticks": "00:01:050", "penalty_ticks": ""}
        ).status_code
        == 302
    )
    first.refresh_from_db()
    assert first.penalty_ticks == 2
    assert client.post(url, {"account": a.pk, "penalty_ticks": "00:00:000"}).status_code == 302
    first.refresh_from_db()
    assert (first.time_ticks, first.penalty_ticks, first.place, first.points) == (21, 0, 1, 25)
    assert race.scores.get(account=b).points == 0


def test_bad_input_never_freezes_roster(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season(), status="finished")
    account = make_account()
    make_membership(make_team(race.season), account=account)
    url = result_url(race)
    for data in (
        {},
        {"time_ticks": "-01:00:000"},
        {"penalty_ticks": "00:00:100"},
        {"time_ticks": "00:01:000", "penalty_ticks": "00:00:-01"},
        {"time_ticks": "01:00:"},
        {"account": make_account().pk, "time_ticks": "00:01:000"},
    ):
        response = client.post(url, {"account": account.pk, **data})
        assert response.status_code == 200 and response.context["form"].errors
    assert not race.roster.exists() and not race.scores.exists()
    assert not AuditLog.objects.exists()


def test_no_penalty_before_finish_and_no_archived_races(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season(), status="running")
    account = make_account()
    make_membership(make_team(race.season), account=account)
    url = result_url(race)
    assert 'name="penalty_ticks"' not in client.get(url).text
    data = {"account": account.pk, "time_ticks": "00:00:000"}
    response = client.post(url, {**data, "penalty_ticks": "00:00:001"})
    assert "только после завершения гонки" in response.text
    assert not race.scores.exists()
    assert client.post(url, data).status_code == 302
    assert race.scores.get().time_ticks == 0
    assert (
        client.get(reverse("staff:race_result", args=[make_season().pk, race.pk])).status_code
        == 404
    )
    race.archived_at = now_ts()
    race.save()
    assert client.post(url, data).status_code == 404
    assert client.get(url).status_code == 404


def test_picker_uses_frozen_roster_and_existing_results(client: Client) -> None:
    actor = make_user(role="organizer")
    client.force_login(actor)
    race = make_race(make_season())
    team = make_team(race.season)
    active = make_account(nickname="InitialPlayer")
    member = make_membership(team, account=active)
    expired = make_account(nickname="ExpiredPlayer")
    make_membership(team, account=expired, rebind_deadline_at=now_ts())
    url = result_url(race)
    page = client.get(url).text
    assert active.nickname in page and expired.nickname not in page
    outsider = make_account(nickname="Outsider")
    store_result(race=race, account=outsider, actor=actor, time_ticks=20)
    member.delete()
    late = make_account(nickname="LatePlayer")
    make_membership(team, account=late)
    page = client.get(url).text
    assert active.nickname in page and outsider.nickname in page and late.nickname not in page
    assert client.post(url, {"account": late.pk, "time_ticks": "00:01:000"}).context["form"].errors
    assert client.post(url, {"account": active.pk, "time_ticks": "00:01:000"}).status_code == 302
    assert race.scores.get(account=active).roster.account == active


def test_empty_race_and_csrf() -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season())
    url = result_url(race)
    page = client.get(url)
    assert "пока нет игроков" in page.text
    account = make_account()
    make_membership(make_team(race.season), account=account)
    data = {"account": account.pk, "time_ticks": "00:00:050"}
    assert client.post(url, data).status_code == 403
    assert not race.scores.exists()
    assert (
        client.post(url, data, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value).status_code
        == 302
    )


def test_short_times_in_both_fields(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season(), status="finished")
    account = make_account()
    make_membership(make_team(race.season), account=account)
    url = result_url(race)
    page = client.get(url)
    assert "js/race-time.js" in page.text and page.text.count("data-race-time") == 2
    data = {"account": account.pk, "time_ticks": "2504", "penalty_ticks": "0.00,05"}
    assert client.post(url, data).status_code == 302
    entry = race.scores.get()
    assert (entry.time_ticks, entry.penalty_ticks) == (30080, 1)
    assert client.post(url, {"account": account.pk, "penalty_ticks": "0:00"}).status_code == 302
    entry.refresh_from_db()
    assert (entry.time_ticks, entry.penalty_ticks) == (30080, 0)


def test_unit_suffixes_on_manual_result(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season(), status="finished")
    account = make_account()
    make_membership(make_team(race.season), account=account)
    data = {"account": account.pk, "time_ticks": "430с", "penalty_ticks": "14ms"}
    assert client.post(result_url(race), data).status_code == 302
    entry = race.scores.get()
    assert (entry.time_ticks, entry.penalty_ticks) == (8600, 1)


def test_result_picker_excludes_pit_stoppers_even_with_scores(client: Client) -> None:
    actor = make_user(role="organizer")
    client.force_login(actor)
    race = make_race(make_season(), status=Race.Status.FINISHED)
    team = make_team(race.season)
    racer = make_account(nickname="SkyRacer")
    reserve = make_account(nickname="PitCrew")
    pilot = make_membership(team, account=racer)
    pit = make_membership(team, account=reserve, game_role=GameRole.PIT_STOPPER)
    url = result_url(race)
    page = client.get(url).text
    assert racer.nickname in page and reserve.nickname not in page
    rejected = client.post(url, {"account": reserve.pk, "time_ticks": "5s"})
    assert "account" in rejected.context["form"].errors
    assert not race.roster.exists()

    result = store_result(race=race, account=reserve, actor=actor, time_ticks=50)
    pilot.game_role = GameRole.PIT_STOPPER
    pilot.save()
    pit.game_role = GameRole.RACER
    pit.save()
    page = client.get(url).text
    assert racer.nickname in page and reserve.nickname not in page
    rejected = client.post(url, {"account": reserve.pk, "penalty_ticks": "1s"})
    assert "account" in rejected.context["form"].errors
    result.refresh_from_db()
    assert result.penalty_ticks == 0
    assert client.post(url, {"account": racer.pk, "time_ticks": "5s"}).status_code == 302
