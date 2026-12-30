from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Membership, RoleLimit
from teams.services import change_game_role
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
    team = make_team(make_season(max_team_size=1))
    user = make_user()
    return make_membership(team, user=user, account=make_account(user=user), is_captain=True)


def url(member: Membership) -> str:
    return reverse("team_game_role", args=[member.season_id, member.team_id, member.pk])


def change(actor: User, member: Membership) -> None:
    change_game_role(
        actor=actor,
        season_id=member.season_id,
        team_id=member.team_id,
        member_id=member.pk,
        game_role="pit_stopper",
    )


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_change_in_full_team(client: Client, captain: Membership, role: str) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    make_race(captain.season, status="running")
    page = reverse("season_detail", args=[captain.season_id])
    html = client.get(page).text
    assert url(captain) in html and "Назначить питстопером" in html
    data = {"game_role": "pit_stopper"}
    response = client.post(url(captain), data, follow=True)
    assert "Игровая роль изменена." in response.text and "Назначить гонщиком" in response.text
    updated = Membership.objects.get(pk=captain.pk)
    assert updated.is_captain and updated.joined_at == captain.joined_at
    assert updated.team == captain.team and updated.game_role == "pit_stopper"
    assert updated.user == captain.user and updated.account == captain.account
    client.post(url(captain), data)
    assert captain.user.notifications.get().payload["role"] == "pit_stopper"
    entry = AuditLog.objects.get(
        actor_user=actor, action="game_role_change", object_type="membership", object_id=captain.pk
    )
    assert entry.before["game_role"] == "racer" and entry.after == {
        "game_role": "pit_stopper",
        "exceeded_limits": [],
    }
    log = client.get(reverse("staff:moderation"), {"action": "game_role_change"})
    assert "Смена игровой роли" in log.text and list(log.context["page"]) == [entry]
    assert client.post(url(captain), {"game_role": "racer"}).status_code == 302
    assert captain.team.memberships.get().game_role == "racer"


def test_manual_and_waiting_places(client: Client, captain: Membership) -> None:
    client.force_login(make_user(role="helper"))
    manual = make_membership(captain.team, account=make_account(), game_role="pit_stopper")
    client.post(url(manual), {"game_role": "racer"})
    manual.refresh_from_db()
    assert manual.game_role == "racer" and not manual.user_id
    captain.account = None
    captain.save()
    wait = Schedule.objects.create(name=f"rebind:{captain.pk}", func="teams.services.resume_rebind")
    client.post(url(captain), {"game_role": "pit_stopper"})
    captain.refresh_from_db()
    assert captain.game_role == "pit_stopper" and Schedule.objects.filter(pk=wait.pk).exists()
    assert url(captain) not in client.get(reverse("season_detail", args=[captain.season_id])).text
    assert "Minecraft-ник" in client.post(url(captain), {"game_role": "racer"}, follow=True).text
    assert AuditLog.objects.count() == 2


def test_role_confirmation(client: Client, captain: Membership) -> None:
    client.force_login(make_user(role="organizer"))
    limit = RoleLimit.objects.create(season=captain.season, game_role="pit_stopper", max_per_team=0)
    data = {"game_role": "pit_stopper"}
    response = client.post(url(captain), data)
    assert response.status_code == 200 and "Назначить сверх лимита" in response.text
    assert captain.account.nickname in response.text and "Питстопер" in response.text
    assert 'name="game_role" value="pit_stopper"' in response.text
    token = response.context["warning"].token
    other = make_membership(captain.team, account=make_account())
    assert client.post(url(other), {**data, "confirmation": token}).status_code == 200
    assert client.post(url(captain), {**data, "confirmation": "yes"}).status_code == 200
    assert captain.team.memberships.filter(game_role="racer").count() == 2
    assert not AuditLog.objects.exists()
    assert client.post(url(captain), {**data, "confirmation": token}).status_code == 302
    assert AuditLog.objects.get().after["exceeded_limits"] == ["role"]
    assert captain.team.memberships.get(is_captain=True).game_role == limit.game_role


def test_role_permissions(client: Client, captain: Membership) -> None:
    page = reverse("season_detail", args=[captain.season_id])
    data = {"game_role": "pit_stopper"}
    assert url(captain) not in client.get(page).text
    assert client.post(url(captain), data).status_code == 302
    client.force_login(captain.user)
    assert url(captain) not in client.get(page).text
    assert client.post(url(captain), data).status_code == 403
    helper = make_user(role="helper")
    client.force_login(helper)
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(helper)
    assert secure.post(url(captain), data).status_code == 403
    assert client.get(url(captain)).status_code == 405
    client.post(url(captain), {"game_role": "admin"})
    wrong = reverse(
        "team_game_role", args=[captain.season_id, make_team(captain.season).pk, captain.pk]
    )
    client.post(wrong, data)
    captain.rebind_deadline_at = now_ts()
    captain.save()
    assert url(captain) not in client.get(page).text
    with pytest.raises(ValidationError):
        change(helper, captain)
    captain.rebind_deadline_at = None
    captain.save()
    captain.season.archived_at = 1
    captain.season.save()
    assert client.post(url(captain), data).status_code == 404
    with pytest.raises(ValidationError):
        change(helper, captain)
    User.objects.filter(pk=helper.pk).update(role="player")
    with pytest.raises(PermissionDenied):
        change(helper, captain)
    assert not AuditLog.objects.exists()
    assert captain.team.memberships.get().game_role == "racer"


def test_role_change_atomic(captain: Membership) -> None:
    helper = make_user(role="helper")
    captain.rebind_deadline_at = now_ts() + 600
    captain.save()
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        change(helper, captain)
    assert captain.team.memberships.get().game_role == "racer"
    change(helper, captain)
    assert captain.team.memberships.get().rebind_deadline_at == captain.rebind_deadline_at


def test_role_change_notifies_player_and_captain(captain: Membership) -> None:
    user = make_user()
    member = make_membership(captain.team, user=user, account=make_account(user=user))
    change(make_user(role="helper"), member)
    assert user.notifications.get().kind == "team_role"
    notice = captain.user.notifications.get()
    assert notice.kind == "team_member_role"
    assert (
        notice.payload["role"] == "pit_stopper"
        and notice.payload["account_id"] == member.account_id
    )
