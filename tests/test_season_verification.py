from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import Notification
from accounts.mojang import Profile
from accounts.services import link_minecraft, notification_text, search_minecraft, verify_minecraft
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Race, Season
from seasons.services import save_with_audit
from teams.models import Membership
from teams.services import expire_rebind_deadlines, start_verification_deadline
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("create", [True, False])
def test_season_requires_verified_account_for_self_signup(client: Client, create: bool) -> None:
    season = make_season(status="running", require_verification=True)
    make_race(season, starts_at=now_ts() + 86400, status="registration")
    player = make_user()
    account = make_account(user=player)
    client.force_login(player)
    data = {"game_role": "racer", "verified": "1"}
    if create:
        url = reverse("team_create", args=[season.pk])
        data.update(name="Rocket", color="blue")
    else:
        team = make_team(season)
        url = reverse("team_join", args=[season.pk, team.pk])
    assert "Microsoft" in client.get(url).text
    assert "Microsoft" in client.post(url, data).text
    assert not season.memberships.exists()
    if create:
        assert not season.teams.exists()
    verify_minecraft(player, Profile(account.uuid, account.nickname))
    assert client.post(url, data).url == reverse("season_detail", args=[season.pk])
    assert season.memberships.get().account_id == account.pk


@pytest.mark.parametrize("required", [True, False])
def test_season_admin_cannot_flip_verification(client: Client, required: bool) -> None:
    client.force_login(make_user(role="admin"))
    season = make_season(require_verification=required)
    url = reverse("staff:season_edit", args=[season.pk])
    data = {
        "name": "New",
        "max_teams": 4,
        "max_team_size": 5,
        "points-TOTAL_FORMS": 0,
        "points-INITIAL_FORMS": 0,
    }
    if not required:
        data["require_verification"] = "on"
    assert client.post(url, data).status_code == 302
    season.refresh_from_db()
    assert season.name == "New" and season.require_verification == required


@pytest.mark.parametrize("required", [False, True])
def test_service_and_database_lock_setting(required: bool) -> None:
    season = make_season(require_verification=required)
    actor = make_user(role="organizer")
    season.require_verification = not required
    with pytest.raises(ValidationError, match="только при создании"):
        save_with_audit(season, actor)
    with pytest.raises(IntegrityError, match="season_verification_immutable"), transaction.atomic():
        Season.objects.filter(pk=season.pk).update(require_verification=not required)
    season.refresh_from_db()
    assert season.require_verification == required
    assert not AuditLog.objects.exists()


NOW = 1_800_000_000


def manual_seat(
    *, registered: bool = True, required: bool = True, verified: bool = False
) -> Membership:
    team = make_team(make_season(status="running", require_verification=required))
    captain = make_user()
    make_membership(
        team, user=captain, account=make_account(user=captain, verified=True), is_captain=True
    )
    player = make_user(display_name="Pilot") if registered else None
    account = make_account(user=player, verified=verified)
    return make_membership(team, user=player, account=account, joined_at=NOW)


@pytest.mark.parametrize(("hours", "duration"), [(28, 24), (24, 21), (9, 6), (3, 0), (2, 0)])
def test_manual_deadline_keeps_account_and_notifies_both(hours: int, duration: int) -> None:
    member = manual_seat()
    make_race(member.season, starts_at=NOW + hours * 3600)
    start_verification_deadline(member.pk)
    start_verification_deadline(member.pk)
    captain = member.team.memberships.get(is_captain=True).user
    for player in [member.user, captain]:
        notice = player.notifications.get()
        assert "Microsoft" in notification_text(notice)
        assert notice.kind == ("verification_required" if duration else "verification_removed")
    if duration:
        account_id = member.account_id
        member.refresh_from_db()
        assert (
            member.account_id == account_id and member.rebind_deadline_at == NOW + duration * 3600
        )
    else:
        assert not Membership.objects.filter(pk=member.pk).exists()


@pytest.mark.parametrize(
    "options", [{"registered": False}, {"required": False}, {"verified": True}]
)
def test_no_deadline_when_not_applicable(options: dict) -> None:
    member = manual_seat(**options)
    start_verification_deadline(member.pk)
    member.refresh_from_db()
    assert member.rebind_deadline_at is None
    assert not Notification.objects.exists()


def test_link_starts_clock_for_unregistered_player() -> None:
    member = manual_seat(registered=False)
    player = make_user()
    profile = Profile(member.account.uuid, member.account.nickname)
    with (
        patch("accounts.services.now_ts", return_value=NOW + 86400),
        patch("accounts.mojang.by_nickname", return_value=profile),
    ):
        _, token, occupied = search_minecraft(player, profile.nickname)
        assert not occupied
        link_minecraft(player, token)
    member.refresh_from_db()
    assert member.user == player and member.rebind_deadline_at == NOW + 2 * 86400
    assert set(player.notifications.values_list("kind", flat=True)) == {
        "verification_required",
        "team_added",
    }


@pytest.mark.parametrize("seconds", [86399, 86400, 86401])
def test_verification_checks_deadline_before_worker(seconds: int) -> None:
    member = manual_seat()
    start_verification_deadline(member.pk)
    with patch("accounts.services.now_ts", return_value=NOW + seconds):
        verify_minecraft(member.user, Profile(member.account.uuid, member.account.nickname))
    member.account.refresh_from_db()
    assert member.account.verified
    with patch("teams.services.now_ts", return_value=NOW + 90000):
        assert expire_rebind_deadlines() == 0
    if seconds < 86400:
        member.refresh_from_db()
        assert member.rebind_deadline_at is None
    else:
        assert not Membership.objects.filter(pk=member.pk).exists()


def test_worker_expires_unverified_member() -> None:
    member = manual_seat()
    start_verification_deadline(member.pk)
    with patch("teams.services.now_ts", return_value=NOW + 86400):
        assert expire_rebind_deadlines() == 1
        assert expire_rebind_deadlines() == 0
    assert member.team.memberships.get().is_captain


@pytest.mark.parametrize("verify_early", [True, False])
def test_verification_during_race(verify_early: bool) -> None:
    member = manual_seat()
    race = make_race(member.season, status="running", starts_at=NOW - 1)
    finish = NOW + 1200
    make_race(member.season, starts_at=finish + 7 * 3600)
    start_verification_deadline(member.pk)
    assert member.user.notifications.get().kind == "verification_waiting"
    if verify_early:
        verify_minecraft(member.user, Profile(member.account.uuid, member.account.nickname))
    with patch("seasons.services.now_ts", return_value=finish):
        race.status = Race.Status.FINISHED
        save_with_audit(race, make_user(role="organizer"))
    member.refresh_from_db()
    assert member.account_id and member.rebind_deadline_at == (
        None if verify_early else finish + 4 * 3600
    )
    assert not Schedule.objects.exists()


def test_worker_uses_join_time_for_registered_player_without_deadline() -> None:
    member = manual_seat()
    with patch("teams.services.now_ts", return_value=NOW + 60):
        expire_rebind_deadlines()
        expire_rebind_deadlines()
    member.refresh_from_db()
    assert member.rebind_deadline_at == NOW + 86400
    assert member.user.notifications.get().kind == "verification_required"
