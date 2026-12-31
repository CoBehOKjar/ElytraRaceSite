from collections.abc import Iterator
from unittest.mock import Mock, patch

import pytest
from django.core.cache import cache
from django.http import HttpResponse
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


def confirm(client: Client, team: Team, data: dict = DATA, *, follow: bool = False) -> HttpResponse:
    result = client.post(add_url(team), data)
    return client.post(
        add_url(team),
        {"token": result.context["token"], "game_role": data["game_role"]},
        follow=follow,
    )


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
    page = confirm(
        client,
        team,
        DATA | {"uuid": "f" * 32, "is_captain": "1", "user": team.memberships.first().user_id},
        follow=True,
    )
    lookup.assert_called_once_with("skypilot")
    member = team.memberships.get(account__uuid=PROFILE.uuid)
    assert member.account.nickname == PROFILE.nickname
    assert member.account.nickname_synced_at
    assert member.user_id is None and not member.is_captain
    assert member.game_role == "racer" and member.rebind_deadline_at is None
    event = Notification.objects.get()
    assert event.user == team.memberships.get(is_captain=True).user
    assert event.kind == "team_member_added" and event.payload["account_id"] == member.account_id
    assert 'title="Участник не зарегистрирован на сайте и добавлен вручную"' in page.text
    assert "уже состоит" in confirm(client, team, DATA).text


@pytest.mark.parametrize("channel", ["site", "dm"])
def test_registered(client: Client, team: Team, lookup: Mock, channel: str) -> None:
    player = make_user(notify_channel=channel)
    account = make_account(uuid=PROFILE.uuid, user=player, verified=True, verified_at=123)
    with patch("accounts.services.async_task") as task:
        response = confirm(client, team, DATA | {"game_role": "pit_stopper"})
    assert response.url == reverse("season_detail", args=[team.season_id])
    member = team.memberships.get(user=player)
    assert member.account == account and member.game_role == "pit_stopper"
    assert member.account.verified and member.account.verified_at == 123
    assert member.account.nickname == PROFILE.nickname
    event = Notification.objects.get(user=player, kind="team_added")
    assert event.payload == {
        "team_name": team.name,
        "team_id": team.pk,
        "season_id": team.season_id,
    } and event.is_read == (channel == "dm")
    assert task.call_count == int(channel == "dm")
    assert "уже состоит" in confirm(client, team, DATA).text
    captain = team.memberships.get(is_captain=True).user
    assert captain.notifications.get().event_key == event.event_key == f"add:{member.pk}"
    assert Notification.objects.count() == 2


@pytest.mark.parametrize("team", [True], indirect=True)
@pytest.mark.parametrize("seconds", [3 * 3600 - 1, 3 * 3600, 3 * 3600 + 1, 86400])
def test_verification_boundary(client: Client, team: Team, lookup: Mock, seconds: int) -> None:
    player = make_user()
    account = make_account(uuid=PROFILE.uuid, user=player)
    at = now_ts()
    team.season.races.update(starts_at=at + seconds)
    with patch("teams.services.now_ts", return_value=at):
        response = confirm(client, team, DATA)
    if seconds <= 10800:
        assert "Microsoft" in response.text and "трёх часов" in response.text
        assert not team.memberships.filter(user=player).exists()
        assert not Notification.objects.exists()
        account.verified = True
        account.save()
        assert confirm(client, team, DATA).status_code == 302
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
    assert "запрещено" in confirm(client, team, DATA).text
    assert team.memberships.count() == 1 and not Notification.objects.exists()


@pytest.mark.parametrize("by_user", [True, False])
def test_other_team(client: Client, team: Team, lookup: Mock, by_user: bool) -> None:
    player = make_user()
    account = make_account(uuid=PROFILE.uuid, user=player)
    other = make_team(team.season)
    make_membership(other, user=player if by_user else None, account=None if by_user else account)
    assert "уже состоит" in confirm(client, team, DATA).text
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
        patch("core.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        confirm(client, team)
    assert not Notification.objects.exists()
    assert team.memberships.count() == 1
    assert confirm(client, team).status_code == 302
    member = team.memberships.get(user=player)
    log = AuditLog.objects.get(actor_user=captain, object_type="membership", object_id=member.pk)
    assert log.after["account_id"] == member.account_id


def test_preview_is_read_only_and_private(client: Client, team: Team, lookup: Mock) -> None:
    result = client.post(add_url(team), DATA)
    preview = result.context["preview"]
    url = reverse("minecraft_skin", query={"preview": preview})
    assert url in result.text and "SkyPilot" in result.text and "Гонщик" in result.text
    assert "Искать заново" in result.text and "Добавить в команду" in result.text
    assert not MinecraftAccount.objects.filter(uuid=PROFILE.uuid).exists()
    assert team.memberships.count() == 1 and not Notification.objects.exists()
    other = Client()
    other.force_login(make_user())
    with patch("accounts.mojang.skin_url", return_value=None) as skin:
        client.get(url)
        other.get(url)
        skin.assert_called_once_with(PROFILE.uuid)
    assert "Найти аккаунт" in client.get(add_url(team)).text
    assert team.memberships.count() == 1


def test_confirm_once_with_changed_role_and_ignore_forged_account(
    client: Client, team: Team, lookup: Mock
) -> None:
    user = make_user()
    make_account(user=user, uuid=PROFILE.uuid)
    result = client.post(add_url(team), DATA)
    assert not Notification.objects.exists()
    data = {
        "token": result.context["token"],
        "game_role": "pit_stopper",
        "nickname": "Other",
        "uuid": "f" * 32,
    }
    client.post(add_url(team), data)
    assert team.memberships.get(user=user).game_role == "pit_stopper"
    assert "найдите его ник заново" in client.post(add_url(team), data).text
    assert user.notifications.count() == 1
    lookup.assert_called_once()


def test_expired_or_invalid_token(client: Client, team: Team, lookup: Mock) -> None:
    result = client.post(add_url(team), DATA)
    captain = team.memberships.get().user
    cache.delete(f"minecraft:team-add:{captain.pk}:{result.context['preview']}")
    for token in ("", "wrong", result.context["token"]):
        assert "найдите его ник заново" in client.post(add_url(team), {"token": token}).text
    assert team.memberships.count() == 1


def test_preview_scoped_to_captain_and_team(client: Client, team: Team, lookup: Mock) -> None:
    captain = team.memberships.get().user
    result = client.post(add_url(team), DATA)
    data = {"token": result.context["token"]}
    season = make_season(status="running")
    make_race(season, status="registration", starts_at=now_ts() + 600)
    other = make_team(season, access_mode="manual")
    make_membership(other, user=captain, account=captain.minecraft_account, is_captain=True)
    assert "найдите его ник заново" in client.post(add_url(other), data).text
    replacement = make_user()
    team.memberships.update(is_captain=False)
    make_membership(team, user=replacement, account=make_account(user=replacement), is_captain=True)
    client.force_login(replacement)
    assert "найдите его ник заново" in client.post(add_url(team), data).text
    assert not MinecraftAccount.objects.filter(uuid=PROFILE.uuid).exists()


def test_preview_cannot_link_to_profile(client: Client, team: Team, lookup: Mock) -> None:
    captain = team.memberships.get()
    captain.account.user = None
    captain.account.save()
    result = client.post(add_url(team), DATA)
    client.post(reverse("link_minecraft"), {"token": result.context["token"]})
    assert not MinecraftAccount.objects.filter(user=captain.user).exists()


def test_registration_closes_before_confirmation(client: Client, team: Team, lookup: Mock) -> None:
    result = client.post(add_url(team), DATA)
    team.season.races.update(status="running", starts_at=now_ts())
    assert client.post(add_url(team), {"token": result.context["token"]}).url == reverse(
        "season_detail", args=[team.season_id]
    )
    assert team.memberships.count() == 1


@pytest.mark.parametrize("role", ["", "captain"])
def test_role_required_only_on_confirmation(
    client: Client, team: Team, lookup: Mock, role: str
) -> None:
    url = add_url(team)
    search = client.post(url, {"nickname": "skypilot"}, HTTP_HX_REQUEST="true")
    assert 'name="nickname"' not in search.text and "SkyPilot" in search.text
    assert 'name="game_role"' in search.text and 'id="manual-player"' in search.text
    token = search.context["token"]
    result = client.post(url, {"token": token, "game_role": role})
    assert result.context["form"].has_error("game_role")
    assert result.context["token"] == token and "SkyPilot" in result.text
    assert team.memberships.count() == 1 and not Notification.objects.exists()
    assert client.post(url, {"token": token, "game_role": "racer"}).status_code == 302
    assert team.memberships.get(account__uuid=PROFILE.uuid).game_role == "racer"
    lookup.assert_called_once()


def test_preserve_role_on_search_and_retry(client: Client, team: Team, lookup: Mock) -> None:
    url = add_url(team)
    result = client.post(url, DATA)
    assert result.context["form"]["game_role"].value() == "racer"
    retry = client.post(
        url,
        {"retry": "1", "game_role": "pit_stopper", "token": result.context["token"]},
        HTTP_HX_REQUEST="true",
    )
    assert 'name="nickname"' in retry.text and 'name="token"' not in retry.text
    assert retry.context["form"]["game_role"].value() == "pit_stopper"
    assert team.memberships.count() == 1
    lookup.assert_called_once()
