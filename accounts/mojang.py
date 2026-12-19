"""Публичные профили Minecraft Java. Сохраняем в кэше только ник и UUID."""

import re
from dataclasses import dataclass
from enum import Enum, auto
from typing import Literal

import httpx
from django.core.cache import cache

_NAME = re.compile(r"[A-Za-z0-9_]{1,16}")
_UUID = re.compile(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_TIMEOUT = 5.0


@dataclass(frozen=True)
class Profile:
    uuid: str
    nickname: str


class LookupFailure(Enum):
    INVALID = auto()
    NOT_FOUND = auto()
    UNAVAILABLE = auto()


def by_nickname(nickname: str) -> Profile | LookupFailure:
    nickname = nickname.strip()
    if not _NAME.fullmatch(nickname):
        return LookupFailure.INVALID
    return _lookup(
        "name",
        nickname.lower(),
        f"https://api.minecraftservices.com/minecraft/profile/lookup/name/{nickname}",
    )


def by_uuid(uuid: str) -> Profile | LookupFailure:
    if not _UUID.fullmatch(uuid):
        return LookupFailure.INVALID
    uuid = uuid.replace("-", "").lower()
    return _lookup(
        "uuid",
        uuid,
        f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid}",
    )


def _lookup(kind: Literal["name", "uuid"], value: str, url: str) -> Profile | LookupFailure:
    key = f"mojang:{kind}:{value}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    try:
        response = httpx.get(url, timeout=_TIMEOUT)
        if response.status_code in (204, 404):
            return LookupFailure.NOT_FOUND
        if response.status_code != 200:
            return LookupFailure.UNAVAILABLE
        data = response.json()
    except httpx.HTTPError, ValueError, RecursionError:
        return LookupFailure.UNAVAILABLE

    if not isinstance(data, dict):
        return LookupFailure.UNAVAILABLE
    uuid, name = data.get("id"), data.get("name")
    if not isinstance(uuid, str) or not _UUID.fullmatch(uuid):
        return LookupFailure.UNAVAILABLE
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return LookupFailure.UNAVAILABLE
    profile = Profile(uuid.replace("-", "").lower(), name)
    actual = profile.uuid if kind == "uuid" else profile.nickname.lower()
    if actual != value:
        return LookupFailure.UNAVAILABLE

    cache.set(key, profile)
    return profile
