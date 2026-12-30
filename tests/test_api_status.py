from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse
from rest_framework.exceptions import PermissionDenied

from accounts.models import User
from api.services import set_status
from core.models import ApiKey, AuditLog
from core.services import create_api_key, revoke_api_key
from seasons.models import Season
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin() -> User:
    call_command("createcachetable", verbosity=0)
    return make_user(role="admin")


def issue(admin: User, *, status: bool = True) -> tuple[ApiKey, Client]:
    key, secret = create_api_key(
        actor=admin,
        name="Bot",
        can_read=not status,
        can_write_scores=not status,
        can_change_status=status,
    )
    return key, Client(HTTP_AUTHORIZATION=f"Bearer {secret}")


@pytest.mark.parametrize("kind", ["season", "race"])
def test_status_permissions_and_audit(admin: User, kind: str) -> None:
    season = make_season()
    event = season if kind == "season" else make_race(season)
    url = reverse(f"api:{kind}_status", args=[event.pk])
    data = {"status": "running"}
    session = Client()
    session.force_login(admin)
    assert session.post(url, data, content_type="application/json").status_code == 401
    _, ordinary = issue(admin, status=False)
    assert ordinary.post(url, data, content_type="application/json").status_code == 403
    key, api = issue(admin)
    assert api.get("/api/v1").status_code == 403
    assert (
        api.post("/api/v1/races/1/results", data, content_type="application/json").status_code
        == 403
    )
    for invalid in [
        [],
        {},
        {"status": "soon" if kind == "race" else "building"},
        {"status": None},
        {**data, "name": "X"},
    ]:
        assert api.post(url, invalid, content_type="application/json").status_code == 400
    assert not AuditLog.objects.filter(action="status_change").exists()
    for _ in range(2):
        response = api.post(url, data, content_type="application/json")
        assert response.status_code == 200 and response.json() == {"id": event.pk, **data}
    log = AuditLog.objects.get(action="status_change")
    assert log.actor_user == admin and log.actor_api_key == key and log.created_at
    assert log.object_type == kind and log.object_id == event.pk
    assert log.before["status"] == event.status and log.after["status"] == "running"
    event.refresh_from_db()
    assert event.status == "running"
    assert api.post(url, {"status": "finished"}, content_type="application/json").status_code == 200
    event.refresh_from_db()
    assert event.status == "finished"
    if kind == "race":
        assert event.finished_at is not None


def test_status_rechecks_creator_and_key_in_transaction(admin: User) -> None:
    season = make_season()
    key, api = issue(admin)
    url = reverse("api:season_status", args=[season.pk])
    data = {"status": "running"}
    User.objects.filter(pk=admin.pk).update(role="organizer")
    assert api.post(url, data, content_type="application/json").status_code == 403
    with pytest.raises(PermissionDenied):
        set_status(actor=key, model=Season, event_id=season.pk, data=data)
    User.objects.filter(pk=admin.pk).update(role="admin", is_anonymized=True)
    assert api.post(url, data, content_type="application/json").status_code == 403
    ApiKey.objects.filter(pk=key.pk).update(created_by=None)
    assert api.post(url, data, content_type="application/json").status_code == 403
    assert not AuditLog.objects.filter(action="status_change").exists()


def test_manual_rotation_and_rollback(admin: User, client: Client) -> None:
    client.force_login(admin)
    old, api = issue(admin)
    season = make_season()
    url = reverse("api:season_status", args=[season.pk])
    data = {"status": "running"}
    page = reverse("staff:api_keys")
    response = client.post(page, {"name": "New", "can_change_status": "on"})
    secret = response.context["secret"]
    assert response.text.count(secret) == 1
    listing = client.get(page).text
    assert "Смена статусов" in listing and secret not in listing
    assert api.post(url, {"status": "soon"}, content_type="application/json").status_code == 200
    revoke_api_key(actor=admin, key_id=old.pk)
    assert api.post(url, data, content_type="application/json").status_code == 401
    with pytest.raises(PermissionDenied):
        set_status(actor=old, model=Season, event_id=season.pk, data=data)
    new = Client(HTTP_AUTHORIZATION=f"Bearer {secret}")
    with (
        patch("seasons.services.record_audit", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        new.post(url, data, content_type="application/json")
    season.refresh_from_db()
    assert season.status == Season.Status.SOON
    assert new.post(url, data, content_type="application/json").status_code == 200


def test_archive_excluded(admin: User) -> None:
    _, api = issue(admin)
    season = make_season(archived_at=1)
    race = make_race(season)
    archived = make_race(make_season(), archived_at=1)
    for path in [f"seasons/{season.pk}", f"races/{race.pk}", f"races/{archived.pk}"]:
        assert (
            api.post(
                f"/api/v1/{path}/status", {"status": "running"}, content_type="application/json"
            ).status_code
            == 404
        )
    assert not AuditLog.objects.filter(action="status_change").exists()
