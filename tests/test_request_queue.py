from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django_q.models import Schedule

from accounts.models import User
from accounts.services import notification_text
from core.models import AuditLog
from core.services import staff_audit_entries
from core.time import now_ts
from seasons.services import save_with_audit
from teams.models import Ban, ChangeRequest, Membership, RoleLimit
from teams.services import decide_request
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
def helper(client: Client) -> User:
    actor = make_user(role="helper")
    client.force_login(actor)
    return actor


def join_request(*, verification: bool = False) -> ChangeRequest:
    season = make_season(status="running", require_verification=verification)
    race = make_race(season, starts_at=now_ts() - 60, status="running")
    team = make_team(season)
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    player = make_user()
    return ChangeRequest.objects.create(
        race=race,
        team=team,
        kind="join",
        game_role="racer",
        target_user=player,
        target_account=make_account(user=player),
        requested_by=captain,
    )


def pair_request(join: ChangeRequest) -> ChangeRequest:
    captain = join.team.memberships.get(is_captain=True)
    leave = ChangeRequest.objects.create(
        race=join.race,
        team=join.team,
        kind="leave",
        target_user=captain.user,
        target_account=captain.account,
        requested_by=captain.user,
        paired_request=join,
    )
    join.paired_request = leave
    join.save()
    join.race.season.max_team_size = 1
    join.race.season.save()
    return leave


def url(change: ChangeRequest) -> str:
    return reverse("staff:decide_request", args=[change.pk])


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_queue_scope(client: Client, role: str) -> None:
    client.force_login(make_user(role=role))
    join = join_request()
    leave = pair_request(join)
    other = join_request()
    html = client.get(reverse("staff:moderation")).content.decode()
    assert html.index('id="request-queue"') < html.index("<h2>Журнал")
    assert html.count(url(join)) == 1 and url(leave) not in html and url(other) in html
    assert leave.target_account.nickname in html and join.target_account.nickname in html
    season = reverse("season_detail", args=[join.race.season_id])
    page = client.get(season).content.decode()
    assert url(join) in page and url(other) not in page
    assert client.get(url(join)).status_code == 405
    response = client.post(url(join), {"decision": "approve", "season": join.race.season_id})
    assert response.url == season
    assert url(join) not in client.get(season).content.decode()
    assert (
        "Заявка на изменение состава одобрена"
        in client.get(reverse("staff:moderation")).content.decode()
    )


def test_no_player_access(client: Client, helper: User) -> None:
    join = join_request()
    User.objects.filter(pk=helper.pk).update(role="player")
    assert client.post(url(join), {"decision": "approve"}).status_code == 403
    assert (
        url(join)
        not in client.get(reverse("season_detail", args=[join.race.season_id])).content.decode()
    )
    with pytest.raises(PermissionDenied):
        decide_request(actor=helper, request_id=join.pk, decision="approve")


@pytest.mark.parametrize("decision,status", [("approve", "approved"), ("reject", "rejected")])
def test_pair_once(helper: User, decision: str, status: str) -> None:
    join = join_request()
    leave = pair_request(join)
    decide_request(actor=helper, request_id=leave.pk, decision=decision)
    with pytest.raises(ValidationError):
        decide_request(actor=helper, request_id=join.pk, decision="reject")
    assert (
        ChangeRequest.objects.filter(
            status=status, decided_by=helper, decided_at__isnull=False
        ).count()
        == 2
    )
    assert Membership.objects.get(is_captain=True).user == (
        join.target_user if decision == "approve" else join.requested_by
    )
    log = staff_audit_entries().get()
    assert log.actor_user == helper and log.after["paired_request_id"] == leave.pk
    event = join.requested_by.notifications.get()
    assert event.kind == f"request_{status}" and join.race.name in notification_text(event)


@pytest.mark.parametrize(
    "reason",
    ["account", "limit", "size", "ban", "captain", "race", "occupied", "departure", "successor"],
)
def test_stale_request_can_only_be_rejected(helper: User, reason: str) -> None:
    join = join_request()
    season = join.race.season
    if reason == "account":
        join.target_account.user = None
        join.target_account.save()
    elif reason == "limit":
        RoleLimit.objects.create(season=season, game_role="racer", max_per_team=1)
    elif reason == "size":
        season.max_team_size = 1
        season.save()
    elif reason == "ban":
        Ban.objects.create(account=join.target_account, expires_at=now_ts() + 600)
    elif reason == "captain":
        Membership.objects.update(is_captain=False)
    elif reason == "race":
        join.race.status = "registration"
        join.race.save()
    elif reason == "occupied":
        make_membership(make_team(season), account=join.target_account, user=join.target_user)
    elif reason == "departure":
        pair_request(join)
        Membership.objects.update(account=make_account())
    else:
        join.target_account = make_account()
        join.target_user = None
        join.save()
        pair_request(join)
    with pytest.raises(ValidationError):
        decide_request(actor=helper, request_id=join.pk, decision="approve")
    assert not AuditLog.objects.exists() and not join.requested_by.notifications.exists()
    assert not ChangeRequest.objects.exclude(status="pending").exists()
    decide_request(actor=helper, request_id=join.pk, decision="reject")
    assert not ChangeRequest.objects.exclude(status="rejected").exists()


def test_single_join_verification(helper: User) -> None:
    join = join_request(verification=True)
    decide_request(actor=helper, request_id=join.pk, decision="approve")
    member = Membership.objects.get(user=join.target_user)
    assert member.account == join.target_account and member.game_role == join.game_role
    assert Schedule.objects.filter(name=f"rebind:{member.pk}").exists()
    assert join.target_user.notifications.filter(kind="team_added").exists()


def test_single_leave_disbands(helper: User) -> None:
    join = join_request()
    member = Membership.objects.get()
    change = ChangeRequest.objects.create(
        race=join.race,
        team=join.team,
        kind="leave",
        requested_by=member.user,
        target_user=member.user,
        target_account=member.account,
    )
    decide_request(actor=helper, request_id=change.pk, decision="approve")
    assert not Membership.objects.exists() and not ChangeRequest.objects.exists()
    assert AuditLog.objects.get().after["disbanded"]
    assert join.requested_by.notifications.get().kind == "request_approved"


def test_approval_rollback(helper: User) -> None:
    join = join_request()
    pair_request(join)
    with (
        patch("teams.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        decide_request(actor=helper, request_id=join.pk, decision="approve")
    assert Membership.objects.get().user == join.requested_by
    assert not join.target_user.notifications.exists()
    assert ChangeRequest.objects.filter(status="pending").count() == 2


def test_finish_once() -> None:
    actor = make_user(role="organizer")
    join = join_request()
    pair_request(join)
    other = join_request()
    join.race.status = "finished"
    save_with_audit(join.race, actor)
    save_with_audit(join.race, actor)
    assert (
        ChangeRequest.objects.filter(
            status="cancelled", decided_by=None, decided_at=join.race.finished_at
        ).count()
        == 2
    )
    assert ChangeRequest.objects.get(status="pending") == other
    assert join.requested_by.notifications.get().kind == "request_cancelled"
    assert AuditLog.objects.get(object_type="change_request").action == "request_cancelled"
    assert Membership.objects.count() == 2
