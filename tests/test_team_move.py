from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Membership, RoleLimit, Team
from teams.services import move_member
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
def player() -> Membership:
    team = make_team(make_season(status="running"))
    make_membership(team, user=make_user(), is_captain=True)
    user = make_user()
    return make_membership(
        team, user=user, account=make_account(user=user), game_role="pit_stopper"
    )


@pytest.fixture
def destination(player: Membership) -> Team:
    team = make_team(player.season, access_mode="manual")
    make_membership(team, user=make_user(), is_captain=True)
    return team


def url(member: Membership) -> str:
    return reverse("team_move", args=[member.season_id, member.team_id, member.pk])


def move(actor: User, member: Membership, team: Team) -> None:
    move_member(
        actor=actor,
        season_id=member.season_id,
        team_id=member.team_id,
        member_id=member.pk,
        destination_id=team.pk,
    )


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_move_and_repeat(client: Client, player: Membership, destination: Team, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    make_race(player.season, status="running")
    page = reverse("season_detail", args=[player.season_id])
    html = client.get(page).text
    assert 'draggable="true"' in html and "team-move.js" in html
    assert url(player) in html and "Переместить <bdi data-player>" in html
    assert f'data-team-id="{destination.pk}"' in html
    data = {"destination_id": destination.pk}
    response = client.post(url(player), data, follow=True)
    assert "Игрок перемещён в новую команду" in response.text
    moved = Membership.objects.get(pk=player.pk)
    assert moved.team == destination and not moved.is_captain
    assert moved.account == player.account and moved.user == player.user
    assert moved.game_role == player.game_role and moved.joined_at == player.joined_at
    assert "Этого игрока больше нет" in client.post(url(player), data, follow=True).text
    event = player.user.notifications.get()
    assert event.kind == "team_moved"
    assert event.payload == {
        "team_name": player.team.name,
        "destination": destination.name,
        "team_id": player.team_id,
        "season_id": player.season_id,
        "destination_id": destination.pk,
    }
    for team in (player.team, destination):
        notice = team.memberships.get(is_captain=True).user.notifications.get()
        assert notice.kind == "team_member_moved" and notice.event_key == event.event_key
        assert notice.payload["account_id"] == player.account_id
    entry = AuditLog.objects.get()
    assert entry.actor_user == actor and entry.action == "move"
    assert entry.object_type == "membership" and entry.object_id == player.pk
    assert entry.before["team_id"] == player.team_id and entry.after["team_id"] == destination.pk
    assert entry.after["exceeded_limits"] == []
    assert (
        client.get(reverse("staff:moderation")).context["page"][0].object_name
        == player.account.nickname
    )


@pytest.mark.parametrize("successor", [True, False])
def test_move_captain(player: Membership, destination: Team, successor: bool) -> None:
    captain = player.team.memberships.get(is_captain=True)
    original = destination.memberships.get(is_captain=True)
    manual = make_membership(player.team, account=make_account())
    if not successor:
        player.delete()
    move(make_user(role="helper"), captain, destination)
    assert destination.memberships.get(is_captain=True) == original
    assert destination.memberships.filter(pk=captain.pk, is_captain=False).exists()
    assert Team.objects.filter(pk=captain.team_id).exists() == successor
    assert Membership.objects.filter(pk=manual.pk).exists() == successor
    result = AuditLog.objects.get().after
    assert result["disbanded"] is not successor
    assert result["new_captain_membership_id"] == player.pk
    assert captain.user.notifications.get().kind == "team_moved"
    assert original.user.notifications.get().kind == "team_member_moved"
    if successor:
        assert player.user.notifications.get().kind == "team_member_moved"
        assert captain.team.memberships.get(is_captain=True) == player


def test_move_manual_and_waiting(player: Membership, destination: Team) -> None:
    actor = make_user(role="helper")
    manual = make_membership(player.team, account=make_account())
    move(actor, manual, destination)
    assert destination.memberships.get(pk=manual.pk).user_id is None
    player.account = None
    player.save()
    wait = Schedule.objects.create(name=f"rebind:{player.pk}", func="teams.services.resume_rebind")
    move(actor, player, destination)
    assert Schedule.objects.filter(pk=wait.pk).exists()
    assert destination.memberships.get(pk=player.pk).account_id is None


def test_move_deadline(client: Client, player: Membership, destination: Team) -> None:
    actor = make_user(role="helper")
    client.force_login(actor)
    player.account = None
    player.rebind_deadline_at = now_ts()
    player.save()
    assert url(player) not in client.get(reverse("season_detail", args=[player.season_id])).text
    with pytest.raises(ValidationError):
        move(actor, player, destination)
    player.rebind_deadline_at = now_ts() + 600
    player.save()
    move(actor, player, destination)
    assert destination.memberships.get(pk=player.pk).rebind_deadline_at == player.rebind_deadline_at


@pytest.mark.parametrize("limits", [["team"], ["role"], ["team", "role"]])
def test_overflow_confirmation(
    client: Client, player: Membership, destination: Team, limits: list[str]
) -> None:
    client.force_login(make_user(role="helper"))
    if "team" in limits:
        player.season.max_team_size = 1
        player.season.save()
    if "role" in limits:
        RoleLimit.objects.create(season=player.season, game_role=player.game_role, max_per_team=0)
    data = {"destination_id": destination.pk}
    warning = client.post(url(player), data)
    assert "Переместить сверх лимита" in warning.text and destination.name in warning.text
    token = warning.context["warning"].token
    assert client.post(url(player), {**data, "confirmation": "yes"}).status_code == 200
    other = make_team(player.season)
    make_membership(other, user=make_user(), is_captain=True)
    assert (
        client.post(url(player), {"destination_id": other.pk, "confirmation": token}).status_code
        == 200
    )
    assert player.team.memberships.filter(pk=player.pk).exists() and not AuditLog.objects.exists()
    assert client.post(url(player), {**data, "confirmation": token}).status_code == 302
    assert destination.memberships.filter(pk=player.pk).exists()
    assert AuditLog.objects.get().after["exceeded_limits"] == limits


def test_move_authorization(client: Client, player: Membership, destination: Team) -> None:
    page = reverse("season_detail", args=[player.season_id])
    assert "team-move.js" not in client.get(page).text
    assert client.post(url(player)).status_code == 302
    client.force_login(player.user)
    assert url(player) not in client.get(page).text
    assert client.post(url(player)).status_code == 403
    helper = make_user(role="helper")
    client.force_login(helper)
    assert client.get(url(player)).status_code == 405
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(helper)
    assert secure.post(url(player), {"destination_id": destination.pk}).status_code == 403
    for target in [player.team.pk, make_team(make_season()).pk, 999999, None, "bad"]:
        data = {"destination_id": target} if target else {}
        assert "Выберите другую команду" in client.post(url(player), data, follow=True).text
    player.season.archived_at = 1
    player.season.save()
    assert client.post(url(player), {"destination_id": destination.pk}).status_code == 404
    with pytest.raises(ValidationError):
        move(helper, player, destination)
    User.objects.filter(pk=helper.pk).update(role="player")
    with pytest.raises(PermissionDenied):
        move(helper, player, destination)
    assert not AuditLog.objects.exists()


def test_move_and_disband_rollback(player: Membership, destination: Team) -> None:
    captain = player.team.memberships.get(is_captain=True)
    player.delete()
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        move(make_user(role="helper"), captain, destination)
    assert captain.team.memberships.get(is_captain=True) == captain
    assert not AuditLog.objects.exists()
