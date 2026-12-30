from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import User
from core.models import AuditLog
from teams.models import Membership, Team
from teams.services import kick_member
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
def captain() -> Membership:
    team = make_team(make_season(status="running"))
    user = make_user()
    return make_membership(team, user=user, account=make_account(user=user), is_captain=True)


def kick(actor: User, member: Membership) -> None:
    kick_member(
        actor=actor, season_id=member.season_id, team_id=member.team_id, member_id=member.pk
    )


def test_kick_captain(captain: Membership) -> None:
    helper = make_user(role="helper")
    manual = make_membership(captain.team, account=make_account())
    registered = make_membership(captain.team, user=make_user(), game_role="pit_stopper")
    kick(helper, captain)
    assert captain.team.memberships.get(is_captain=True) == registered
    assert captain.user.notifications.get().kind == "team_kicked"
    assert registered.user.notifications.get().kind == "team_member_kicked"
    assert captain.team.memberships.filter(pk=manual.pk).exists()
    entry = AuditLog.objects.get()
    assert entry.before["is_captain"] is True
    assert entry.after == {"new_captain_membership_id": registered.pk, "disbanded": False}


def test_last_registered_disbands_team(captain: Membership) -> None:
    make_membership(captain.team, account=make_account())
    kick(make_user(role="organizer"), captain)
    assert not Team.objects.filter(pk=captain.team_id).exists()
    assert not Membership.objects.filter(team_id=captain.team_id).exists()
    assert AuditLog.objects.get().after == {"new_captain_membership_id": None, "disbanded": True}


def test_kick_rechecks_role_and_season(captain: Membership) -> None:
    helper = make_user(role="helper")
    User.objects.filter(pk=helper.pk).update(role="player")
    with pytest.raises(PermissionDenied):
        kick(helper, captain)
    admin = make_user(role="admin")
    with pytest.raises(ValidationError):
        kick_member(
            actor=admin,
            season_id=captain.season_id,
            team_id=make_team(captain.season).pk,
            member_id=captain.pk,
        )
    captain.season.archived_at = 1
    captain.season.save()
    with pytest.raises(ValidationError):
        kick(admin, captain)
    assert Membership.objects.filter(pk=captain.pk).exists()
    assert not AuditLog.objects.exists()


def test_kick_waiting_player_is_atomic(captain: Membership) -> None:
    member = make_membership(captain.team, user=make_user())
    wait = Schedule.objects.create(func="teams.services.resume_rebind", name=f"rebind:{member.pk}")
    helper = make_user(role="helper")
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        kick(helper, member)
    assert Membership.objects.filter(pk=member.pk).exists()
    assert Schedule.objects.filter(pk=wait.pk).exists()
    assert not member.user.notifications.exists() and not captain.user.notifications.exists()
    kick(helper, member)
    assert member.user.notifications.get().kind == "team_kicked"
    assert captain.user.notifications.get().payload["player_id"] == member.user_id
    assert not Schedule.objects.filter(pk=wait.pk).exists()
    assert not Membership.objects.filter(pk=member.pk).exists()


def kick_url(member: Membership) -> str:
    return reverse("team_kick", args=[member.season_id, member.team_id, member.pk])


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_moderation_menu_and_kick(client: Client, captain: Membership, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    make_race(captain.season, status="running")
    manual = make_membership(
        captain.team, account=make_account(nickname="NightOwl"), game_role="racer"
    )
    page = reverse("season_detail", args=[captain.season_id])
    html = client.get(page).text
    assert kick_url(captain) in html and kick_url(manual) in html
    assert "event-status.js" in html
    assert "Вы исключаете капитана" in html
    assert "Исключить <bdi>NightOwl</bdi> из команды" in html
    assert "Подтвердить исключение" in html
    response = client.post(kick_url(manual), follow=True)
    assert "Игрок исключён из команды." in response.text
    assert kick_url(manual) not in response.text
    assert captain.team.memberships.get() == captain
    entry = AuditLog.objects.get(
        actor_user=actor, action="kick", object_type="membership", object_id=manual.pk
    )
    assert entry.before == {
        "season_id": manual.season_id,
        "team_id": manual.team_id,
        "account_id": manual.account_id,
        "user_id": None,
        "is_captain": False,
        "game_role": "racer",
    }
    assert entry.after == {"new_captain_membership_id": None, "disbanded": False}
    manual.account.nickname = "NewOwl"
    manual.account.save()
    log = client.get(reverse("staff:moderation"))
    assert log.context["page"][0].object_name == "NewOwl"
    assert log.context["page"][0].head_id == manual.account_id
    assert "/minecraft/heads/" in log.text
    assert "Этого игрока больше нет в команде." in client.post(kick_url(manual), follow=True).text
    assert AuditLog.objects.count() == 1


def test_disconnected_player_name_in_audit(client: Client, captain: Membership) -> None:
    actor = make_user(role="helper")
    client.force_login(actor)
    player = make_user(display_name="<Owl>")
    member = make_membership(captain.team, user=player)
    assert "&lt;Owl&gt;" in client.get(reverse("season_detail", args=[captain.season_id])).text
    kick(actor, member)
    log = reverse("staff:moderation")
    assert "<bdi>&lt;Owl&gt;</bdi>" in client.get(log).text
    User.objects.filter(pk=player.pk).update(is_anonymized=True, display_name=None)
    assert client.get(log).context["page"][0].object_name == "Анонимный игрок"


def test_kick_permissions(client: Client, captain: Membership) -> None:
    page = reverse("season_detail", args=[captain.season_id])
    url = kick_url(captain)
    assert url not in client.get(page).text
    assert client.post(url).status_code == 302
    client.force_login(captain.user)
    assert url not in client.get(page).text
    assert client.post(url).status_code == 403
    helper = make_user(role="helper")
    client.force_login(helper)
    assert client.get(url).status_code == 405
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(helper)
    assert secure.post(url).status_code == 403
    captain.season.archived_at = 1
    captain.season.save()
    assert client.post(url).status_code == 404
    assert Membership.objects.filter(pk=captain.pk).exists()
    assert not AuditLog.objects.exists()
