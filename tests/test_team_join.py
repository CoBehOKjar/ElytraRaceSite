import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Ban, GameRole
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db
DATA = {"game_role": "racer"}


def join_url(team):
    return reverse("team_join", args=[team.season_id, team.pk])


@pytest.fixture
def entry(client, request):
    season = make_season(
        require_verification=getattr(request, "param", False),
        status="running",
        max_teams=1,
        max_team_size=2,
    )
    make_race(season, status="registration", starts_at=now_ts())
    team = make_team(season)
    captain = make_user()
    make_membership(team, user=captain, account=make_account(user=captain), is_captain=True)
    user = make_user()
    account = make_account(user=user)
    client.force_login(user)
    return team, account


@pytest.mark.parametrize("role", GameRole.values)
def test_join_last_seat_when_team_limit_reached(client, entry, role):
    team, account = entry
    detail = reverse("season_detail", args=[team.season_id])
    url = join_url(team)
    assert url in client.get(detail).text
    page = client.get(url).text
    assert "Гонщик" in page and "Питстопер" in page
    assert client.post(url, {"game_role": role, "is_captain": "1", "user": "999"}).url == detail
    member = team.memberships.get(user=account.user)
    assert not account.user.notifications.exists()
    assert not team.memberships.get(is_captain=True).user.notifications.exists()
    assert member.account == account and not member.is_captain and member.game_role == role
    assert member.season == team.season and team.memberships.filter(is_captain=True).count() == 1
    assert url not in client.get(detail).text
    assert "уже состоите" in client.post(url, DATA).text


@pytest.mark.parametrize("mode", ["manual", "invite"])
def test_mode_change_after_form_opened(client, entry, mode):
    team, _ = entry
    assert 'name="game_role"' in client.get(join_url(team)).text
    team.access_mode = mode
    team.save()
    page = client.get(reverse("season_detail", args=[team.season_id])).text
    assert f'href="{join_url(team)}"' not in page
    assert ('name="code"' in page) == (mode == "invite")
    assert "вступление в эту команду закрыто" in client.post(join_url(team), DATA).text
    assert team.memberships.count() == 1


def test_last_seat_taken(client, entry):
    team, _ = entry
    client.get(join_url(team))
    make_membership(team, account=make_account())
    assert "нет свободных мест" in client.post(join_url(team), DATA).text
    assert join_url(team) not in client.get(reverse("season_detail", args=[team.season_id])).text
    assert team.memberships.count() == 2


@pytest.mark.parametrize("field", ["user", "account"])
def test_existing_membership(client, entry, field):
    team, account = entry
    season = team.season
    season.max_teams = 2
    season.save()
    make_membership(make_team(season), **{field: account.user if field == "user" else account})
    assert "уже состоите" in client.post(join_url(team), DATA).text
    assert team.memberships.count() == 1


def test_guest_csrf_and_invalid_input(client, entry):
    team, account = entry
    url = join_url(team)
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(account.user)
    assert secure.post(url, DATA).status_code == 403
    for data in ({}, {"game_role": "captain"}):
        assert client.post(url, data).context["form"].errors
    client.logout()
    assert client.post(url, DATA).status_code == 302
    client.force_login(make_user())
    assert "привяжите" in client.post(url, DATA).text
    assert team.memberships.count() == 1


def test_season_boundaries(client, entry):
    team, account = entry
    other = make_team(make_season())
    make_membership(other, user=account.user, account=account)
    wrong = reverse("team_join", args=[other.season_id, team.pk])
    assert client.post(wrong, DATA).status_code == 404
    assert client.post(join_url(team), DATA).status_code == 302


@pytest.mark.parametrize("field", ["user", "account"])
def test_ban(client, entry, field):
    team, account = entry
    Ban.objects.create(
        expires_at=now_ts() + 600, **{field: account.user if field == "user" else account}
    )
    assert "запрещено" in client.post(join_url(team), DATA).text
    assert team.memberships.count() == 1


@pytest.mark.parametrize("entry", [True], indirect=True)
def test_verification_registration_and_audit(client, entry):
    team, account = entry
    season = team.season
    url = join_url(team)
    assert "Microsoft" in client.post(url, DATA).text
    account.verified = True
    account.save()
    season.races.update(status="running")
    assert "Запись закрыта" in client.post(url, DATA).text
    user = account.user
    user.role = User.Role.HELPER
    user.save()
    assert client.post(url, DATA).status_code == 302
    assert (
        AuditLog.objects.get(actor_user=user, action="join").object_id
        == team.memberships.get(user=user).pk
    )
