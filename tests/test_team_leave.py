from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Membership, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def add_player(team, **kwargs):
    user = make_user()
    return make_membership(team, user=user, account=make_account(user=user), **kwargs)


@pytest.fixture
def entry(client):
    season = make_season(status="running")
    make_race(season, status="registration", starts_at=now_ts())
    team = make_team(season)
    captain = add_player(team, is_captain=True)
    client.force_login(captain.user)
    return team, captain, reverse("team_leave", args=[season.pk, team.pk])


def test_member_leaves_own_team(client, entry):
    team, captain, url = entry
    member = add_player(team)
    client.force_login(member.user)
    other = make_team(team.season)
    detail = reverse("season_detail", args=[team.season_id])
    html = client.get(detail).text
    assert url in html and reverse("team_leave", args=[team.season_id, other.pk]) not in html
    assert 'class="btn btn--danger"' in html
    response = client.post(url, {"user_id": captain.user_id}, follow=True)
    assert "Вы вышли из команды" in response.text and url not in response.text
    assert team.memberships.get(is_captain=True) == captain
    assert not Membership.objects.filter(pk=member.pk).exists()
    assert "Вы не состоите" in client.post(url, follow=True).text


def test_captain_choice(client, entry):
    team, captain, url = entry
    first = add_player(team)
    second = make_membership(team, user=make_user(), game_role="pit_stopper")
    make_membership(team, account=make_account())
    with patch("teams.services.choice", return_value=second.pk) as choose:
        assert client.post(url).status_code == 302
    assert set(choose.call_args.args[0]) == {first.pk, second.pk}
    assert team.memberships.get(is_captain=True) == second
    assert team.memberships.count() == 3
    assert not Membership.objects.filter(pk=captain.pk).exists()


@pytest.mark.parametrize("manual", [True, False])
def test_last_registered_leaves(client, entry, manual):
    team, captain, url = entry
    if manual:
        make_membership(team, account=make_account())
    assert client.post(url).status_code == 302
    assert not Team.objects.filter(pk=team.pk).exists()
    assert not Membership.objects.filter(team=team).exists()
    assert MinecraftAccount.objects.count() == 1 + manual


def test_permissions(client, entry):
    team, captain, url = entry
    assert client.get(url).status_code == 405
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(captain.user)
    assert secure.post(url).status_code == 403
    wrong = reverse("team_leave", args=[make_season().pk, team.pk])
    client.post(wrong)
    client.logout()
    assert client.post(url).status_code == 302
    client.force_login(make_user())
    client.post(url)
    assert team.memberships.get() == captain


@pytest.mark.parametrize("mode", ["manual", "invite"])
def test_leave_closed_team(client: Client, entry: tuple, mode: str) -> None:
    team, captain, url = entry
    team.access_mode = mode
    team.save()
    assert url in client.get(reverse("season_detail", args=[team.season_id])).text
    assert client.post(url).status_code == 302
    assert not Team.objects.filter(pk=team.pk).exists()


def test_status_and_staff_audit(client, entry):
    team, captain, url = entry
    team.season.races.update(status="running")
    assert url not in client.get(reverse("season_detail", args=[team.season_id])).text
    assert "Запись закрыта" in client.post(url, follow=True).text
    assert team.memberships.get() == captain
    user = captain.user
    user.role = User.Role.HELPER
    user.save()
    with (
        patch("teams.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url)
    assert team.memberships.get() == captain
    client.post(url)
    record = AuditLog.objects.get(actor_user=user, action="leave")
    assert record.object_id == captain.pk and record.after["disbanded"]
