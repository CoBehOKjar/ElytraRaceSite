"""Этап 2. Три независимые сессии, внешние сервисы заменены тестовыми ответами."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import Notification
from accounts.mojang import Profile
from core.time import now_ts
from tests.factories import make_race, make_season
from tests.test_discord_login import discord_profile, login_via_discord
from tests.test_discord_login import fake_discord as fake_discord
from tests.test_minecraft_verification import CALLBACK, mock_profile, occupied_search, start
from tests.test_stage_one import sign_in_and_link


@pytest.mark.django_db
@override_settings(MICROSOFT_CLIENT_ID="test-client", MICROSOFT_CLIENT_SECRET="test-secret")
def test_three_players_keep_seats_after_transfer(
    fake_discord: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    season = make_season(status="running", max_teams=1, max_team_size=3)
    race = make_race(season, starts_at=now_ts() + 12 * 3600, status="registration")
    season.role_limits.create(game_role="racer", max_per_team=1)
    detail = reverse("season_detail", args=[season.pk])
    captain, previous, owner = Client(), Client(), Client()
    sign_in_and_link(captain, Profile("a" * 32, "SkyPilot"))
    fake_discord["profile"] = discord_profile(id="90351110224678913", username="second")
    sign_in_and_link(previous, Profile("b" * 32, "PitCrew"))
    fake_discord["profile"] = discord_profile(id="90351110224678914", username="third")
    assert login_via_discord(owner).url == reverse("home")

    create = reverse("team_create", args=[season.pk])
    data = {"name": "Ветер", "color": "blue", "game_role": "racer", "access_mode": "invite"}
    assert captain.post(create, data).url == detail
    team = season.teams.get()
    args = [season.pk, team.pk]
    captain.post(reverse("team_invites", args=args), {"request_id": uuid4(), "hours": 24})
    invite = team.invites.get()
    join = reverse("team_join", args=args)
    link = f"{join}?code={invite.code}"
    assert previous.post(link, {"game_role": "pit_stopper"}).url == detail
    assert not Notification.objects.exists()
    seat = team.memberships.get(is_captain=False)
    account = seat.account
    edits = {"name": "Шторм", "color": "red"}
    assert captain.post(reverse("team_edit", args=args), edits).url == detail
    team.refresh_from_db()
    assert team.name == "Шторм" and team.color == "red"

    state = start(owner, occupied_search(owner, account))
    with monkeypatch.context() as ms:
        mock_profile(ms, account.uuid, account.nickname)
        assert owner.get(CALLBACK, {"code": "test-code", "state": state}).url == reverse("profile")
    seat.refresh_from_db()
    account.refresh_from_db()
    assert account.verified and account.user_id != seat.user_id
    assert seat.account is None and seat.rebind_deadline_at == race.starts_at - 3 * 3600
    assert Notification.objects.filter(user=seat.user, kind="rebind_required").exists()
    assert "Нет свободных мест для роли" in owner.post(link, {"game_role": "racer"}).text
    assert owner.post(link, {"game_role": "pit_stopper"}).url == detail

    replacement = Profile("c" * 32, "NewCrew")
    with patch("accounts.mojang.by_nickname", return_value=replacement):
        preview = previous.post(reverse("search_minecraft"), {"nickname": replacement.nickname})
    previous.post(reverse("link_minecraft"), {"token": preview.context["token"]})
    seat.refresh_from_db()
    assert seat.account.uuid == replacement.uuid and seat.rebind_deadline_at is None
    assert seat.team_id == team.pk and seat.game_role == "pit_stopper"
    assert team.memberships.get(account=account).user_id == account.user_id
    assert team.memberships.count() == 3
    for player in (captain, previous, owner):
        page = player.get(detail).text
        assert all(text in page for text in ("Шторм", "SkyPilot", "PitCrew", "NewCrew"))
    access = reverse("team_access", args=args)
    for mode in ("manual", "open", "invite"):
        assert captain.post(access, {"access_mode": mode}).url == detail
    assert "Приглашение недействительно" in owner.get(link).text
