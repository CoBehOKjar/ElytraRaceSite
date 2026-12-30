from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from seasons.models import Race, Season
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db

DATA = {"name": "  Sprint  ", "starts_at": "2027-07-01T14:30:15", "laps": 4}


def create_url(season: Season) -> str:
    return reverse("staff:race_create", args=[season.pk])


def edit_url(race: Race) -> str:
    return reverse("staff:race_edit", args=[race.season_id, race.pk])


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_race_access(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    race = make_race(make_season())
    for url in (create_url(race.season), edit_url(race)):
        assert client.get(url).status_code == (403 if role else 302)
        assert client.post(url, DATA).status_code == (403 if role else 302)
    assert Race.objects.get().name == race.name
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_manage_races(client: Client, role: str) -> None:
    operator = make_user(role=role, timezone="Asia/Tokyo")
    client.force_login(operator)
    events = reverse("staff:events")
    season = make_season()
    url = create_url(season)
    assert url in client.get(events).content.decode()
    assert "Старт гонки (Asia/Tokyo)" in client.get(url).content.decode()
    page = client.post(url, {**DATA, "status": "finished"}, follow=True).content.decode()
    race = Race.objects.get()
    assert edit_url(race) in page and "14:30 (08:30 МСК)" in page
    assert (race.name, race.laps, race.status) == ("Sprint", 4, "building")
    assert race.difficulty == Race.Difficulty.MEDIUM
    assert race.starts_at == int(datetime(2027, 7, 1, 5, 30, 15, tzinfo=UTC).timestamp())
    log = AuditLog.objects.get()
    assert log.actor_user == operator and log.action == "create"
    assert log.object_type == "race" and log.object_id == race.pk
    assert log.before is None and log.after["starts_at"] == race.starts_at

    url = edit_url(race)
    assert DATA["starts_at"] in client.get(url).content.decode()
    assert client.post(url, DATA).status_code == 302
    assert AuditLog.objects.count() == 1

    Race.objects.update(status="finished", finished_at=123)
    User.objects.filter(pk=operator.pk).update(timezone="Europe/Moscow")
    data = {
        "name": "Final",
        "starts_at": "2027-07-02T15:00",
        "laps": 6,
        "zone": "Asia/Tokyo",
        "status": "running",
        "season": make_season().pk,
        "archived_at": 5,
    }
    assert client.post(url, data).status_code == 302
    race.refresh_from_db()
    assert (race.season, race.status, race.finished_at, race.archived_at) == (
        season,
        "finished",
        123,
        None,
    )
    assert (race.name, race.laps) == ("Final", 6)
    assert race.starts_at == int(datetime(2027, 7, 2, 6, tzinfo=UTC).timestamp())
    assert "2027-07-02T09:00:00" in client.get(url).content.decode()
    edit = AuditLog.objects.get(action="settings_change")
    assert edit.before["name"] == "Sprint" and edit.after["name"] == "Final"


def test_race_list_and_archives(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    season = make_season()
    late = make_race(season, starts_at=200)
    early = make_race(season, starts_at=100)
    hidden = make_race(season, archived_at=1)
    archived = make_season(archived_at=1)
    other = make_race(archived)
    page = client.get(reverse("staff:events")).content.decode()
    assert page.index(edit_url(early)) < page.index(edit_url(late))
    for url in [
        edit_url(hidden),
        create_url(archived),
        edit_url(other),
        reverse("staff:race_edit", args=[make_season().pk, early.pk]),
    ]:
        assert url not in page
        assert client.get(url).status_code == client.post(url, DATA).status_code == 404
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", " "),
        ("name", "x" * 101),
        ("difficulty", "unknown"),
        ("laps", 0),
        ("laps", "1.5"),
        ("starts_at", "2027-02-30T12:00"),
        ("starts_at", "2027-03-28T02:30"),
        ("starts_at", "2027-10-31T02:30"),
        ("starts_at", "2027-07-01T12:30Z"),
    ],
)
def test_invalid_race(client: Client, field: str, value: str | int) -> None:
    client.force_login(make_user(role="organizer", timezone="Europe/Berlin"))
    response = client.post(create_url(make_season()), {**DATA, field: value})
    assert field in response.context["form"].errors
    assert not Race.objects.exists() and not AuditLog.objects.exists()


def test_moscow_fallback_and_rollback(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    url = create_url(make_season())
    assert "Europe/Moscow" in client.get(url).content.decode()
    with (
        patch("seasons.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url, DATA)
    assert not Race.objects.exists()


def test_race_difficulty_and_badges(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    season = make_season()
    url = create_url(season)
    form = client.get(url)
    assert form.context["form"]["difficulty"].value() == "medium"
    assert 'class="difficulty-options"' in form.text
    assert form.text.count('type="radio" name="difficulty"') == 3
    assert "css/notification-settings.css" in form.text
    for level, label in Race.Difficulty.choices:
        assert f'race-difficulty--{level}">{label}</span>' in form.text
    assert client.post(url, {**DATA, "difficulty": "easy"}).status_code == 302
    race = Race.objects.get()
    assert race.difficulty == "easy"
    assert AuditLog.objects.get().after["difficulty"] == "easy"
    edit = edit_url(race)
    assert client.get(edit).context["form"]["difficulty"].value() == "easy"
    assert client.post(edit, {**DATA, "difficulty": "hardcore"}).status_code == 302
    log = AuditLog.objects.get(action="settings_change")
    assert log.before["difficulty"] == "easy" and log.after["difficulty"] == "hardcore"
    assert client.post(edit, DATA).status_code == 302
    race.refresh_from_db()
    assert race.difficulty == "hardcore"
    assert AuditLog.objects.count() == 2
    badge = 'race-difficulty--hardcore">Хардкор</span>'
    assert badge in client.get(reverse("staff:events")).text
    client.logout()
    for path in (
        reverse("season_detail", args=[season.pk]),
        reverse("race_detail", args=[season.pk, race.pk]),
    ):
        card = client.get(path).text.split('class="race-details"', 1)[1]
        assert card.index("<bdi>Sprint</bdi>") < card.index(badge) < card.index("<dl>")


def test_difficulty_database_constraint() -> None:
    race = make_race(make_season())
    assert race.difficulty == "medium"
    with pytest.raises(IntegrityError), transaction.atomic():
        Race.objects.filter(pk=race.pk).update(difficulty="unknown")
