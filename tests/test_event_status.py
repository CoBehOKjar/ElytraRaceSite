from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from seasons.services import change_event_status, require_registration_open
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db


def test_status_change_updates_registration_immediately() -> None:
    organizer = make_user(role="organizer")
    player = make_user()
    season = make_season()
    race = make_race(season, starts_at=now_ts(), status="registration")
    make_race(season, starts_at=now_ts() + 3600)

    with pytest.raises(PermissionDenied), transaction.atomic():
        require_registration_open(season.pk, player)
    change_event_status(actor=organizer, season_id=season.pk, status="running")
    with transaction.atomic():
        require_registration_open(season.pk, player)
    change_event_status(actor=organizer, season_id=season.pk, race_id=race.pk, status="running")
    with pytest.raises(PermissionDenied), transaction.atomic():
        require_registration_open(season.pk, player)
    change_event_status(actor=organizer, season_id=season.pk, race_id=race.pk, status="finished")
    with transaction.atomic():
        require_registration_open(season.pk, player)
    change_event_status(actor=organizer, season_id=season.pk, status="finished")
    with pytest.raises(PermissionDenied), transaction.atomic():
        require_registration_open(season.pk, player)


def test_status_change_checks_current_role_and_status() -> None:
    actor = make_user(role="organizer")
    season = make_season()
    with pytest.raises(ValidationError):
        change_event_status(actor=actor, season_id=season.pk, status="building")
    User.objects.filter(pk=actor.pk).update(role="helper")
    with pytest.raises(PermissionDenied):
        change_event_status(actor=actor, season_id=season.pk, status="running")
    season.refresh_from_db()
    assert season.status == "soon"
    assert not AuditLog.objects.exists()


def test_finish_rolls_back_if_logging_fails() -> None:
    actor = make_user(role="admin")
    race = make_race(make_season(), status="running")
    with (
        patch("seasons.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        change_event_status(
            actor=actor, season_id=race.season_id, race_id=race.pk, status="finished"
        )
    race.refresh_from_db()
    assert race.status == "running" and race.finished_at is None


def test_finish_and_reopen_are_audited_once_each() -> None:
    actor = make_user(role="organizer")
    race = make_race(make_season(), status="running")
    with patch("seasons.services.now_ts", return_value=12345):
        change_event_status(
            actor=actor, season_id=race.season_id, race_id=race.pk, status="finished"
        )
    change_event_status(actor=actor, season_id=race.season_id, race_id=race.pk, status="finished")
    race.refresh_from_db()
    assert race.finished_at == 12345
    change_event_status(actor=actor, season_id=race.season_id, race_id=race.pk, status="running")
    race.refresh_from_db()
    assert race.finished_at is None
    finish, reopen = AuditLog.objects.order_by("pk")
    for entry in (finish, reopen):
        assert entry.actor_user == actor and entry.action == "status_change"
        assert entry.object_type == "race" and entry.object_id == race.pk
    assert finish.before["status"] == reopen.after["status"] == "running"
    assert finish.after == reopen.before
    assert finish.after["status"] == "finished" and finish.after["finished_at"] == 12345


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_status_access(client: Client, role: str | None) -> None:
    season = make_season()
    race = make_race(season)
    if role:
        client.force_login(make_user(role=role))
    for url in (
        reverse("season_detail", args=[season.pk]),
        reverse("race_detail", args=[season.pk, race.pk]),
    ):
        assert 'class="event-status"' not in client.get(url).text
    for url in (
        reverse("staff:season_status", args=[season.pk]),
        reverse("staff:race_status", args=[season.pk, race.pk]),
    ):
        assert client.post(url, {"status": "running"}).status_code == (403 if role else 302)
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_status_forms_and_returns(client: Client, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    season = make_season()
    race = make_race(season)
    events = reverse("staff:events")
    public = reverse("season_detail", args=[season.pk])
    detail = reverse("race_detail", args=[season.pk, race.pk])
    season_post = reverse("staff:season_status", args=[season.pk])
    race_post = reverse("staff:race_status", args=[season.pk, race.pk])
    for url in (events, public):
        page = client.get(url).text
        assert f'action="{season_post}"' in page and f'action="{race_post}"' in page
        assert (
            'value="soon" aria-pressed="true"' in page
            and 'value="building" aria-pressed="true"' in page
        )
        assert "event-status.js" in page
        assert f'popovertarget="status-season-{season.pk}"' in page
        assert f'popovertarget="status-race-{race.pk}"' in page
        assert page.count('class="status-menu"') == 2
        assert page.count('class="btn btn--sm status-toggle"') == 2
        assert page.count('type="submit" name="status"') == 7
    assert f'action="{race_post}"' in client.get(detail).text
    for url in (season_post, race_post):
        assert client.get(url).status_code == 405
    assert client.post(season_post, {"status": "finished", "source": "season"}).url == public
    log = AuditLog.objects.get()
    assert log.actor_user == actor and log.action == "status_change"
    assert log.object_type == "season" and log.object_id == season.pk
    assert log.before["status"] == "soon" and log.after["status"] == "finished"
    response = client.post(race_post, {"status": "finished", "source": "season"}, follow=True)
    assert response.redirect_chain == [(f"{public}?race={race.pk}", 302)]
    assert '<details name="season-race" open>' in response.text
    assert response.text.count('value="finished" aria-pressed="true"') == 2
    assert client.post(race_post, {"status": "building", "source": "race"}).url == detail
    assert client.post(season_post, {"status": "soon", "source": "staff"}).url == events
    assert AuditLog.objects.count() == 4


def test_status_scope_and_validation(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    season = make_season()
    archived = make_season(archived_at=1)
    race = make_race(season)
    for url in (
        reverse("staff:season_status", args=[archived.pk]),
        reverse("staff:race_status", args=[archived.pk, make_race(archived).pk]),
        reverse("staff:race_status", args=[season.pk, make_race(season, archived_at=1).pk]),
        reverse("staff:race_status", args=[make_season().pk, race.pk]),
    ):
        assert client.post(url, {"status": "running"}).status_code == 404
    url = reverse("staff:race_status", args=[season.pk, race.pk])
    result = client.post(url, {"status": "soon"}, follow=True)
    assert "Недопустимый статус" in result.text
    assert not AuditLog.objects.exists()
