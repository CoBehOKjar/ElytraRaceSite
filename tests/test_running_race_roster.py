"""Переход от открытой записи к заявкам капитана при старте гонки."""

from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.mojang import Profile
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Race
from seasons.services import change_event_status
from teams.models import ChangeRequest, Membership, Team
from teams.services import create_invite
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

CLOSED = "Запись закрыта, пока идёт гонка."


@pytest.fixture
def roster() -> tuple[Membership, Race]:
    season = make_season(status="running")
    race = make_race(season, starts_at=now_ts() - 60, status="registration")
    captain = make_user()
    seat = make_membership(
        make_team(season), user=captain, account=make_account(user=captain), is_captain=True
    )
    return seat, race


def start_race(race: Race) -> None:
    change_event_status(
        actor=make_user(role="organizer"),
        season_id=race.season_id,
        race_id=race.pk,
        status="running",
    )


@pytest.mark.parametrize("mode", ["open", "invite"])
def test_join_form_opened_before_start(
    client: Client, roster: tuple[Membership, Race], mode: str
) -> None:
    captain, race = roster
    team = captain.team
    team.access_mode = mode
    team.save(update_fields=["access_mode"])
    query = {}
    if mode == "invite":
        invite = create_invite(
            season_id=race.season_id, team_id=team.pk, user=captain.user, hours=1
        )
        query["code"] = invite.code
    player = make_user()
    make_account(user=player)
    client.force_login(player)
    detail = reverse("season_detail", args=[race.season_id])
    join = reverse("team_join", args=[race.season_id, team.pk], query=query)
    create = reverse("team_create", args=[race.season_id])
    assert 'name="game_role"' in client.get(join).text
    assert "team-join" in client.get(detail).text

    start_race(race)
    page = client.get(detail).text
    assert CLOSED in page and "team-join" not in page and 'name="code"' not in page
    assert create not in page and "team-requests" not in page
    assert CLOSED in client.get(join).text
    assert CLOSED in client.post(join, {"game_role": "racer"}).text
    assert (
        CLOSED in client.post(create, {"name": "Extra", "color": "blue", "game_role": "racer"}).text
    )
    assert Membership.objects.get() == captain and Team.objects.get() == team
    assert not ChangeRequest.objects.exists()

    make_race(race.season, starts_at=now_ts() + 3600, status="registration")
    assert CLOSED in client.get(join).text
    change_event_status(
        actor=make_user(role="organizer"),
        season_id=race.season_id,
        race_id=race.pk,
        status="finished",
    )
    assert client.post(join, {"game_role": "racer"}).status_code == 302
    assert team.memberships.filter(user=player).exists()


@pytest.mark.parametrize("mode", Team.AccessMode.values)
def test_only_captain_can_request_departure(
    client: Client, roster: tuple[Membership, Race], mode: str
) -> None:
    captain, race = roster
    team = captain.team
    team.access_mode = mode
    team.save(update_fields=["access_mode"])
    player = make_user()
    seat = make_membership(team, user=player, account=make_account(user=player))
    detail = reverse("season_detail", args=[race.season_id])
    leave = reverse("team_leave", args=[race.season_id, team.pk])
    requests = reverse("team_requests", args=[race.season_id, team.pk, race.pk])
    client.force_login(captain.user)
    before = client.get(detail).text
    assert leave in before and requests not in before

    start_race(race)
    data = {"action": "leave", "member_id": seat.pk}
    for user in (player, captain.user):
        client.force_login(user)
        page = client.get(detail).text
        assert leave not in page and CLOSED in page
        assert CLOSED in client.post(leave, follow=True).text
        if user == player:
            assert requests not in page
            client.post(requests, data)
            assert not ChangeRequest.objects.exists()
        else:
            assert requests in page
            form = client.get(requests).text
            assert "Заявка на вход" in form and "Заявка на выход" in form
            assert client.post(requests, data).status_code == 302
    request = ChangeRequest.objects.get()
    assert request.requested_by == captain.user and request.target_user == player
    assert request.status == "pending" and request.kind == "leave"
    assert team.memberships.count() == 2 and team.memberships.get(is_captain=True) == captain


def test_manual_addition_preview_cannot_bypass_requests(
    client: Client, roster: tuple[Membership, Race]
) -> None:
    captain, race = roster
    Team.objects.filter(pk=captain.team_id).update(access_mode="manual")
    client.force_login(captain.user)
    add = reverse("team_add", args=[race.season_id, captain.team_id])
    requests = reverse("team_requests", args=[race.season_id, captain.team_id, race.pk])
    profile = Profile("f" * 32, "SkyPilot")
    data = {"nickname": profile.nickname, "game_role": "racer"}
    with patch("accounts.mojang.by_nickname", return_value=profile):
        token = client.post(add, data).context["token"]
        start_race(race)
        assert CLOSED in client.post(add, {"token": token, "game_role": "racer"}, follow=True).text
        client.post(requests, {"action": "join", "token": token})
        assert not ChangeRequest.objects.exists()
        preview = client.post(requests, {**data, "action": "search"})
        client.post(requests, {"action": "join", "token": preview.context["token"]})
    assert ChangeRequest.objects.get().target_account.uuid == profile.uuid
    assert Membership.objects.get() == captain


@pytest.mark.parametrize("role", ["helper", "organizer", "admin"])
def test_staff_exception_during_race(
    client: Client, roster: tuple[Membership, Race], role: str
) -> None:
    captain, race = roster
    start_race(race)
    staff = make_user(role=role)
    make_account(user=staff)
    client.force_login(staff)
    args = [race.season_id, captain.team_id]
    assert client.post(reverse("team_join", args=args), {"game_role": "racer"}).status_code == 302
    assert captain.team.memberships.filter(user=staff).exists()
    assert client.post(reverse("team_leave", args=args)).status_code == 302
    assert Membership.objects.get() == captain
    assert set(AuditLog.objects.filter(actor_user=staff).values_list("action", flat=True)) == {
        "join",
        "leave",
    }
