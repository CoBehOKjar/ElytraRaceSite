from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse

from accounts.models import Notification, User
from accounts.mojang import Profile
from accounts.services import notification_text
from core.models import AuditLog
from core.time import now_ts
from teams.models import Ban, Membership, Team
from teams.services import has_active_ban, issue_ban, revoke_ban
from tests.factories import make_account, make_membership, make_season, make_team, make_user

pytestmark = pytest.mark.django_db


def test_season_ban_matches_either_identity_until_exact_expiry() -> None:
    season = make_season()
    user = make_user()
    account = make_account(user=user)
    Ban.objects.create(season=season, user=user, account=account, expires_at=100, reason="test")
    with patch("teams.services.now_ts", return_value=99):
        assert has_active_ban(season, user, make_account())
        assert has_active_ban(season, None, account)
        assert not has_active_ban(season, None, make_account())
        assert not has_active_ban(make_season(), user, account)
    with patch("teams.services.now_ts", return_value=100):
        assert not has_active_ban(season, user, account)


@pytest.fixture
def helper(client: Client) -> User:
    actor = make_user(role="helper")
    client.force_login(actor)
    return actor


def captain(team: Team) -> Membership:
    user = make_user()
    return make_membership(team, user=user, account=make_account(user=user), is_captain=True)


def member_url(member: Membership) -> str:
    return reverse("staff:ban_member", args=[member.season_id, member.team_id, member.pk])


def test_issue_from_roster_and_lift_from_log(client: Client, helper: User) -> None:
    team = make_team(make_season())
    leader = captain(team)
    player = make_user()
    account = make_account(user=player)
    member = make_membership(team, user=player, account=account)
    other = make_membership(make_team(make_season()), user=player, account=account, is_captain=True)
    url = member_url(member)
    assert url in client.get(reverse("season_detail", args=[team.season_id])).text
    assert account.nickname in client.get(url).text
    data = {
        "scope": team.season_id,
        "reason": "<spam>",
        "admin_comment": "private",
        "days": 2,
        "hours": 3,
    }
    assert client.post(url, data).status_code == 302
    ban = Ban.objects.get()
    assert ban.user == player and ban.account == account and ban.season == team.season
    assert ban.issued_by == helper and ban.expires_at - ban.created_at == 51 * 3600
    assert ban.admin_comment == "private" and ban.reason == "<spam>"
    assert not Membership.objects.filter(pk=member.pk).exists()
    assert Membership.objects.filter(pk=other.pk).exists()
    notice = Notification.objects.get(user=leader.user)
    assert notice.user == leader.user and account.nickname in notification_text(notice)
    assert "private" not in str(notice.payload)
    log = AuditLog.objects.get(action="ban", actor_user=helper, object_id=ban.pk)
    assert log.after["removed"][0]["membership_id"] == member.pk
    revoke = reverse("staff:unban", args=[ban.pk])
    page = client.get(reverse("staff:moderation")).text
    assert revoke in page and "private" not in page and "&lt;spam&gt;" in page
    assert client.get(revoke).status_code == 405
    assert client.post(revoke).status_code == 302
    ban.refresh_from_db()
    assert ban.revoked_by == helper and ban.revoked_at
    assert revoke not in client.get(reverse("staff:moderation")).text
    assert not has_active_ban(team.season, player, account)
    assert not Membership.objects.filter(pk=member.pk).exists()
    client.post(revoke)
    assert AuditLog.objects.filter(action="unban", actor_user=helper, object_id=ban.pk).count() == 1


def test_global_ban_and_captain_notifications(helper: User) -> None:
    player = captain(make_team(make_season()))
    successor = make_membership(player.team, user=make_user())
    alone = make_membership(make_team(make_season()), user=player.user, is_captain=True)
    manual_team = make_team(make_season())
    leader = captain(manual_team)
    make_membership(manual_team, account=player.account)
    archive = make_membership(
        make_team(make_season(archived_at=1)),
        user=player.user,
        account=player.account,
        is_captain=True,
    )
    ban = issue_ban(actor=helper, member=player, season_id=None, hours=12, reason="test")
    assert ban.season is None
    assert not Team.objects.filter(pk=alone.team_id).exists()
    assert player.team.memberships.get(is_captain=True) == successor
    assert manual_team.memberships.get() == leader
    assert Membership.objects.get(user=player.user) == archive
    assert set(Notification.objects.values_list("user_id", flat=True)) == {
        successor.user_id,
        player.user_id,
        leader.user_id,
    }
    assert len(AuditLog.objects.get().after["removed"]) == 3


@pytest.mark.parametrize("linked", [True, False])
def test_user_without_uuid(helper: User, linked: bool) -> None:
    user = make_user()
    account = make_account(user=user, uuid=None) if linked else None
    member = make_membership(make_team(make_season()), user=user, is_captain=True)
    ban = issue_ban(actor=helper, member=member, season_id=member.season_id, hours=1, reason="a")
    assert ban.user == user and ban.account == account
    assert has_active_ban(member.season, user, make_account())


def test_uuid_nickname_and_independent_bans(client: Client, helper: User) -> None:
    url = reverse("staff:ban")
    assert url in client.get(reverse("staff:moderation")).text
    assert "UUID" in client.get(url).text
    uuid = "ABCDEF00-0000-0000-0000-000000000001"
    data = {"scope": "global", "target": uuid, "hours": 1, "reason": "a"}
    assert client.post(url, data).status_code == 302
    first = Ban.objects.get()
    assert first.account.uuid == uuid.lower().replace("-", "") and first.user is None
    user = make_user()
    account = first.account
    account.user = user
    account.save()
    with patch("accounts.mojang.by_nickname", return_value=Profile(account.uuid, "Owl")):
        assert client.post(url, {**data, "target": "Owl"}).status_code == 302
    second = Ban.objects.exclude(pk=first.pk).get()
    assert second.user == user and second.account == account
    revoke_ban(actor=helper, ban_id=second.pk)
    assert has_active_ban(make_season(), user, account)
    revoke_ban(actor=helper, ban_id=first.pk)
    assert not has_active_ban(make_season(), user, account)


def test_ban_permissions_and_expiry(client: Client, helper: User) -> None:
    member = captain(make_team(make_season()))
    ban = Ban.objects.create(account=member.account, expires_at=now_ts())
    with pytest.raises(ValidationError):
        revoke_ban(actor=helper, ban_id=ban.pk)
    User.objects.filter(pk=helper.pk).update(role="player")
    with pytest.raises(PermissionDenied):
        issue_ban(actor=helper, member=member, season_id=None, hours=1, reason="a")
    with pytest.raises(PermissionDenied):
        revoke_ban(actor=helper, ban_id=ban.pk)
    for url in (member_url(member), reverse("staff:ban"), reverse("staff:unban", args=[ban.pk])):
        assert client.post(url).status_code == 403
    assert not AuditLog.objects.exists()


def test_invalid_or_archived(client: Client, helper: User) -> None:
    member = captain(make_team(make_season(archived_at=1)))
    data = {"target": "a" * 32, "scope": "global", "days": 1, "reason": "a"}
    assert client.post(member_url(member), data).status_code == 404
    for changes in (
        {"days": 0},
        {"hours": -1},
        {"reason": "  "},
        {"scope": member.season_id},
        {"scope": ""},
        {"target": "???"},
    ):
        response = client.post(reverse("staff:ban"), {**data, **changes})
        assert response.context["form"].errors
    assert not Ban.objects.exists()


def test_atomic_rollback(helper: User) -> None:
    member = captain(make_team(make_season()))
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        issue_ban(actor=helper, member=member, season_id=None, hours=1, reason="a")
    assert not Ban.objects.exists() and not Notification.objects.exists()
    assert Membership.objects.filter(pk=member.pk).exists()
    ban = Ban.objects.create(account=member.account, expires_at=now_ts() + 600)
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        revoke_ban(actor=helper, ban_id=ban.pk)
    ban.refresh_from_db()
    assert ban.revoked_at is None and ban.revoked_by is None


def test_manual_member_ban_and_stale_submission(client: Client, helper: User) -> None:
    team = make_team(make_season())
    leader = captain(team)
    player = make_membership(team, account=make_account())
    url = member_url(player)
    data = {"scope": "global", "hours": 3, "reason": "test"}
    assert client.post(url, data).status_code == 302
    assert client.post(url, data).status_code == 404
    ban = Ban.objects.get()
    assert ban.user is None and ban.account == player.account
    assert Notification.objects.get().user == leader.user
    assert AuditLog.objects.count() == 1
    assert has_active_ban(team.season, None, player.account)
    assert not has_active_ban(team.season, None, make_account())


def test_ban_lookup_rate_limit(client: Client, helper: User) -> None:
    from accounts.services import SearchLimitExceeded

    with patch("accounts.services._count_search", side_effect=SearchLimitExceeded("limit")):
        for target in ("Pilot", "a" * 32):
            data = {"scope": "global", "target": target, "hours": 1, "reason": "test"}
            assert client.post(reverse("staff:ban"), data).status_code == 429
    assert not Ban.objects.exists()


def test_profile_lists_only_matching_active_bans(client: Client) -> None:
    player = make_user(timezone="Europe/Moscow")
    account = make_account(user=player)
    season = make_season(name="Sky <Cup>")
    at = 1800000000
    Ban.objects.create(
        account=account,
        season=season,
        expires_at=at + 300,
        reason="<script>test</script>",
        admin_comment="staff secret",
    )
    longest = Ban.objects.create(user=player, expires_at=at + 90061, reason="global reason")
    Ban.objects.create(user=player, expires_at=at, reason="expired reason")
    Ban.objects.create(
        user=player, expires_at=at + 99999, revoked_at=at - 1, reason="revoked reason"
    )
    Ban.objects.create(account=make_account(), expires_at=at + 99999, reason="other reason")
    client.force_login(player)
    with patch("teams.services.now_ts", return_value=at):
        html = client.get(reverse("profile")).text
        assert html.count('id="ban-clock"') == 1
        assert 'id="ban-clock">25:01:01' in html
        assert 'class="btn btn--danger" type="button" popovertarget="profile-bans"' in html
        assert html.count("data-ban-remaining=") == 2
        assert "Sky &lt;Cup&gt;" in html and "Все сезоны" in html
        assert "global reason" in html and "&lt;script&gt;" in html
        for secret in ("staff secret", "expired reason", "revoked reason", "other reason"):
            assert secret not in html
        revoke_ban(actor=make_user(role="helper"), ban_id=longest.pk)
        assert 'id="ban-clock">00:05:00' in client.get(reverse("profile")).text
    with patch("teams.services.now_ts", return_value=at + 300):
        assert "profile-bans" not in client.get(reverse("profile")).text


def test_ban_notification_without_team(client: Client, helper: User) -> None:
    user = make_user()
    account = make_account(user=user)
    issue_ban(
        actor=helper,
        profile=Profile(account.uuid, account.nickname),
        season_id=None,
        reason="a",
        admin_comment="secret",
        hours=1,
    )
    event = user.notifications.get()
    assert event.kind == "ban_issued" and "Вам выдан бан" in notification_text(event)
    assert "secret" not in str(event.payload)
    client.force_login(user)
    assert "secret" not in client.get(reverse("profile")).text


def test_disbanded_captain_gets_one_combined_notice(helper: User) -> None:
    player = captain(make_team(make_season()))
    second = make_membership(make_team(make_season()), user=player.user, is_captain=True)
    issue_ban(actor=helper, member=player, season_id=None, reason="test", hours=1)
    notice = player.user.notifications.get()
    assert notice.kind == "ban_removed_from_teams"
    text = notification_text(notice)
    assert player.team.name in text and second.team.name in text and "исключили" in text


def test_kick_notifies_player_in_transaction(helper: User) -> None:
    from teams.services import kick_member

    player = captain(make_team(make_season()))
    params = {"season_id": player.season_id, "team_id": player.team_id, "member_id": player.pk}
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        kick_member(actor=helper, **params)
    assert not Notification.objects.exists()
    kick_member(actor=helper, **params)
    notice = player.user.notifications.get()
    assert notice.kind == "team_kicked" and player.team.name in notification_text(notice)
