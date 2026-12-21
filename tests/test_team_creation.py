import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from teams.models import Ban, Membership, Team
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db
DATA = {"name": "Элитры", "color": "orange", "game_role": "pit_stopper"}


@pytest.fixture
def entry(client, request):
    user = make_user()
    account = make_account(user=user)
    client.force_login(user)
    season = make_season(require_verification=getattr(request, "param", False), status="running")
    make_race(season, starts_at=now_ts(), status="registration")
    return season, account, reverse("team_create", args=[season.pk])


def test_create_open_team(client, entry):
    season, account, url = entry
    make_team(season, color="blue")
    page = client.get(url).text
    assert page.count('name="color"') == 16
    assert page.count('class="team-color"') == 16
    assert 'value="blue" disabled' in page and "#F9801D" in page
    assert 'maxlength="30"' in page
    detail = reverse("season_detail", args=[season.pk])
    assert url in client.get(detail).text
    response = client.post(url, DATA | {"user": "999"})
    assert response.url == detail
    assert url not in client.get(detail).text
    member = Membership.objects.get()
    assert member.account == account and member.user == account.user and member.season == season
    assert member.is_captain and member.game_role == "pit_stopper"
    assert member.team.access_mode == "open" and member.team.name == DATA["name"]
    assert member.team.color == "orange" and member.team.season == season
    assert "уже состоите" in client.post(url, DATA | {"name": "new", "color": "lime"}).text
    assert season.teams.count() == 2


@pytest.mark.parametrize(
    "changes", [{"name": " "}, {"name": "x" * 31}, {"color": "gold"}, {"game_role": "admin"}, {}]
)
def test_invalid_fields(client, entry, changes):
    season, _, url = entry
    response = client.post(url, DATA | changes if changes else {})
    assert response.context["form"].errors and not season.teams.exists()


def test_uniqueness(client, entry):
    season, _, url = entry
    make_team(season, name="эЛИТРЫ", color="blue")
    assert "название команды уже занято" in client.post(url, DATA).text
    assert "цвет команды уже занят" in client.post(url, DATA | {"name": "X", "color": "blue"}).text
    assert season.teams.count() == 1


def test_separate_seasons(client, entry):
    _, account, url = entry
    team = make_team(make_season(), name=DATA["name"], color=DATA["color"])
    make_membership(team, user=account.user, account=account)
    assert client.post(url, DATA | {"name": "x" * 30, "game_role": "racer"}).status_code == 302


@pytest.mark.parametrize("entry", [True], indirect=True)
def test_access(client, entry):
    season, account, url = entry
    client.logout()
    assert client.post(url, DATA).status_code == 302
    client.force_login(make_user())
    assert "привяжите" in client.post(url, DATA).text
    client.force_login(account.user)
    assert "Microsoft" in client.post(url, DATA).text
    season.status = "finished"
    season.save()
    assert "Запись закрыта" in client.post(url, DATA).text
    season.archived_at = 1
    season.save()
    assert client.post(url, DATA).status_code == 404
    assert not Team.objects.exists()


def test_limit(client, entry):
    season, _, url = entry
    season.max_teams = 1
    season.save()
    make_team(season)
    assert "лимит команд" in client.post(url, DATA).text
    assert season.teams.count() == 1


@pytest.mark.parametrize("by_user", [True, False])
@pytest.mark.parametrize("global_ban", [True, False])
def test_bans(client, entry, by_user, global_ban):
    season, account, url = entry
    Ban.objects.create(
        user=account.user if by_user else None,
        account=None if by_user else account,
        season=None if global_ban else season,
        expires_at=now_ts() + 600,
        reason="ban",
        admin_comment="private-note",
    )
    html = client.post(url, DATA).text
    assert "запрещено" in html and "private-note" not in html
    assert not Team.objects.exists()


def test_inactive_bans_and_audit(client, entry):
    season, account, url = entry
    with pytest.raises(IntegrityError), transaction.atomic():
        Ban.objects.create(expires_at=100)
    for extra in [{"season": make_season()}, {"revoked_at": now_ts()}, {"expires_at": now_ts()}]:
        Ban.objects.create(**({"account": account, "expires_at": now_ts() + 600} | extra))
    user = account.user
    user.role = User.Role.HELPER
    user.save()
    season.status = "finished"
    season.save()
    assert client.post(url, DATA).status_code == 302
    assert (
        AuditLog.objects.get(actor_user=user, object_type="team").object_id == Team.objects.get().pk
    )


def test_account_already_in_roster(entry, client):
    season, account, url = entry
    make_membership(make_team(season), account=account)
    assert "уже состоите" in client.post(url, DATA).text
    assert season.teams.count() == 1


def test_creation_rolls_back_if_audit_fails(entry, client, monkeypatch):
    season, account, url = entry
    user = account.user
    user.role = User.Role.ADMIN
    user.save()

    def fail(**kwargs: object) -> None:
        raise RuntimeError("audit failure")

    monkeypatch.setattr(AuditLog.objects, "create", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        client.post(url, DATA)
    assert not season.teams.exists()
    assert not season.memberships.exists()


@pytest.mark.parametrize("mode", Team.AccessMode.values)
def test_create_with_access(client: Client, entry: tuple, mode: str) -> None:
    season, _, url = entry
    assert client.get(url).text.count('name="access_mode"') == 3
    assert client.post(url, DATA | {"access_mode": mode}).status_code == 302
    assert season.teams.get().access_mode == mode


def test_reject_invalid_access(client: Client, entry: tuple) -> None:
    season, _, url = entry
    assert client.post(url, DATA | {"access_mode": "secret"}).status_code == 200
    assert not season.teams.exists()
