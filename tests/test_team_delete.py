from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import MinecraftAccount, User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Invite, Membership, Team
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
def team(client: Client) -> Team:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts() + 3600, status="registration")
    team = make_team(season, name="Ветер", access_mode="invite")
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    client.force_login(captain)
    return team


def delete_url(team: Team) -> str:
    return reverse("team_delete", args=[team.season_id, team.pk])


def test_confirmation_required(client: Client, team: Team) -> None:
    url = delete_url(team)
    page = client.get(reverse("team_edit", args=[team.season_id, team.pk])).text
    assert f'action="{url}"' in page
    assert "Удалить команду «Ветер»?" in page
    assert 'name="confirm" value="yes"' in page
    assert client.get(url).status_code == 405
    assert client.post(url).status_code == 302
    assert client.post(url, {"confirm": "no"}).status_code == 302
    assert Client().post(url, {"confirm": "yes"}).status_code == 302
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(team.memberships.get().user)
    assert csrf.post(url, {"confirm": "yes"}).status_code == 403
    assert team.memberships.exists()


def test_disband_whole_team(client: Client, team: Team) -> None:
    player = make_user()
    member = make_membership(team, user=player, account=make_account(user=player))
    make_membership(team, account=make_account())
    team.invites.create(code="test", expires_at=now_ts() + 3600)
    other = make_team(team.season)
    other_member = make_membership(other, account=make_account())
    for seat in (member, other_member):
        Schedule.objects.create(name=f"rebind:{seat.pk}", func="teams.services.resume_rebind")
    response = client.post(delete_url(team), {"confirm": "yes"})
    assert response.url == reverse("season_detail", args=[team.season_id])
    assert not Team.objects.filter(pk=team.pk).exists()
    assert not Membership.objects.filter(team=team).exists()
    assert not Invite.objects.filter(team=team).exists()
    assert other.memberships.get() == other_member
    assert (
        Schedule.objects.get(func="teams.services.resume_rebind").name
        == f"rebind:{other_member.pk}"
    )
    assert MinecraftAccount.objects.count() == 4
    assert MinecraftAccount.objects.filter(user=player).exists()
    assert User.objects.count() == 2
    for user in User.objects.all():
        event = user.notifications.get()
        assert event.kind == "team_deleted" and event.payload == {
            "team_name": team.name,
            "team_id": team.pk,
            "season_id": team.season_id,
        }
    assert not AuditLog.objects.exists()
    assert client.post(delete_url(team), {"confirm": "yes"}).status_code == 302


@pytest.mark.parametrize("change", ["captain", "race", "season", "archive", "outsider"])
def test_recheck_on_confirmation(client: Client, team: Team, change: str) -> None:
    url = delete_url(team)
    assert client.get(reverse("team_edit", args=[team.season_id, team.pk])).status_code == 200
    if change == "captain":
        team.memberships.update(is_captain=False)
    elif change == "race":
        team.season.races.update(status="running")
    elif change == "season":
        url = reverse("team_delete", args=[make_season().pk, team.pk])
    elif change == "archive":
        team.season.archived_at = now_ts()
        team.season.save(update_fields=["archived_at"])
    else:
        client.force_login(make_user(role="helper"))
    expected = {"archive": 404, "outsider": 403}.get(change, 302)
    assert client.post(url, {"confirm": "yes"}).status_code == expected
    assert team.memberships.exists()
    assert not AuditLog.objects.exists()


def test_helper_captain_audited_atomically(client: Client, team: Team) -> None:
    captain = team.memberships.get().user
    captain.role = User.Role.HELPER
    captain.save(update_fields=["role"])
    team.season.races.update(status="running")
    with (
        patch("core.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(delete_url(team), {"confirm": "yes"})
    assert team.memberships.exists()
    client.post(delete_url(team), {"confirm": "yes"})
    assert not Team.objects.filter(pk=team.pk).exists()
    log = AuditLog.objects.get(actor_user=captain, object_type="team", object_id=team.pk)
    assert log.action == "delete" and log.before["name"] == team.name
