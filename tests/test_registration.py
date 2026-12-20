import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.test import Client

from accounts.models import User
from core.time import now_ts
from seasons.models import Race, Season
from seasons.services import (
    nearest_race,
    registration_closed_reason,
    registration_notices,
    require_registration_open,
)
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db


def test_nearest_race_follows_start_times_and_manual_status() -> None:
    season = make_season(status="running")
    future = make_race(season, starts_at=300)
    make_race(season, starts_at=100, status="running")
    current = make_race(season, starts_at=200, status="registration")
    make_race(season, starts_at=250, archived_at=1)
    make_race(make_season(), starts_at=210)

    assert nearest_race(season, at=200) == current
    assert nearest_race(season, at=260) == current
    current.status = Race.Status.FINISHED
    current.save()
    assert nearest_race(season, at=260) == future


def test_before_first_start_and_after_last_finish() -> None:
    season = make_season(status="running")
    assert nearest_race(season, at=0) is None
    last = make_race(season, starts_at=200, status="finished")
    first = make_race(season, starts_at=100, status="finished")
    assert nearest_race(season, at=99) == first
    assert nearest_race(season, at=100) == last
    assert nearest_race(season, at=200) is None
    assert registration_closed_reason(season, make_user(), at=201)


@pytest.mark.parametrize("season_status", Season.Status.values)
@pytest.mark.parametrize("race_status", Race.Status.values)
def test_status_combinations(season_status: str, race_status: str) -> None:
    season = make_season(status=season_status)
    make_race(season, starts_at=101, status=race_status)
    reason = registration_closed_reason(season, make_user(), at=100)
    expected_open = season_status == "running" and race_status in {
        "building",
        "registration",
        "finished",
    }
    assert (reason is None) == expected_open


@pytest.mark.parametrize("role", [User.Role.HELPER, User.Role.ORGANIZER, User.Role.ADMIN])
def test_staff_bypass_registration_window(client: Client, role: str) -> None:
    user = make_user(role=role)
    client.force_login(user)
    season = make_season(status="finished")
    with transaction.atomic():
        require_registration_open(season.pk, user)
    season.status = Season.Status.RUNNING
    season.save()
    make_race(season, status="running", starts_at=now_ts())
    with transaction.atomic():
        require_registration_open(season.pk, user)
    assert "Запись закрыта" not in client.get("/").content.decode()


def test_write_guard_observes_status_changes() -> None:
    player = make_user()
    season = make_season(status="running")
    race = make_race(season, starts_at=now_ts(), status="building")
    with transaction.atomic():
        require_registration_open(season.pk, player)
    Race.objects.filter(pk=race.pk).update(status="running")
    with pytest.raises(PermissionDenied, match="идёт гонка"), transaction.atomic():
        require_registration_open(season.pk, player)
    Race.objects.filter(pk=race.pk).update(status="registration")
    Season.objects.filter(pk=season.pk).update(status="finished")
    with pytest.raises(PermissionDenied, match="Сезон"), transaction.atomic():
        require_registration_open(season.pk, player)


@pytest.mark.parametrize("signed_in", [False, True])
def test_home_explains_closed_registration(client: Client, signed_in: bool) -> None:
    if signed_in:
        client.force_login(make_user())
    make_season(name="Archived", archived_at=1)
    make_season(name="Empty <season>", status="running")
    make_race(make_season(name="Open", status="running"), starts_at=now_ts())
    make_race(make_season(name="Busy", status="running"), starts_at=now_ts(), status="running")
    html = client.get("/").content.decode()
    assert "Archived" not in html and ">Open<" not in html
    assert "Empty &lt;season&gt;" in html and "Нет текущих" in html
    assert "Busy" in html and "пока идёт гонка" in html


def test_notices_use_two_queries(django_assert_num_queries) -> None:
    for _ in range(3):
        make_race(make_season(status="running"), starts_at=100, status="running")
    with django_assert_num_queries(2):
        assert len(registration_notices(AnonymousUser(), at=100)) == 3
