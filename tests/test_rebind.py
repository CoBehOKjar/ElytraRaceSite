from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone
from django_q.models import OrmQ, Schedule
from django_q.scheduler import scheduler

from accounts.models import Notification
from accounts.mojang import Profile
from accounts.services import (
    link_minecraft,
    notification_text,
    search_minecraft,
    transfer_minecraft,
)
from seasons.models import Race
from seasons.services import save_with_audit
from teams.models import Membership, Team
from teams.services import (
    deadline_before_start,
    expire_rebind_deadlines,
    resume_rebind,
)
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
def test_rebind_schedule_survives_restart() -> None:
    call_command("schedule_rebind_checks")
    first = Schedule.objects.get()
    call_command("schedule_rebind_checks")
    schedule = Schedule.objects.get()
    assert schedule.pk == first.pk and schedule.next_run == first.next_run
    assert schedule.func == "teams.services.expire_rebind_deadlines"
    assert schedule.schedule_type == Schedule.MINUTES
    assert schedule.minutes == 1 and schedule.repeats == -1
    Schedule.objects.update(next_run=timezone.now() - timedelta(seconds=2))
    scheduler()
    scheduler()
    assert OrmQ.objects.get().func() == schedule.func


def test_expiry_preserves_unexpired_members_and_transfers_captaincy() -> None:
    team = make_team(make_season())
    captain = make_membership(team, user=make_user(), is_captain=True, rebind_deadline_at=100)
    make_membership(team, user=make_user(), rebind_deadline_at=99)
    successor = make_membership(team, user=make_user(), rebind_deadline_at=101)
    manual = make_membership(team, account=make_account())
    with patch("teams.services.now_ts", return_value=100):
        assert expire_rebind_deadlines() == 2
        assert expire_rebind_deadlines() == 0
    successor.refresh_from_db()
    assert successor.is_captain
    assert not Membership.objects.filter(pk=captain.pk).exists()
    assert team.memberships.filter(pk=manual.pk).exists()
    with patch("teams.services.now_ts", return_value=101):
        assert expire_rebind_deadlines() == 1
    assert not Team.objects.filter(pk=team.pk).exists()


def test_expiry_skips_members_waiting_for_finish() -> None:
    member = make_membership(make_team(make_season()), user=make_user())
    assert expire_rebind_deadlines() == 0
    assert Membership.objects.filter(pk=member.pk).exists()


@pytest.mark.parametrize(
    ("hours_to_start", "hours_to_rebind"), [(48, 24), (24, 21), (12, 9), (4, 1), (3, 0), (2, 0)]
)
def test_deadline_before_start(hours_to_start: int, hours_to_rebind: int) -> None:
    now = 1_800_000_000
    assert (
        deadline_before_start(now + hours_to_start * 3600, at=now) == now + hours_to_rebind * 3600
    )


NOW = 1_704_067_200


def make_seat() -> Membership:
    user = make_user(display_name="Sky", timezone="Asia/Tokyo")
    return make_membership(
        make_team(make_season(status="running")), user=user, account=make_account(user=user)
    )


def lose_account(member: Membership) -> None:
    account = member.account
    with patch("accounts.services.now_ts", return_value=NOW):
        transfer_minecraft(
            make_user(),
            Profile(account.uuid, account.nickname),
            {"uuid": account.uuid, "owner_id": member.user_id},
        )


def link_new(member: Membership, at: int) -> None:
    with (
        patch("accounts.services.now_ts", return_value=at),
        patch("accounts.mojang.by_nickname", return_value=Profile("f" * 32, "NewName")),
    ):
        _, token, occupied = search_minecraft(member.user, "NewName")
        assert not occupied
        link_minecraft(member.user, token)


def test_deadline_for_both_recipients_in_local_time() -> None:
    member = make_seat()
    captain = make_user(timezone="Europe/Moscow")
    make_membership(member.team, user=captain, is_captain=True)
    make_race(member.season, starts_at=NOW + 24 * 3600)
    lose_account(member)
    member.refresh_from_db()
    assert member.rebind_deadline_at == NOW + 21 * 3600
    player_text = notification_text(member.user.notifications.get(kind="rebind_required"))
    captain_text = notification_text(captain.notifications.get())
    assert "02.01.2024 06:00 (00:00 МСК)" in player_text
    assert "02.01.2024 00:00" in captain_text
    assert "Sky" in captain_text and member.team.name in captain_text


@pytest.mark.parametrize("status", ["building", "registration"])
def test_elapsed_start_without_running_status(status: str) -> None:
    member = make_seat()
    make_race(member.season, starts_at=NOW - 1, status=status)
    lose_account(member)
    member.refresh_from_db()
    assert member.rebind_deadline_at == NOW + 86400


def test_immediate_removal_notifies_player_and_captain() -> None:
    member = make_seat()
    captain = make_user()
    make_membership(member.team, user=captain, is_captain=True)
    make_race(member.season, starts_at=NOW + 3 * 3600)
    lose_account(member)
    assert not Membership.objects.filter(pk=member.pk).exists()
    assert set(
        Notification.objects.filter(kind="rebind_removed").values_list("user_id", flat=True)
    ) == {member.user_id, captain.pk}


@pytest.mark.parametrize("remaining", [None, 2, 10])
def test_finish_starts_only_new_pending_deadlines(remaining: int | None) -> None:
    member = make_seat()
    old = make_membership(make_team(member.season), user=make_user(), is_captain=True)
    race = make_race(member.season, starts_at=NOW - 60, status="running")
    finish = NOW + 7200
    if remaining:
        make_race(member.season, starts_at=finish + remaining * 3600)
    lose_account(member)
    member.refresh_from_db()
    assert member.account_id is None and member.rebind_deadline_at is None
    assert member.user.notifications.filter(kind="rebind_waiting").count() == 1
    resume_rebind(race.pk, member.pk)
    assert Schedule.objects.count() == 1
    race.status = Race.Status.FINISHED
    with patch("seasons.services.now_ts", return_value=finish):
        save_with_audit(race, make_user(role="organizer"))
    resume_rebind(race.pk, member.pk)
    assert not Schedule.objects.exists()
    old.refresh_from_db()
    assert old.rebind_deadline_at is None and old.account_id is None
    if remaining == 2:
        assert not Membership.objects.filter(pk=member.pk).exists()
    else:
        member.refresh_from_db()
        assert member.rebind_deadline_at == finish + (7 if remaining else 24) * 3600
        assert member.user.notifications.filter(kind="rebind_required").count() == 1


@pytest.mark.parametrize("offset", [86399, 86400, 86401])
def test_relink_checks_deadline_even_before_worker_runs(offset: int) -> None:
    member = make_seat()
    lose_account(member)
    link_new(member, NOW + offset)
    if offset >= 86400:
        assert not Membership.objects.filter(pk=member.pk).exists()
    else:
        member.refresh_from_db()
        assert member.account.nickname == "NewName" and member.rebind_deadline_at is None
        with patch("teams.services.now_ts", return_value=NOW + 86401):
            assert expire_rebind_deadlines() == 0


def test_relink_during_race_cancels_wait() -> None:
    member = make_seat()
    race = make_race(member.season, starts_at=NOW - 10, status="running")
    lose_account(member)
    link_new(member, NOW + 10)
    assert not Schedule.objects.exists()
    race.status = Race.Status.FINISHED
    save_with_audit(race, make_user())
    member.refresh_from_db()
    assert member.account.nickname == "NewName" and member.rebind_deadline_at is None
    assert not member.user.notifications.filter(kind="rebind_required").exists()


def test_worker_resumes_from_finish_time_once() -> None:
    member = make_seat()
    race = make_race(member.season, starts_at=NOW - 10, status="running")
    lose_account(member)
    Race.objects.filter(pk=race.pk).update(status="finished", finished_at=NOW + 600)
    resume_rebind(race.pk, member.pk)
    resume_rebind(race.pk, member.pk)
    member.refresh_from_db()
    assert member.rebind_deadline_at == NOW + 600 + 86400
    assert not Schedule.objects.exists()
    assert member.user.notifications.filter(kind="rebind_required").count() == 1


def test_rebind_after_verified_transfer_and_independent_seasons() -> None:
    member = make_seat()
    second = make_membership(
        make_team(make_season(status="running")), user=member.user, account=member.account
    )
    make_race(second.season, starts_at=NOW + 3601)
    lose_account(member)
    assert not Membership.objects.filter(pk=second.pk).exists()
    new = make_account(user=make_user())
    with patch("accounts.services.now_ts", return_value=NOW + 30):
        transfer_minecraft(
            member.user,
            Profile(new.uuid, new.nickname),
            {"uuid": new.uuid, "owner_id": new.user_id},
        )
    member.refresh_from_db()
    assert member.account == new and member.rebind_deadline_at is None
