from collections.abc import Iterator
from unittest.mock import Mock, patch

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, Notification, User
from accounts.mojang import Profile
from accounts.services import preview_id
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

PROFILE = Profile("f" * 32, "SkyPilot")


@pytest.fixture(autouse=True)
def lookup() -> Iterator[Mock]:
    with patch("accounts.mojang.by_nickname", return_value=PROFILE) as mock:
        yield mock


@pytest.fixture
def helper(client: Client) -> User:
    actor = make_user(role="helper")
    client.force_login(actor)
    return actor


@pytest.fixture
def team() -> Team:
    season = make_season(max_team_size=1, status="running")
    make_race(season, status="running", starts_at=now_ts())
    team = make_team(season)
    make_membership(team, user=make_user(), is_captain=True)
    return team


def url(team: Team) -> str:
    return reverse("team_add", args=[team.season_id, team.pk])


def search(client: Client, team: Team) -> dict[str, str]:
    result = client.post(url(team), {"nickname": PROFILE.nickname}, HTTP_HX_REQUEST="true")
    assert result.status_code == 200 and PROFILE.nickname in result.text
    return {"token": result.context["token"], "game_role": "racer"}


@pytest.mark.parametrize(
    ("role", "mode", "limits"),
    [
        ("helper", "open", ["team"]),
        ("organizer", "invite", ["role"]),
        ("admin", "manual", ["team", "role"]),
        ("helper", "invite", []),
    ],
)
def test_add_by_staff(
    client: Client, team: Team, role: str, mode: str, limits: list[str], lookup: Mock
) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    team.access_mode = mode
    team.save()
    if "team" not in limits:
        team.season.max_team_size = 3
        team.season.save()
    if "role" in limits:
        team.season.role_limits.create(game_role="racer", max_per_team=0)
    detail = reverse("season_detail", args=[team.season_id])
    assert url(team) in client.get(detail).text
    data = search(client, team)
    if limits:
        warning = client.post(url(team), data)
        assert "Добавить сверх лимита" in warning.text and team.name in warning.text
        assert ("В команде нет свободных мест." in warning.text) == ("team" in limits)
        assert ("Лимит на команду — 0" in warning.text) == ("role" in limits)
        assert not MinecraftAccount.objects.filter(uuid=PROFILE.uuid).exists()
        assert team.memberships.count() == 1 and not AuditLog.objects.exists()
        data["confirmation"] = warning.context["warning"].token
    assert client.post(url(team), data).url == detail
    member = team.memberships.get(account__uuid=PROFILE.uuid)
    assert member.user_id is None and not member.is_captain and member.game_role == "racer"
    event = Notification.objects.get()
    assert event.user == team.memberships.get(is_captain=True).user
    assert event.kind == "team_member_added" and event.payload["account_id"] == member.account_id
    log = AuditLog.objects.get(
        actor_user=actor, action="staff_add", object_type="membership", object_id=member.pk
    )
    assert log.after["exceeded_limits"] == limits
    assert log.after["team_id"] == team.pk and log.after["account_id"] == member.account_id
    audit = client.get(reverse("staff:moderation"), {"action": "staff_add"})
    assert "Добавление игрока администрацией" in audit.text and list(audit.context["page"]) == [log]
    client.post(url(team), data)
    assert team.memberships.count() == 2 and AuditLog.objects.count() == 1
    lookup.assert_called_once()


def test_confirmation_binding_and_rollback(client: Client, team: Team, helper: User) -> None:
    player = make_user()
    make_account(user=player, uuid=PROFILE.uuid)
    data = search(client, team)
    token = client.post(url(team), data).context["warning"].token
    for changed in [data | {"game_role": "pit_stopper"}, search(client, team)]:
        assert (
            "Добавить сверх лимита"
            in client.post(url(team), changed | {"confirmation": token}).text
        )
    assert "Добавить сверх лимита" in client.post(url(team), data | {"confirmation": "yes"}).text
    data["confirmation"] = token
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url(team), data)
    assert team.memberships.count() == 1
    assert not Notification.objects.exists() and not AuditLog.objects.exists()
    assert client.post(url(team), data).status_code == 302
    assert team.memberships.get(user=player).account.uuid == PROFILE.uuid
    assert Notification.objects.get(user=player).kind == "team_added"


@pytest.mark.parametrize(
    "change",
    ["ban_user", "ban_account", "duplicate", "expired", "archive", "demote"],
)
def test_recheck_on_confirmation(client: Client, team: Team, helper: User, change: str) -> None:
    player = make_user()
    account = make_account(user=player, uuid=PROFILE.uuid)
    data = search(client, team)
    data["confirmation"] = client.post(url(team), data).context["warning"].token
    if change == "ban_user":
        Ban.objects.create(user=player, season=team.season, expires_at=now_ts() + 600)
    elif change == "ban_account":
        Ban.objects.create(account=account, expires_at=now_ts() + 600)
    elif change == "duplicate":
        make_membership(make_team(team.season), user=player)
    elif change == "expired":
        cache.delete(f"minecraft:team-add:{helper.pk}:{preview_id(data['token'])}")
    elif change == "archive":
        team.season.archived_at = now_ts()
        team.season.save()
    elif change == "demote":
        User.objects.filter(pk=helper.pk).update(role="player")
    result = client.post(url(team), data)
    assert result.status_code in (200, 302, 404)
    assert team.memberships.count() == 1
    assert not Notification.objects.exists() and not AuditLog.objects.exists()


def test_no_bypass_for_captain(client: Client, team: Team, lookup: Mock) -> None:
    team.access_mode = "manual"
    team.save()
    team.season.races.update(status="registration", starts_at=now_ts() + 3600)
    captain = team.memberships.get().user
    client.force_login(captain)
    assert url(team) not in client.get(reverse("season_detail", args=[team.season_id])).text
    client.post(url(team), {"nickname": PROFILE.nickname, "confirmation": "yes"})
    lookup.assert_not_called()
    assert team.memberships.count() == 1


def test_verification_required_before_start(client: Client, helper: User) -> None:
    season = make_season(status="running", require_verification=True, max_team_size=1)
    race = make_race(season, status="registration", starts_at=now_ts() + 86400)
    team = make_team(season)
    make_membership(team, user=make_user(), is_captain=True)
    make_account(user=make_user(), uuid=PROFILE.uuid)
    data = search(client, team)
    data["confirmation"] = client.post(url(team), data).context["warning"].token
    race.starts_at = now_ts() + 60
    race.save()
    assert "Microsoft" in client.post(url(team), data).text
    assert team.memberships.count() == 1
    assert not Notification.objects.exists() and not AuditLog.objects.exists()
