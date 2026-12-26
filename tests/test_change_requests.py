from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from accounts.mojang import Profile
from accounts.services import SearchLimitExceeded
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Race, Season
from teams.models import Ban, ChangeRequest, Membership, RoleLimit, Team
from teams.services import submit_change_request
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
def captain(client: Client) -> Membership:
    season = make_season(status="running")
    make_race(season, status="running", starts_at=now_ts() - 60)
    user = make_user()
    client.force_login(user)
    return make_membership(
        make_team(season), user=user, account=make_account(user=user), is_captain=True
    )


def url(captain: Membership) -> str:
    return reverse(
        "team_requests", args=[captain.season_id, captain.team_id, captain.season.races.get().pk]
    )


def search(client: Client, captain: Membership, profile: Profile, role: str = "racer") -> str:
    with patch("accounts.mojang.by_nickname", return_value=profile):
        response = client.post(
            url(captain), {"action": "search", "nickname": profile.nickname, "game_role": role}
        )
    assert profile.nickname in response.text and "?preview=" in response.text
    return response.context["token"]


@pytest.mark.parametrize("mode", Team.AccessMode.values)
def test_join(client: Client, captain: Membership, mode: str) -> None:
    Team.objects.filter(pk=captain.team_id).update(access_mode=mode)
    assert url(captain) in client.get(reverse("season_detail", args=[captain.season_id])).text
    user = make_user()
    account = make_account(user=user)
    token = search(client, captain, Profile(account.uuid, account.nickname), "pit_stopper")
    assert not ChangeRequest.objects.exists()
    post = {"action": "join", "token": token, "game_role": "racer"}
    assert client.post(url(captain), post).status_code == 302
    change = ChangeRequest.objects.get()
    assert change.game_role == "pit_stopper" and change.kind == "join"
    assert change.status == "pending" and change.requested_by == captain.user
    assert change.target_user == user and change.target_account == account
    assert change.team == captain.team and change.race == captain.season.races.get()
    assert change.paired_request_id is None and change.decided_at is None
    assert not user.notifications.exists() and Membership.objects.get() == captain
    client.post(url(captain), post)
    assert ChangeRequest.objects.count() == 1


@pytest.mark.parametrize("full,role_limit", [(True, False), (False, True), (True, True)])
def test_pair_and_limits(client: Client, captain: Membership, full: bool, role_limit: bool) -> None:
    pit = make_membership(captain.team, account=make_account(), game_role="pit_stopper")
    if full:
        Season.objects.filter(pk=captain.season_id).update(max_team_size=2)
    if role_limit:
        RoleLimit.objects.create(season=captain.season, game_role="racer", max_per_team=1)
    token = search(client, captain, Profile("a" * 32, "NewPilot"))
    data = {"action": "join", "token": token}
    client.post(url(captain), data)
    if role_limit:
        client.post(url(captain), {**data, "member_id": pit.pk})
    assert not ChangeRequest.objects.exists()
    assert not MinecraftAccount.objects.filter(uuid="a" * 32).exists()
    outgoing = captain if role_limit else pit
    assert client.post(url(captain), {**data, "member_id": outgoing.pk}).status_code == 302
    join = ChangeRequest.objects.get(kind="join")
    leave = ChangeRequest.objects.get(kind="leave")
    assert join.paired_request == leave and leave.paired_request == join
    assert leave.target_account == outgoing.account and leave.target_user == outgoing.user
    assert join.target_user is None and join.target_account.nickname == "NewPilot"
    assert leave.game_role is None and join.game_role == "racer"
    assert join.created_at == leave.created_at and join.requested_by == leave.requested_by
    assert Membership.objects.count() == 2


def test_standalone_leave(client: Client, captain: Membership) -> None:
    outsider = make_membership(make_team(captain.season), account=make_account())
    expired = make_membership(captain.team, account=make_account(), rebind_deadline_at=now_ts())
    for pk in [outsider.pk, expired.pk, "bad", ""]:
        client.post(url(captain), {"action": "leave", "member_id": pk})
    assert not ChangeRequest.objects.exists()
    data = {"action": "leave", "member_id": captain.pk}
    client.post(url(captain), data)
    page = client.post(url(captain), data)
    assert "уже ожидает решения" in page.text
    request = ChangeRequest.objects.get()
    assert request.kind == "leave" and request.paired_request is None
    assert request.target_user == captain.user and request.target_account == captain.account
    assert Membership.objects.filter(pk=captain.pk, is_captain=True).exists()


@pytest.mark.parametrize(
    "change",
    [
        "ban_user",
        "ban_account",
        "occupied_user",
        "occupied_account",
        "demote",
        "expired",
        "archive",
        "finish",
        "other_race",
        "season",
        "full",
        "role",
        "duplicate",
    ],
)
def test_recheck_on_confirmation(client: Client, captain: Membership, change: str) -> None:
    user = make_user()
    account = make_account(user=user)
    endpoint = url(captain)
    token = search(client, captain, Profile(account.uuid, account.nickname))
    race = captain.season.races.get()
    if change == "ban_user":
        Ban.objects.create(user=user, expires_at=now_ts() + 600)
    elif change == "ban_account":
        Ban.objects.create(account=account, season=captain.season, expires_at=now_ts() + 600)
    elif change == "occupied_user":
        make_membership(make_team(captain.season), user=user)
    elif change == "occupied_account":
        make_membership(make_team(captain.season), account=account)
    elif change == "demote":
        Membership.objects.update(is_captain=False)
    elif change == "expired":
        Membership.objects.update(rebind_deadline_at=now_ts())
    elif change == "archive":
        Race.objects.update(archived_at=1)
    elif change == "finish":
        Race.objects.update(status="finished")
    elif change == "other_race":
        make_race(captain.season, status="running", starts_at=now_ts() - 1)
    elif change == "season":
        Season.objects.update(status="finished")
    elif change == "full":
        Season.objects.update(max_team_size=1)
    elif change == "role":
        RoleLimit.objects.create(season=captain.season, game_role="racer", max_per_team=0)
    else:
        ChangeRequest.objects.create(
            race=race,
            team=make_team(captain.season),
            target_user=user,
            kind="join",
            game_role="racer",
        )
    client.post(endpoint, {"action": "join", "token": token})
    assert not ChangeRequest.objects.filter(team=captain.team).exists()


def test_no_access_for_non_captain_or_wrong_race(client: Client, captain: Membership) -> None:
    endpoint = url(captain)
    for role in ("player", "admin"):
        client.force_login(make_user(role=role))
        assert endpoint not in client.get(reverse("season_detail", args=[captain.season_id])).text
        assert client.get(endpoint).status_code == 302
        client.post(endpoint, {"action": "leave", "member_id": captain.pk})
    client.force_login(captain.user)
    Race.objects.update(status="registration")
    assert endpoint not in client.get(reverse("season_detail", args=[captain.season_id])).text
    assert client.get(endpoint).status_code == 302
    assert not ChangeRequest.objects.exists()


def test_lookup_and_expiry(client: Client, captain: Membership) -> None:
    data = {"action": "search", "nickname": "Pilot", "game_role": "racer"}
    with patch("accounts.services.lookup_minecraft", side_effect=SearchLimitExceeded("limit")):
        assert client.post(url(captain), data).status_code == 429
    token = search(client, captain, Profile("a" * 32, "Pilot"))
    with patch("teams.services.now_ts", return_value=now_ts() + 300):
        client.post(url(captain), {"action": "join", "token": token})
    assert not ChangeRequest.objects.exists()


def test_pair_rollback_and_staff_audit(client: Client, captain: Membership) -> None:
    User.objects.filter(pk=captain.user_id).update(role="helper")
    Season.objects.update(max_team_size=1)
    token = search(client, captain, Profile("f" * 32, "Incoming"))
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        submit_change_request(
            season_id=captain.season_id,
            team_id=captain.team_id,
            race_id=captain.season.races.get().pk,
            user=captain.user,
            member_id=captain.pk,
            token=token,
        )
    assert (
        not ChangeRequest.objects.exists()
        and not MinecraftAccount.objects.filter(uuid="f" * 32).exists()
    )
    token = search(client, captain, Profile("f" * 32, "Incoming"))
    client.post(url(captain), {"action": "join", "member_id": captain.pk, "token": token})
    assert AuditLog.objects.get(object_type="change_request").after["paired_request_id"]


def test_db_constraints(captain: Membership) -> None:
    base = {"team": captain.team, "race": captain.season.races.get(), "kind": "leave"}
    for invalid in [
        {},
        {"target_user": captain.user, "kind": "bad"},
        {"target_user": captain.user, "status": "bad"},
        {"target_user": captain.user, "kind": "join"},
        {"target_user": captain.user, "game_role": "racer"},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            ChangeRequest.objects.create(**(base | invalid))
    existing = ChangeRequest.objects.create(
        **base, target_user=captain.user, target_account=captain.account
    )
    for duplicate in [{"target_user": captain.user}, {"target_account": captain.account}]:
        with pytest.raises(IntegrityError), transaction.atomic():
            ChangeRequest.objects.create(**base, **duplicate)
    existing.status = "rejected"
    existing.save()
    ChangeRequest.objects.create(**base, target_user=captain.user, target_account=captain.account)
