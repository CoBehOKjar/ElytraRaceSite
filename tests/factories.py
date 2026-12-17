"""Простые фабрики тестовых данных без внешних библиотек."""

from itertools import count
from typing import Any

from accounts.models import MinecraftAccount, User
from seasons.models import Race, Season
from teams.models import GameRole, Membership, Team, TeamColor

_seq = count(1)


def make_user(**kwargs: Any) -> User:
    n = next(_seq)
    return User.objects.create_user(kwargs.pop("username", f"user{n}"), **kwargs)


def make_account(**kwargs: Any) -> MinecraftAccount:
    n = next(_seq)
    kwargs.setdefault("uuid", f"{n:032x}")
    kwargs.setdefault("nickname", f"Player{n}")
    return MinecraftAccount.objects.create(**kwargs)


def make_season(**kwargs: Any) -> Season:
    kwargs.setdefault("name", f"Season {next(_seq)}")
    kwargs.setdefault("max_teams", 16)
    kwargs.setdefault("max_team_size", 4)
    return Season.objects.create(**kwargs)


def make_race(season: Season, **kwargs: Any) -> Race:
    kwargs.setdefault("name", f"Race {next(_seq)}")
    kwargs.setdefault("starts_at", 1_800_000_000)
    kwargs.setdefault("laps", 3)
    return Race.objects.create(season=season, **kwargs)


def make_team(season: Season, **kwargs: Any) -> Team:
    if "color" not in kwargs:
        used = set(season.teams.values_list("color", flat=True))
        kwargs["color"] = next(c for c in TeamColor.values if c not in used)
    kwargs.setdefault("name", f"Team {next(_seq)}")
    return Team.objects.create(season=season, **kwargs)


def make_membership(team: Team, **kwargs: Any) -> Membership:
    kwargs.setdefault("game_role", GameRole.RACER)
    return Membership.objects.create(season=team.season, team=team, **kwargs)
