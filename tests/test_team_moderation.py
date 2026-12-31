from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from teams.models import Team
from teams.services import delete_team, edit_team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def team() -> Team:
    season = make_season(status="running")
    make_race(season, status="running", starts_at=100)
    team = make_team(season, name="Ветер", color="red")
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    return team


def url(team: Team, route: str = "team_edit") -> str:
    return reverse(route, args=[team.season_id, team.pk])


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_moderation_editor(client: Client, team: Team, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    detail = reverse("season_detail", args=[team.season_id])
    for page in [
        client.get(detail),
        client.get(detail, {"teams_version": "old"}, HTTP_HX_REQUEST="true"),
    ]:
        assert f'href="{url(team)}"' in page.text
    editor = client.get(url(team)).text
    assert 'value="Ветер"' in editor and editor.count('name="color"') == 16
    assert (url(team, "team_delete") in editor) == (role != "helper")
    assert ('name="confirm"' in editor) == (role != "helper")
    make_team(team.season, name="Молния", color="green")
    conflict = client.post(url(team), {"name": "New", "color": "green"})
    assert "Этот цвет команды уже занят" in conflict.text
    team.refresh_from_db()
    assert (team.name, team.color) == ("Ветер", "red")
    assert "Это название команды уже занято" in client.post(url(team), {"name": "молНИЯ"}).text
    for name in (" ", "x" * 31):
        assert client.post(url(team), {"name": name}).status_code == 200
    assert not AuditLog.objects.exists()
    for _ in range(2):
        response = client.post(
            url(team), {"name": "  Гроза  ", "color": "blue", "access_mode": "manual"}
        )
        assert response.url == detail
    team.refresh_from_db()
    assert team.name == "Гроза" and team.color == "blue" and team.access_mode == "open"
    event = team.memberships.get(is_captain=True).user.notifications.get()
    assert event.kind == "team_renamed"
    assert event.payload == {
        "team_name": "Ветер",
        "new_name": "Гроза",
        "team_id": team.pk,
        "season_id": team.season_id,
    }
    assert not actor.notifications.exists()
    log = AuditLog.objects.get()
    assert log.actor_user == actor and log.action == "edit_team"
    assert log.object_type == "team" and log.object_id == team.pk
    assert log.before == {"name": "Ветер", "color": "red"}
    assert log.after == {"name": "Гроза", "color": "blue"}
    assert "Изменение названия или цвета команды" in client.get(reverse("staff:moderation")).text


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_disband_confirmation(client: Client, team: Team, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    delete = url(team, "team_delete")
    other = make_team(team.season)
    make_membership(team, account=make_account())
    team.invites.create(code="test", expires_at=100)
    assert client.get(delete).status_code == 405
    assert client.post(delete).url == url(team)
    assert team.memberships.count() == 2
    assert not AuditLog.objects.exists()
    assert client.post(delete, {"confirm": "yes"}).status_code == 302
    assert not team.memberships.exists() and not team.invites.exists()
    assert Team.objects.get() == other
    assert client.post(delete, {"confirm": "yes"}).status_code == 404
    log = AuditLog.objects.get()
    assert log.actor_user == actor and log.action == "delete"
    assert log.object_id == team.pk and log.object_type == "team"
    assert log.before == {"name": "Ветер", "color": "red", "season_id": team.season_id}
    assert log.after is None
    assert "Удаление команды" in client.get(reverse("staff:moderation")).text


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_direct_requests(client: Client, team: Team, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    denied = 403 if role == "helper" else 302
    if role != "helper":
        assert client.get(url(team)).status_code == denied
        assert client.post(url(team), {"name": "New"}).status_code == denied
    assert client.post(url(team, "team_delete")).status_code == denied
    assert client.post(url(team, "team_delete"), {"confirm": "yes"}).status_code == denied
    team.refresh_from_db()
    assert team.name == "Ветер" and not AuditLog.objects.exists()


@pytest.mark.parametrize("archive", [True, False])
def test_wrong_season_or_archive(client: Client, team: Team, archive: bool) -> None:
    client.force_login(make_user(role="admin"))
    if archive:
        team.season.archived_at = 1
        team.season.save()
        season_id = team.season_id
    else:
        season_id = make_season().pk
    args = [season_id, team.pk]
    rename = reverse("team_edit", args=args)
    assert client.get(rename).status_code == 404
    assert client.post(rename, {"name": "New"}).status_code == 404
    assert client.post(reverse("team_delete", args=args), {"confirm": "yes"}).status_code == 404
    team.refresh_from_db()
    assert team.name == "Ветер" and not AuditLog.objects.exists()


def test_stale_role_and_csrf(team: Team) -> None:
    actor = make_user(role="organizer")
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    assert client.get(url(team)).status_code == 200
    assert client.post(url(team), {"name": "New"}).status_code == 403
    assert client.post(url(team, "team_delete"), {"confirm": "yes"}).status_code == 403
    User.objects.filter(pk=actor.pk).update(role="helper")
    with pytest.raises(PermissionDenied):
        delete_team(user=actor, season_id=team.season_id, team_id=team.pk, confirmed=True)
    User.objects.filter(pk=actor.pk).update(role="player")
    with pytest.raises(ValidationError):
        edit_team(user=actor, season_id=team.season_id, team_id=team.pk, name="New")
    team.refresh_from_db()
    assert team.name == "Ветер" and not AuditLog.objects.exists()


def test_helper_captain_retains_own_editor(client: Client, team: Team) -> None:
    captain = team.memberships.get().user
    captain.role = "helper"
    captain.save()
    client.force_login(captain)
    other = make_team(team.season)
    page = client.get(reverse("season_detail", args=[team.season_id])).text
    assert url(team, "team_edit") in page and url(other) in page
    assert 'name="confirm"' not in client.get(url(other)).text
    assert 'name="confirm"' in client.get(url(team)).text
    assert client.post(url(team, "team_edit"), {"name": "Mine", "color": "blue"}).status_code == 302
    team.refresh_from_db()
    assert (team.name, team.color) == ("Mine", "blue")
    assert client.post(url(other, "team_delete"), {"confirm": "yes"}).status_code == 403
    client.post(url(team, "team_delete"), {"confirm": "yes"})
    assert Team.objects.get() == other


def test_audit_failure_rolls_back_changes(client: Client, team: Team) -> None:
    client.force_login(make_user(role="organizer"))
    with patch("teams.services.record_audit", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            client.post(url(team), {"name": "New"})
        with pytest.raises(RuntimeError):
            client.post(url(team, "team_delete"), {"confirm": "yes"})
    team.refresh_from_db()
    assert team.name == "Ветер" and team.memberships.exists()
