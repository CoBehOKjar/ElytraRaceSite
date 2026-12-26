from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from seasons.models import Race, Season
from seasons.services import archive_event, nearest_race
from teams.models import Ban
from tests.factories import make_membership, make_race, make_season, make_team, make_user

pytestmark = pytest.mark.django_db

CONFIRM = {"confirm": "yes"}


@pytest.fixture
def admin(client: Client) -> User:
    actor = make_user(role="admin")
    client.force_login(actor)
    return actor


def season_url(season: Season) -> str:
    return reverse("staff:season_archive", args=[season.pk])


def race_url(race: Race) -> str:
    return reverse("staff:race_archive", args=[race.season_id, race.pk])


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer"])
def test_only_admin_can_archive(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    race = make_race(make_season())
    for url in (season_url(race.season), race_url(race)):
        assert client.get(url).status_code == (403 if role else 302)
        assert client.post(url, CONFIRM).status_code == (403 if role else 302)
    assert not AuditLog.objects.exists()
    assert Race.objects.get().archived_at is None and Season.objects.get().archived_at is None


def test_archive_requires_confirmation_and_current_role(client: Client, admin: User) -> None:
    race = make_race(make_season(name="<Winter>"), name="<Final>")
    for url in (season_url(race.season), race_url(race)):
        page = client.get(url)
        assert "&lt;Winter&gt;" in page.text and "Подтвердить архивацию" in page.text
        assert client.post(url, {}).status_code == 400
        assert client.post(url, {"confirm": "no"}).status_code == 400
    assert "&lt;Final&gt;" in client.get(race_url(race)).text
    User.objects.filter(pk=admin.pk).update(role="organizer")
    with pytest.raises(PermissionDenied):
        archive_event(actor=admin, season_id=race.season_id)
    assert not AuditLog.objects.exists()


def test_archive_race_keeps_data_and_advances_schedule(
    client: Client, admin: User, settings, tmp_path: Path
) -> None:
    settings.MEDIA_ROOT = tmp_path
    season = make_season(status="running")
    image = tmp_path / "track.webp"
    image.write_bytes(b"track")
    race = make_race(season, name="Mountain", starts_at=100, track_image=image.name)
    later = make_race(season, starts_at=300)
    assert nearest_race(season, at=200) == race
    url = race_url(race)
    assert url in client.get(reverse("staff:access")).text
    assert url in client.post(reverse("staff:search_users"), {"query": "pilot"}).text
    with patch("seasons.services.now_ts", return_value=200):
        response = client.post(url, CONFIRM, follow=True)
    assert response.redirect_chain == [(reverse("staff:access"), 302)]
    assert url not in response.text and race_url(later) in response.text
    race.refresh_from_db()
    assert race.archived_at == 200 and race.status == "building" and image.exists()
    assert nearest_race(season, at=200) == later
    assert client.get(reverse("track_image", args=[race.pk])).status_code == 404
    assert client.get(reverse("race_detail", args=[season.pk, race.pk])).status_code == 404
    for page in [
        reverse("staff:events"),
        reverse("season_detail", args=[season.pk]),
        "/admin/seasons/race/",
    ]:
        assert race.name not in client.get(page).text
    assert client.post(url, CONFIRM).status_code == 404
    log = AuditLog.objects.get()
    assert (log.action, log.actor_user, log.object_type, log.object_id) == (
        "archive",
        admin,
        "race",
        race.pk,
    )
    assert log.before["archived_at"] is None and log.after == {**log.before, "archived_at": 200}
    assert race.name in client.get(reverse("staff:moderation")).text


def test_archive_season_preserves_related_records(client: Client, admin: User) -> None:
    season = make_season(name="WinterCup")
    race = make_race(season, name="FinalRace", status="finished", finished_at=100)
    team = make_team(season)
    seat = make_membership(team, user=make_user(), is_captain=True)
    ban = Ban.objects.create(
        season=season, user=make_user(), issued_by=admin, reason="ban", expires_at=1900000000
    )
    assert client.post(season_url(season), CONFIRM).status_code == 302
    season.refresh_from_db()
    assert isinstance(season.archived_at, int)
    race.refresh_from_db()
    assert race.archived_at is None and race.finished_at == 100
    assert season.teams.get() == team and team.memberships.get() == seat
    assert Ban.objects.get() == ban and ban.revoked_at is None
    log = AuditLog.objects.get()
    assert (log.action, log.object_type, log.object_id) == ("archive", "season", season.pk)
    assert log.after["archived_at"] == season.archived_at
    for page in [
        reverse("season_list"),
        reverse("staff:access"),
        reverse("staff:events"),
        "/admin/seasons/season/",
        "/admin/seasons/race/",
        "/admin/seasons/race/add/",
    ]:
        result = client.get(page)
        assert result.status_code == 200
        assert season.name not in result.text and race.name not in result.text
    for page in [
        reverse("season_detail", args=[season.pk]),
        reverse("race_detail", args=[season.pk, race.pk]),
        race_url(race),
        season_url(season),
    ]:
        assert client.get(page).status_code == 404


def test_running_race_blocks_archive_even_after_confirmation_opened(
    client: Client, admin: User
) -> None:
    race = make_race(make_season())
    urls = [race_url(race), season_url(race.season)]
    for url in urls:
        assert client.get(url).status_code == 200
    Race.objects.update(status="running")
    for url in urls:
        page = client.get(url).text
        assert "Сначала завершите" in page and 'name="confirm"' not in page
        assert "Сначала завершите" in client.post(url, CONFIRM, follow=True).text
    assert not AuditLog.objects.exists()
    assert Race.objects.get().archived_at is None and Season.objects.get().archived_at is None
    Race.objects.update(status="finished", finished_at=100)
    assert client.post(race_url(race), CONFIRM).status_code == 302


def test_archive_scope_and_rollback(client: Client, admin: User) -> None:
    race = make_race(make_season())
    other = make_season()
    url = reverse("staff:race_archive", args=[other.pk, race.pk])
    assert client.get(url).status_code == client.post(url, CONFIRM).status_code == 404
    with (
        patch("seasons.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(race_url(race), CONFIRM)
    race.refresh_from_db()
    assert race.archived_at is None and not AuditLog.objects.exists()
