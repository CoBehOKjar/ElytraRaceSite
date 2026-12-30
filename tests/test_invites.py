from unittest.mock import patch
from uuid import uuid4

import pytest
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from core.time import now_ts
from teams.models import Ban, Invite, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db
ROLE = {"game_role": "pit_stopper"}


@pytest.fixture
def team(client: Client) -> Team:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts(), status="registration")
    team = make_team(season, access_mode="invite")
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    client.force_login(captain)
    return team


def manage(team: Team) -> str:
    return reverse("team_invites", args=[team.season_id, team.pk])


def link(invite: Invite) -> str:
    return reverse(
        "team_join", args=[invite.team.season_id, invite.team_id], query={"code": invite.code}
    )


def revoke(invite: Invite) -> str:
    return reverse("team_revoke_invite", args=[invite.team.season_id, invite.team_id, invite.pk])


def player() -> Client:
    user = make_user()
    make_account(user=user)
    browser = Client()
    browser.force_login(user)
    return browser


def issue(client: Client, team: Team, hours: int = 24) -> Invite:
    assert client.post(manage(team), {"request_id": uuid4(), "hours": hours}).url == manage(team)
    return team.invites.latest("pk")


@pytest.mark.parametrize("hours", [1, 24, 168])
def test_reusable_invite(client: Client, team: Team, hours: int) -> None:
    detail = reverse("season_detail", args=[team.season_id])
    assert manage(team) in client.get(detail).text
    invite = issue(client, team, hours)
    assert invite.created_by == team.memberships.get().user
    assert invite.expires_at - invite.created_at == hours * 3600
    assert f"http://testserver{link(invite)}" in client.get(manage(team)).text
    assert Client().get(link(invite)).status_code == 302
    for _ in range(2):
        browser = player()
        page = browser.get(detail).text
        assert 'name="code"' in page and invite.code not in page
        assert 'name="game_role"' in browser.get(link(invite)).text
        assert browser.post(link(invite), ROLE).url == detail
        assert "уже состоите" in browser.post(link(invite), ROLE).text
    assert team.memberships.filter(game_role="pit_stopper").count() == 2


def test_expiry_at_submission(client: Client, team: Team) -> None:
    invite = issue(client, team)
    browser = player()
    with patch("teams.services.now_ts", return_value=invite.expires_at - 1):
        assert 'name="game_role"' in browser.get(link(invite)).text
    with patch("teams.services.now_ts", return_value=invite.expires_at):
        assert "недействительно" in browser.post(link(invite), ROLE).text
        assert invite.code not in client.get(manage(team)).text
    assert team.memberships.count() == 1


def test_revoke_one(client: Client, team: Team) -> None:
    first = issue(client, team)
    second = issue(client, team)
    browser = player()
    assert 'name="game_role"' in browser.get(link(first)).text
    assert client.get(revoke(first)).status_code == 405
    assert client.post(revoke(first)).url == manage(team)
    assert first.code not in client.get(manage(team)).text
    assert "недействительно" in browser.post(link(first), ROLE).text
    assert browser.post(link(second), ROLE).status_code == 302


@pytest.mark.parametrize("mode", ["open", "manual"])
def test_mode_switch_permanent(client: Client, team: Team, mode: str) -> None:
    url = reverse("team_access", args=[team.season_id, team.pk])
    invite = issue(client, team)
    issue(client, team)
    client.post(url, {"access_mode": "invite"})
    assert team.invites.filter(is_active=True).count() == 2
    browser = player()
    for value in (mode, "invite"):
        client.post(url, {"access_mode": value})
        assert not team.invites.filter(is_active=True).exists()
        assert "недействительно" in browser.post(link(invite), ROLE).text
    assert team.memberships.count() == 1


def test_captain_only_and_team_scope(client: Client, team: Team) -> None:
    invite = issue(client, team)
    stranger = player()
    for browser in (stranger, Client()):
        assert invite.code not in browser.get(manage(team), follow=True).text
        browser.post(manage(team), {"request_id": uuid4(), "hours": 24})
        browser.post(revoke(invite))
    other = make_team(team.season, access_mode="invite")
    foreign = Invite.objects.create(team=other, code="other-code", expires_at=now_ts() + 600)
    client.post(reverse("team_revoke_invite", args=[team.season_id, team.pk, foreign.pk]))
    assert Invite.objects.filter(is_active=True).count() == 2
    for code in (foreign.code, "", "wrong"):
        assert (
            "недействительно" in stranger.post(link(invite).replace(invite.code, code), ROLE).text
        )
    assert team.memberships.count() == 1


def test_creation_rules(client: Client, team: Team) -> None:
    for hours in (0, -1, 48, "abc"):
        assert client.post(manage(team), {"request_id": uuid4(), "hours": hours}).status_code == 200
    team.access_mode = "manual"
    team.save()
    client.post(manage(team), {"request_id": uuid4(), "hours": 24})
    team.access_mode = "invite"
    team.save()
    team.season.status = "finished"
    team.season.save()
    client.post(manage(team), {"request_id": uuid4(), "hours": 24})
    assert not Invite.objects.exists()


def test_registration_and_capacity(client: Client, team: Team) -> None:
    race = team.season.races.get()
    race.status = "running"
    race.save()
    invite = issue(client, team)
    browser = player()
    assert 'name="game_role"' not in browser.post(link(invite), ROLE).text
    assert team.memberships.count() == 1
    race.status = "registration"
    race.save()
    assert 'name="game_role"' in browser.get(link(invite)).text
    team.season.max_team_size = 1
    team.season.save()
    assert "нет свободных мест" in browser.post(link(invite), ROLE).text


def test_banned_player(client: Client, team: Team) -> None:
    invite = issue(client, team)
    user = make_user()
    account = make_account(user=user)
    Ban.objects.create(account=account, expires_at=now_ts() + 600)
    client.force_login(user)
    assert "запрещено" in client.post(link(invite), ROLE).text
    assert team.memberships.count() == 1


def test_staff_audit(client: Client, team: Team) -> None:
    user = team.memberships.get().user
    user.role = "helper"
    user.save()
    invite = issue(client, team)
    client.post(revoke(invite))
    logs = AuditLog.objects.filter(actor_user=user, object_type="invite", object_id=invite.pk)
    assert set(logs.values_list("action", flat=True)) == {"create", "revoke"}
    assert invite.code not in str(list(logs.values()))


def test_repeated_invite_form_does_not_duplicate_or_reactivate(client: Client, team: Team) -> None:
    url = manage(team)
    form = client.get(url).context["form"]
    data = {"request_id": form["request_id"].value(), "hours": 24}
    assert client.post(url, data).url == url
    first = team.invites.get()
    assert client.post(url, data).url == url
    assert team.invites.get() == first
    client.post(revoke(first))
    assert client.post(url, data).url == url
    assert not team.invites.get().is_active
    assert client.post(url, {"hours": 24}).status_code == 200
    assert team.invites.count() == 1


def test_invitation_rate_limit(client: Client, team: Team) -> None:
    for _ in range(10):
        issue(client, team)
    client.post(revoke(team.invites.first()))
    response = client.post(manage(team), {"request_id": uuid4(), "hours": 24}, follow=True)
    assert "не более 10 приглашений" in response.text
    assert team.invites.count() == 10
    team.invites.update(created_at=now_ts() - 60)
    issue(client, team)
    assert team.invites.count() == 11
