from collections.abc import Iterator
from unittest.mock import Mock, patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, Notification
from accounts.mojang import LookupFailure, Profile
from accounts.services import lookup_minecraft
from core.models import AuditLog
from core.time import now_ts
from teams.models import Ban, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

PROFILE = Profile("a" * 32, "SkyPilot")
DATA = {"nickname": "skypilot", "game_role": "racer"}


@pytest.fixture
def lookup() -> Iterator[Mock]:
    with patch("accounts.mojang.by_nickname", return_value=PROFILE) as mock:
        yield mock


@pytest.fixture
def team(client: Client, request: pytest.FixtureRequest) -> Team:
    season = make_season(status="running", require_verification=getattr(request, "param", False))
    make_race(season, starts_at=now_ts() + 86400, status="registration")
    team = make_team(season, access_mode="manual")
    captain = make_user()
    make_membership(
        team, user=captain, account=make_account(user=captain, verified=True), is_captain=True
    )
    client.force_login(captain)
    return team


def add_url(team: Team) -> str:
    return reverse("team_add", args=[team.season_id, team.pk])


def test_only_captain(client: Client, team: Team, lookup: Mock) -> None:
    url = add_url(team)
    detail = reverse("season_detail", args=[team.season_id])
    page = client.get(detail).text
    assert page.index('popovertarget="access-menu"') < page.index(url)
    assert Client().post(url, DATA).status_code == 302
    user = make_user()
    make_membership(team, user=user, account=make_account(user=user))
    client.force_login(user)
    assert url not in client.get(detail).text
    client.post(url, DATA | {"is_captain": "1"})
    lookup.assert_not_called()
    assert team.memberships.count() == 2


@pytest.mark.parametrize("mode", ["invite", "open"])
def test_other_modes(client: Client, team: Team, lookup: Mock, mode: str) -> None:
    team.access_mode = mode
    team.save()
    client.post(add_url(team), DATA)
    lookup.assert_not_called()
    assert team.memberships.count() == 1


def test_registration_closed(client: Client, team: Team, lookup: Mock) -> None:
    team.season.races.update(status="running", starts_at=now_ts())
    client.post(add_url(team), DATA)
    lookup.assert_not_called()
    assert not MinecraftAccount.objects.filter(uuid=PROFILE.uuid).exists()
    assert not Notification.objects.exists()


@pytest.mark.parametrize("team", [False, True], indirect=True)
def test_unregistered(client: Client, team: Team, lookup: Mock) -> None:
    team.season.races.update(starts_at=now_ts() + 60)
    Ban.objects.create(account=make_account(), expires_at=now_ts() + 600)
    make_membership(team, account=make_account())
    page = client.post(
        add_url(team),
        DATA | {"uuid": "f" * 32, "is_captain": "1", "user": team.memberships.first().user_id},
        follow=True,
    )
    lookup.assert_called_once_with("skypilot")
    member = team.memberships.get(account__uuid=PROFILE.uuid)
    assert member.account.nickname == PROFILE.nickname
    assert member.account.nickname_synced_at
    assert member.user_id is None and not member.is_captain
    assert member.game_role == "racer" and member.rebind_deadline_at is None
    assert not Notification.objects.exists()
    assert 'title="Участник не зарегистрирован на сайте и добавлен вручную"' in page.text
    assert "уже состоит" in client.post(add_url(team), DATA).text


@pytest.mark.parametrize("channel", ["site", "dm"])
def test_registered(client: Client, team: Team, lookup: Mock, channel: str) -> None:
    player = make_user(notify_channel=channel)
    account = make_account(uuid=PROFILE.uuid, user=player, verified=True, verified_at=123)
    with patch("accounts.services.async_task") as task:
        response = client.post(add_url(team), DATA | {"game_role": "pit_stopper"})
    assert response.url == reverse("season_detail", args=[team.season_id])
    member = team.memberships.get(user=player)
    assert member.account == account and member.game_role == "pit_stopper"
    assert member.account.verified and member.account.verified_at == 123
    assert member.account.nickname == PROFILE.nickname
    event = Notification.objects.get(user=player, kind="team_added")
    assert event.payload == {"team_name": team.name} and event.is_read == (channel == "dm")
    assert task.call_count == int(channel == "dm")
    assert "уже состоит" in client.post(add_url(team), DATA).text
    assert Notification.objects.count() == 1


@pytest.mark.parametrize("team", [True], indirect=True)
@pytest.mark.parametrize("seconds", [3 * 3600 - 1, 3 * 3600, 3 * 3600 + 1, 86400])
def test_verification_boundary(client: Client, team: Team, lookup: Mock, seconds: int) -> None:
    player = make_user()
    account = make_account(uuid=PROFILE.uuid, user=player)
    at = now_ts()
    team.season.races.update(starts_at=at + seconds)
    with patch("teams.services.now_ts", return_value=at):
        response = client.post(add_url(team), DATA)
    if seconds <= 10800:
        assert "Microsoft" in response.text and "трёх часов" in response.text
        assert not team.memberships.filter(user=player).exists()
        assert not Notification.objects.exists()
        account.verified = True
        account.save()
        assert client.post(add_url(team), DATA).status_code == 302
        assert team.memberships.get(user=player).rebind_deadline_at is None
    else:
        member = team.memberships.get(user=player)
        assert member.rebind_deadline_at == at + seconds - 10800
        assert Notification.objects.filter(kind="verification_required").count() == 2
    assert Notification.objects.filter(user=player, kind="team_added").count() == 1


@pytest.mark.parametrize("target", ["account", "user", "unlinked"])
def test_bans(client: Client, team: Team, lookup: Mock, target: str) -> None:
    player = make_user() if target != "unlinked" else None
    account = make_account(uuid=PROFILE.uuid, user=player)
    if target == "user":
        Ban.objects.create(user=player, season=team.season, expires_at=now_ts() + 600)
    else:
        Ban.objects.create(account=account, expires_at=now_ts() + 600)
    assert "запрещено" in client.post(add_url(team), DATA).text
    assert team.memberships.count() == 1 and not Notification.objects.exists()


@pytest.mark.parametrize("by_user", [True, False])
def test_other_team(client: Client, team: Team, lookup: Mock, by_user: bool) -> None:
    player = make_user()
    account = make_account(uuid=PROFILE.uuid, user=player)
    other = make_team(team.season)
    make_membership(other, user=player if by_user else None, account=None if by_user else account)
    assert "уже состоит" in client.post(add_url(team), DATA).text
    assert team.memberships.count() == 1


@pytest.mark.parametrize("change", ["captain", "mode", "last_place", "race"])
def test_recheck_after_lookup(client: Client, team: Team, lookup: Mock, change: str) -> None:
    def change_during_lookup(nickname: str) -> Profile:
        if change == "captain":
            team.memberships.update(is_captain=False)
        elif change == "mode":
            Team.objects.filter(pk=team.pk).update(access_mode="open")
        elif change == "race":
            team.season.races.update(status="running", starts_at=now_ts())
        else:
            make_membership(team, account=make_account())
        return PROFILE

    team.season.max_team_size = 2
    team.season.save()
    lookup.side_effect = change_during_lookup
    assert client.post(add_url(team), DATA).status_code == 200
    lookup.assert_called_once()
    assert not MinecraftAccount.objects.filter(uuid=PROFILE.uuid).exists()


def test_lookup_limit(client: Client, team: Team, lookup: Mock) -> None:
    lookup_minecraft(team.memberships.get().user, "skypilot")
    lookup.return_value = LookupFailure.NOT_FOUND
    for _ in range(9):
        assert client.post(add_url(team), DATA).status_code == 200
    assert client.post(add_url(team), DATA).status_code == 429
    assert lookup.call_count == 10 and team.memberships.count() == 1


def test_audit_and_rollback(client: Client, team: Team, lookup: Mock) -> None:
    captain = team.memberships.get().user
    captain.role = "helper"
    captain.save()
    player = make_user()
    make_account(uuid=PROFILE.uuid, user=player)
    with (
        patch("teams.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(add_url(team), DATA)
    assert not Notification.objects.exists()
    assert team.memberships.count() == 1
    assert client.post(add_url(team), DATA).status_code == 302
    member = team.memberships.get(user=player)
    log = AuditLog.objects.get(actor_user=captain, object_type="membership", object_id=member.pk)
    assert log.after["account_id"] == member.account_id
