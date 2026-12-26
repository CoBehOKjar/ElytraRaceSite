import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from seasons.admin import site
from seasons.models import Race, Season
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db

SEASON = {
    "name": "Winter",
    "max_teams": 16,
    "max_team_size": 5,
    "points-TOTAL_FORMS": 0,
    "points-INITIAL_FORMS": 0,
}


@pytest.fixture
def operator(client: Client) -> User:
    user = make_user(role=User.Role.ADMIN)
    client.force_login(user)
    return user


def test_admin_login_uses_site_login(client: Client) -> None:
    response = client.get("/admin/", follow=True)
    assert response.status_code == 200
    assert response.request["PATH_INFO"] == reverse("account_login")
    assert b'type="password"' not in response.content


@pytest.mark.parametrize("role", [User.Role.PLAYER, User.Role.HELPER, User.Role.ORGANIZER])
def test_admin_only(client: Client, role: str) -> None:
    client.force_login(make_user(role=role))
    assert client.get("/admin/", follow=True).status_code == 403
    assert client.post("/admin/seasons/season/add/", SEASON, follow=True).status_code == 403
    assert not Season.objects.exists()
    assert not AuditLog.objects.exists()


def test_technical_admin_has_no_models(client: Client, operator: User) -> None:
    page = client.get(reverse("admin:index"))
    assert page.status_code == 200
    assert page.context["app_list"] == []
    assert not site.is_registered(Season) and not site.is_registered(Race)
    assert client.get("/admin/socialaccount/socialapp/").status_code == 404


def test_retired_admin_routes_do_not_read_or_write_events(client: Client, operator: User) -> None:
    season = make_season()
    race = make_race(season)
    for event in (season, race):
        path = f"/admin/seasons/{event._meta.model_name}/"
        for suffix in (
            "",
            "add/",
            f"{event.pk}/change/",
            f"{event.pk}/delete/",
            f"{event.pk}/history/",
        ):
            assert client.get(path + suffix).status_code == 404
            assert (
                client.post(path + suffix, {"status": "running", "post": "yes"}).status_code == 404
            )
    assert Season.objects.get().status == "soon"
    assert Race.objects.get().status == "building"
    assert not AuditLog.objects.exists()


def test_event_management_through_site(client: Client, operator: User) -> None:
    events = reverse("staff:events")
    assert client.post(reverse("staff:season_create"), SEASON).url == events
    season = Season.objects.get()
    race_data = {"name": "Sky", "starts_at": "2027-01-02T13:15:30", "laps": 3}
    assert client.post(reverse("staff:race_create", args=[season.pk]), race_data).url == events
    race = season.races.get()
    for name, args, status in [
        ("season_status", [season.pk], "running"),
        ("race_status", [season.pk, race.pk], "registration"),
    ]:
        assert client.post(reverse(f"staff:{name}", args=args), {"status": status}).url == events
    season.refresh_from_db()
    race.refresh_from_db()
    assert (season.status, race.status) == ("running", "registration")
    assert list(
        AuditLog.objects.filter(actor_user=operator)
        .order_by("pk")
        .values_list("object_type", "action")
    ) == [
        ("season", "create"),
        ("race", "create"),
        ("season", "status_change"),
        ("race", "status_change"),
    ]


def test_audit_history_protected(client: Client, operator: User) -> None:
    client.post(reverse("staff:season_create"), SEASON)
    entry = AuditLog.objects.get()
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        AuditLog.objects.update(after={})
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        AuditLog.objects.all().delete()
    operator.delete()
    entry.refresh_from_db()
    assert entry.actor_user_id is None
