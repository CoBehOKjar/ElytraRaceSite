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


def _skin_profile(uuid: str) -> dict:
    deadline = monotonic() + _TIMEOUT
    url = httpx.URL(f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid}")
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
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError
        data = bytearray()
        for chunk in response.iter_bytes():
            if monotonic() >= deadline or len(data) + len(chunk) > 64 * 1024:
                raise ValueError
            data.extend(chunk)
    return json.loads(data)


def skin_url(uuid: str) -> str | None:
    """Берём из профиля только адрес текстуры официального сервера Minecraft."""
    if not _UUID.fullmatch(uuid):
        return None
    uuid = uuid.replace("-", "").lower()
    key = f"mojang:skin:{uuid}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None

    try:
        data = _skin_profile(uuid)
        if data["id"] != uuid:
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
