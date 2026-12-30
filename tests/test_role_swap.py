from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from core.time import now_ts
from teams.models import GameRole, Membership, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def swap_url(team: Team) -> str:
    return reverse("team_swap_roles", args=[team.season_id, team.pk])


@pytest.fixture
def pair(client: Client) -> tuple[Membership, Membership]:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts() - 60, status="running")
    team = make_team(season)
    captain = make_user()
    racer = make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    player = make_user()
    pit = make_membership(
        team, user=player, account=make_account(user=player), game_role=GameRole.PIT_STOPPER
    )
    client.force_login(captain)
    return racer, pit


def selection(racer: Membership, pit: Membership) -> dict[str, int]:
    return {"racer": racer.pk, "pit_stopper": pit.pk}


@pytest.mark.parametrize("mode", Team.AccessMode.values)
def test_swap_during_race(client: Client, pair: tuple[Membership, Membership], mode: str) -> None:
    racer, pit = pair
    team = racer.team
    team.access_mode = mode
    team.save()
    detail = reverse("season_detail", args=[team.season_id])
    page = client.get(detail).text
    assert swap_url(team) in page
    if mode == Team.AccessMode.INVITE:
        invites = reverse("team_invites", args=[team.season_id, team.pk])
        assert page.index('popovertarget="access-menu"') < page.index(invites)
    assert (
        page.index('class="team-actions"')
        < page.index('popovertarget="access-menu"')
        < page.index('class="role-swap"')
    )
    assert "<span>Замена гонщика</span>" in page
    assert reverse("team_leave", args=[team.season_id, team.pk]) not in page
    snapshot = list(
        team.memberships.order_by("pk").values(
            "pk", "user_id", "account_id", "joined_at", "is_captain", "rebind_deadline_at"
        )
    )
    assert client.post(swap_url(team), selection(racer, pit)).url == detail
    racer.refresh_from_db()
    pit.refresh_from_db()
    assert racer.game_role == GameRole.PIT_STOPPER and pit.game_role == GameRole.RACER
    assert list(team.memberships.order_by("pk").values(*snapshot[0])) == snapshot
    assert not AuditLog.objects.exists()
    client.post(swap_url(team), selection(racer, pit))
    assert racer.user.notifications.get().payload["role"] == "pit_stopper"
    assert pit.user.notifications.get().payload["role"] == "racer"
    assert team.memberships.get(game_role=GameRole.RACER) == pit
    client.post(swap_url(team), selection(pit, racer))
    assert team.memberships.get(game_role=GameRole.RACER) == racer


def test_recheck_captain(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, pit = pair
    url = swap_url(racer.team)
    detail = reverse("season_detail", args=[racer.season_id])
    assert client.get(url).status_code == 405
    assert Client().post(url, selection(racer, pit)).status_code == 302
    assert url in client.get(detail).text
    racer.is_captain = False
    racer.save()
    pit.is_captain = True
    pit.save()
    assert url not in client.get(detail).text
    assert "Только капитан" in client.post(url, selection(racer, pit), follow=True).text
    assert racer.team.memberships.get(game_role=GameRole.RACER) == racer


def test_invalid_selection(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, pit = pair
    other = make_membership(
        make_team(racer.season), account=make_account(), game_role=GameRole.PIT_STOPPER
    )
    teammate = make_membership(racer.team, account=make_account())
    for data in (
        {},
        {"racer": "abc", "pit_stopper": pit.pk},
        selection(racer, racer),
        selection(racer, teammate),
        selection(racer, other),
        selection(pit, racer),
    ):
        client.post(swap_url(racer.team), data)
    client.post(
        reverse("team_swap_roles", args=[make_season().pk, racer.team_id]), selection(racer, pit)
    )
    assert racer.team.memberships.get(game_role=GameRole.PIT_STOPPER) == pit
    other.refresh_from_db()
    assert other.game_role == GameRole.PIT_STOPPER


def test_manual_reserve(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, pit = pair
    reserve = make_membership(racer.team, account=make_account(), game_role=GameRole.PIT_STOPPER)
    client.post(swap_url(racer.team), selection(racer, reserve))
    reserve.refresh_from_db()
    assert reserve.user_id is None and reserve.game_role == GameRole.RACER
    assert racer.team.memberships.filter(game_role=GameRole.PIT_STOPPER).count() == 2


def test_replace_racer_without_account(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, pit = pair
    deadline = now_ts() + 600
    racer.account = None
    racer.rebind_deadline_at = deadline
    racer.save()
    detail = reverse("season_detail", args=[racer.season_id])
    page = client.get(detail).text
    assert "Нет аккаунта Minecraft" in page and str(racer.user) in page
    assert swap_url(racer.team) in page
    client.post(swap_url(racer.team), selection(racer, pit))
    racer.refresh_from_db()
    assert racer.game_role == GameRole.PIT_STOPPER and racer.rebind_deadline_at == deadline
    assert swap_url(racer.team) not in client.get(detail).text
    client.post(swap_url(racer.team), selection(pit, racer))
    assert racer.team.memberships.get(game_role=GameRole.RACER) == pit


@pytest.mark.parametrize("reason", ["account", "nickname", "deadline", "outgoing", "removed"])
def test_selection_became_invalid(
    client: Client, pair: tuple[Membership, Membership], reason: str
) -> None:
    racer, pit = pair
    url = swap_url(racer.team)
    detail = reverse("season_detail", args=[racer.season_id])
    assert url in client.get(detail).text
    data = selection(racer, pit)
    if reason == "account":
        pit.account = None
        pit.save()
    elif reason == "nickname":
        pit.account.nickname = None
        pit.account.save()
    elif reason == "removed":
        pit.delete()
    else:
        member = pit if reason == "deadline" else racer
        member.rebind_deadline_at = now_ts()
        member.save()
    assert url not in client.get(detail).text
    assert "замена недоступна" in client.post(url, data, follow=True).text
    assert racer.team.memberships.get(game_role=GameRole.RACER) == racer


@pytest.mark.parametrize("status", ["soon", "finished", "archived"])
def test_inactive_season(client: Client, pair: tuple[Membership, Membership], status: str) -> None:
    racer, pit = pair
    season = racer.season
    if status == "archived":
        season.archived_at = now_ts()
    else:
        season.status = status
    season.save()
    response = client.post(swap_url(racer.team), selection(racer, pit))
    assert response.status_code == (404 if status == "archived" else 302)
    assert racer.team.memberships.get(game_role=GameRole.RACER) == racer


def test_season_without_races(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, pit = pair
    racer.season.races.update(archived_at=now_ts())
    client.post(swap_url(racer.team), selection(racer, pit))
    assert racer.team.memberships.get(game_role=GameRole.RACER) == pit


def test_staff_captain_audit_and_rollback(
    client: Client, pair: tuple[Membership, Membership]
) -> None:
    racer, pit = pair
    captain = racer.user
    captain.role = "helper"
    captain.save()
    racer.season.status = "soon"
    racer.season.save()
    url = swap_url(racer.team)
    with (
        patch("core.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url, selection(racer, pit))
    assert racer.team.memberships.get(game_role=GameRole.RACER) == racer
    client.post(url, selection(racer, pit))
    audit = AuditLog.objects.get(actor_user=captain, action="swap_roles", object_id=racer.team_id)
    assert audit.before == {"racer_id": racer.pk, "pit_stopper_id": pit.pk}
    assert audit.after == {"racer_id": pit.pk, "pit_stopper_id": racer.pk}


def test_moderator_actions_order(client: Client, pair: tuple[Membership, Membership]) -> None:
    racer, _ = pair
    team = racer.team
    team.access_mode = Team.AccessMode.INVITE
    team.save()
    racer.user.role = "helper"
    racer.user.save()
    page = client.get(reverse("season_detail", args=[team.season_id])).text
    assert page.count('class="team-actions"') == 1
    assert (
        page.index('popovertarget="access-menu"')
        < page.index('class="role-swap"')
        < page.index("btn--sm team-invites")
        < page.index("btn--sm team-requests")
        < page.index("btn--sm team-add")
        < page.index('class="leave-team"')
    )
    assert "team-actions.js" in page
    assert page.split('class="team-actions"')[1].count("<svg") == 6


@pytest.mark.parametrize("mode", ["invite", "open"])
def test_moderator_join_actions(client: Client, mode: str) -> None:
    team = make_team(make_season(status="running"), access_mode=mode)
    client.force_login(make_user(role="helper"))
    page = client.get(reverse("season_detail", args=[team.season_id])).text
    assert page.count('class="team-actions"') == 1
    assert page.index("btn--sm team-add") < page.index("btn--sm team-join")
    assert "<span>Вступить в команду</span>" in page
    if mode == "invite":
        assert f'form="invite-{team.pk}"' in page and f'id="invite-{team.pk}"' in page


def test_swap_notifies_captain_and_both_players_once(
    client: Client, pair: tuple[Membership, Membership]
) -> None:
    captain, pit = pair
    user = make_user()
    racer = make_membership(captain.team, user=user, account=make_account(user=user))
    client.post(swap_url(captain.team), selection(racer, pit))
    event = captain.user.notifications.get()
    assert event.kind == "team_swap" and event.payload["account_id"] == pit.account_id
    assert (
        event.event_key
        == pit.user.notifications.get().event_key
        == user.notifications.get().event_key
    )
