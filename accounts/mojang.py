"""Публичные профили Minecraft Java и адреса текстур скинов."""

import base64
import json
import re
from dataclasses import dataclass
from enum import Enum, auto
from time import monotonic
from typing import Literal

import httpx
from django.core.cache import cache

from core.http import public_target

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
        data = _public_profile(httpx.URL(url))
    except httpx.HTTPError, OSError, ValueError, RecursionError:
        return LookupFailure.UNAVAILABLE
    if data is None:
        return LookupFailure.NOT_FOUND

    return _save_profile(data, kind, value)


def _save_profile(
    data: object, kind: Literal["name", "uuid"], value: str
) -> Profile | LookupFailure:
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

    cache.set(f"mojang:{kind}:{value}", profile)
    return profile


def _public_profile(url: httpx.URL) -> dict | None:
    deadline = monotonic() + _TIMEOUT
    if url.scheme != "https" or url.host not in (
        "api.minecraftservices.com",
        "sessionserver.mojang.com",
    ):
        raise ValueError
    with (
        httpx.Client(trust_env=False, timeout=_TIMEOUT) as client,
        client.stream(
            "GET",
            public_target(url),
            headers={"Host": url.host, "Accept-Encoding": "identity"},
            extensions={"sni_hostname": url.host},
            follow_redirects=False,
        ) as response,
    ):
        if response.status_code in (204, 404):
            return None
        if response.status_code != 200:
            raise ValueError
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError
        data = bytearray()
        for chunk in response.iter_bytes():
            if monotonic() >= deadline or len(data) + len(chunk) > 64 * 1024:
                raise ValueError
            data.extend(chunk)
    profile = json.loads(data)
    if not isinstance(profile, dict):
        raise ValueError
    return profile


def _session_url(uuid: str) -> httpx.URL:
    return httpx.URL(f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid}")


def mention_profile(value: str) -> Profile | None:
    """Разрешаем только проверенный ник или UUID, не создавая аккаунт на сайте."""
    if _NAME.fullmatch(value):
        kind = "name"
        value = value.lower()
        url = httpx.URL(f"https://api.minecraftservices.com/minecraft/profile/lookup/name/{value}")
    elif _UUID.fullmatch(value):
        kind = "uuid"
        value = value.replace("-", "").lower()
        url = _session_url(value)
    else:
        return None
    key = f"mojang:{kind}:{value}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    # Не записываем ошибки в общий кэш успешных поисков.
    retry = f"rules:lookup:{kind}:{value}"
    if cache.get(retry):
        return None
    try:
        data = _public_profile(url)
    except httpx.HTTPError, OSError, ValueError, RecursionError:
        data = {}
    profile = _save_profile(data, kind, value)
    if not isinstance(profile, Profile):
        cache.set(retry, True, timeout=60)
        return None
    if kind == "uuid":
        # Ответ sessionserver уже содержит текстуру.
        skin_url(profile.uuid, session=data)
    return profile


def skin_url(uuid: str, *, session: dict | None = None) -> str | None:
    """Берём из профиля только адрес текстуры официального сервера Minecraft."""
    if not _UUID.fullmatch(uuid):
        return None
    uuid = uuid.replace("-", "").lower()
    key = f"mojang:skin:{uuid}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None

    try:
        data = session if session is not None else _public_profile(_session_url(uuid))
        if data is None or data["id"] != uuid:
            raise ValueError
        encoded = next(prop["value"] for prop in data["properties"] if prop["name"] == "textures")
        textures = json.loads(base64.b64decode(encoded, validate=True))["textures"]
        url = textures["SKIN"]["url"]
        match = re.fullmatch(r"https?://textures\.minecraft\.net/texture/([a-f0-9]{1,64})", url)
    except httpx.HTTPError, OSError, ValueError, KeyError, TypeError, StopIteration, RecursionError:
        match = None
    if not match:
        cache.set(key, "", timeout=60)
        return None

    url = f"https://textures.minecraft.net/texture/{match[1]}"
    cache.set(key, url)
    return url
