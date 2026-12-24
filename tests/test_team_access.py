import pytest
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from core.time import now_ts
from teams.models import Membership, Team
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
def entry(client: Client) -> tuple[Team, Membership, str, str]:
    season = make_season(status="running")
    make_race(season, starts_at=now_ts() - 60, status="running")
    team = make_team(season)
    user = make_user()
    captain = make_membership(team, user=user, account=make_account(user=user), is_captain=True)
    client.force_login(user)
    return (
        team,
        captain,
        reverse("team_access", args=[season.pk, team.pk]),
        reverse("season_detail", args=[season.pk]),
    )


def test_modes_during_race(client: Client, entry: tuple) -> None:
    team, captain, url, detail = entry
    page = client.get(detail).text
    assert url in page and reverse("team_leave", args=[team.season_id, team.pk]) not in page
    assert 'popovertarget="access-menu"><span>Доступ</span>' in page
    assert page.count('type="submit" name="access_mode"') == 3
    for mode in ("invite", "manual", "open"):
        assert client.post(url, {"access_mode": mode}).url == detail
        team.refresh_from_db()
        assert team.access_mode == mode
        page = client.get(detail).text
        assert f'name="access_mode" value="{mode}" aria-pressed="true"' in page
        assert (reverse("team_invites", args=[team.season_id, team.pk]) in page) == (
            mode == "invite"
        )
        assert team.get_access_mode_display() in Client().get(detail).text
        assert team.memberships.get() == captain
    assert not AuditLog.objects.exists()


def test_only_current_captain(client: Client, entry: tuple) -> None:
    team, captain, url, detail = entry
    assert url not in Client().get(detail).text
    assert Client().post(url, {"access_mode": "manual"}).status_code == 302
    assert client.get(url).status_code == 405
    assert url in client.get(detail).text
    captain.is_captain = False
    captain.save()
    user = make_user()
    make_membership(team, user=user, account=make_account(user=user), is_captain=True)
    assert url not in client.get(detail).text
    assert "Только капитан" in client.post(url, {"access_mode": "manual"}, follow=True).text
    client.force_login(user)
    assert url in client.get(detail).text
    team.refresh_from_db()
    assert team.access_mode == "open"


def test_invalid_or_wrong_team(client: Client, entry: tuple) -> None:
    team, _, url, _ = entry
    other = make_team(team.season)
    for season_id, team_id in [(team.season_id, other.pk), (make_season().pk, team.pk)]:
        client.post(reverse("team_access", args=[season_id, team_id]), {"access_mode": "manual"})
    for data in ({}, {"access_mode": "bad"}):
        assert "допустимый режим" in client.post(url, data, follow=True).text
    assert not Team.objects.exclude(access_mode="open").exists()


def test_season_ended(client: Client, entry: tuple) -> None:
    team, _, url, detail = entry
    season = team.season
    season.status = "finished"
    season.save()
    assert url not in client.get(detail).text
    assert "в идущем сезоне" in client.post(url, {"access_mode": "invite"}, follow=True).text
    season.archived_at = now_ts()
    season.save()
    assert client.post(url, {"access_mode": "invite"}).status_code == 404
    team.refresh_from_db()
    assert team.access_mode == "open"


def test_staff_captain_audit(client: Client, entry: tuple) -> None:
    team, captain, url, _ = entry
    captain.user.role = "helper"
    captain.user.save()
    for _ in range(2):
        client.post(url, {"access_mode": "invite"})
    log = AuditLog.objects.get(actor_user=captain.user, object_id=team.pk, object_type="team")
    assert log.before == {"access_mode": "open"}
    assert log.after == {"access_mode": "invite"}
