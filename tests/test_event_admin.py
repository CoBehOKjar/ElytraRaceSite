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

SEASON = {"name": "Winter", "status": "soon", "max_teams": 16, "max_team_size": 5}
RACE = {"name": "Sky", "status": "building", "starts_at": "2027-01-02T13:15:30", "laps": 3}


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
def test_staff_only(client: Client, role: str) -> None:
    client.force_login(make_user(role=role))
    assert client.post("/admin/seasons/season/add/", SEASON, follow=True).status_code == 403
    assert not Season.objects.exists()
    assert not AuditLog.objects.exists()


def test_create_and_update_season(client: Client, operator: User) -> None:
    assert client.get("/admin/").status_code == 200
    assert client.get("/admin/socialaccount/socialapp/").status_code == 404
    assert client.get("/admin/seasons/season/add/").status_code == 200
    result = client.post("/admin/seasons/season/add/", {**SEASON, "require_verification": "on"})
    assert result.status_code == 302
    season = Season.objects.get()
    assert season.require_verification
    entry = AuditLog.objects.get()
    assert entry.actor_user == operator
    assert entry.object_type == "season" and entry.object_id == season.pk
    assert entry.action == "create" and entry.before is None
    assert entry.after["status"] == "soon"
    url = reverse("admin:seasons_season_change", args=[season.pk])
    assert b'name="require_verification"' not in client.get(url).content
    assert client.post(url, {**SEASON, "status": "running", "archived_at": 1}).status_code == 302
    season.refresh_from_db()
    assert season.status == "running" and season.require_verification
    assert season.archived_at is None
    change = AuditLog.objects.get(action="status_change")
    assert change.before == entry.after
    assert change.after["status"] == "running"


def test_race_status_and_moscow_start(client: Client, operator: User) -> None:
    data = {**RACE, "season": make_season().pk}
    assert client.post("/admin/seasons/race/add/", data).status_code == 302
    race = Race.objects.get()
    assert race.starts_at == int(datetime(2027, 1, 2, 10, 15, 30, tzinfo=UTC).timestamp())
    assert race.finished_at is None
    url = reverse("admin:seasons_race_change", args=[race.pk])
    assert b"2027-01-02T13:15:30" in client.get(url).content
    assert b"02.01.2027 13:15:30" in client.get("/admin/seasons/race/").content
    for status in ("registration", "running", "finished"):
        assert client.post(url, {**data, "status": status}).status_code == 302
        race.refresh_from_db()
        assert race.status == status
    change = AuditLog.objects.latest("pk")
    assert change.actor_user == operator and change.object_type == "race"
    assert change.before["status"] == "running"
    assert change.after["status"] == "finished"
    assert change.after["finished_at"] == race.finished_at
    assert isinstance(race.finished_at, int)
    with patch("seasons.services.now_ts", return_value=race.finished_at + 100):
        client.post(url, {**data, "status": "finished", "laps": 7})
    edit = AuditLog.objects.get(action="settings_change")
    assert edit.after["laps"] == 7
    assert edit.after["finished_at"] == race.finished_at
    client.post(url, data)
    race.refresh_from_db()
    assert race.finished_at is None


def test_delete_forbidden(client: Client, operator: User) -> None:
    season = make_season()
    race = make_race(season)
    for obj in (season, race):
        path = f"/admin/seasons/{obj._meta.model_name}/"
        assert client.post(f"{path}{obj.pk}/delete/", {"post": "yes"}).status_code == 403
        client.post(path, {"action": "delete_selected", "_selected_action": obj.pk, "post": "yes"})
        obj.refresh_from_db()


def test_audit_failure_rolls_back_changes(client: Client, operator: User) -> None:
    season = make_season()
    url = reverse("admin:seasons_season_change", args=[season.pk])
    with (
        patch("seasons.services.AuditLog.objects.create", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        client.post(url, {**SEASON, "status": "running"})
    season.refresh_from_db()
    assert season.status == "soon"
    assert not AuditLog.objects.exists()


def test_audit_history_protected(client: Client, operator: User) -> None:
    client.post("/admin/seasons/season/add/", SEASON)
    entry = AuditLog.objects.get()
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        AuditLog.objects.update(after={})
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        AuditLog.objects.all().delete()
    operator.delete()
    entry.refresh_from_db()
    assert entry.actor_user_id is None
    assert entry.after["name"] == SEASON["name"]
