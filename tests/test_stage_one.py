"""Проверка этапа 1 с двумя независимыми сессиями и подменой внешних сервисов."""

from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.mojang import Profile
from core.time import now_ts
from tests.factories import make_race, make_season
from tests.test_discord_login import discord_profile, login_via_discord
from tests.test_discord_login import fake_discord as fake_discord


def sign_in_and_link(client: Client, profile: Profile) -> None:
    assert login_via_discord(client).url == reverse("home")
    with patch("accounts.mojang.by_nickname", return_value=profile):
        preview = client.post(reverse("search_minecraft"), {"nickname": profile.nickname})
    assert profile.nickname in preview.text
    result = client.post(
        reverse("link_minecraft"), {"token": preview.context["token"]}, follow=True
    )
    assert "Аккаунт Minecraft привязан." in result.text
    assert profile.nickname in result.text


@pytest.mark.django_db
def test_two_players_complete_season_registration(fake_discord: dict) -> None:
    season = make_season(status="running", max_team_size=2)
    race = make_race(season, starts_at=now_ts(), status="registration")
    detail = reverse("season_detail", args=[season.pk])
    create = reverse("team_create", args=[season.pk])
    first, second = Client(), Client()
    sign_in_and_link(first, Profile("a" * 32, "SkyPilot"))
    data = {"name": "Ветер", "color": "cyan", "game_role": "racer"}
    assert create in first.get(detail).text
    assert first.post(create, data).url == detail
    team = season.teams.get()
    join = reverse("team_join", args=[season.pk, team.pk])
    leave = reverse("team_leave", args=[season.pk, team.pk])
    assert team.memberships.get(is_captain=True).account.nickname == "SkyPilot"

    fake_discord["profile"] = discord_profile(id="90351110224678913", username="second")
    sign_in_and_link(second, Profile("b" * 32, "PitCrew"))
    assert join in second.get(detail).text
    assert (
        "название команды уже занято"
        in second.post(create, data | {"name": "ВЕТЕР", "color": "red"}).text
    )
    assert "цвет команды уже занят" in second.post(create, data | {"name": "Шторм"}).text
    assert second.post(join, {"game_role": "pit_stopper"}).url == detail
    assert "уже состоите" in second.post(create, data | {"name": "Шторм", "color": "red"}).text
    roster = first.get(detail).text
    assert "SkyPilot" in roster and "PitCrew" in roster and leave in roster

    race.status = "running"
    race.save()
    assert "Запись закрыта" in first.post(leave, follow=True).text
    assert team.memberships.count() == 2
    race.status = "registration"
    race.save()
    assert first.post(leave).url == detail
    successor = team.memberships.get()
    assert successor.account.nickname == "PitCrew" and successor.is_captain
    assert successor.game_role == "pit_stopper"
    assert "Капитан" in second.get(detail).text
    assert "Команд пока нет" in second.post(leave, follow=True).text
    assert not season.teams.exists() and not season.memberships.exists()
