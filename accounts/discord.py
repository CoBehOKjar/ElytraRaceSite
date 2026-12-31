"""Уведомления через Discord REST API."""

import math
import time
from enum import StrEnum

import httpx
from django.conf import settings
from django.core.cache import cache


class DeliveryResult(StrEnum):
    SENT = "sent"
    UNKNOWN_CHANNEL = "unknown_channel"
    UNDELIVERABLE = "undeliverable"
    RATE_LIMITED = "rate_limited"
    FAILED = "failed"


_COOLDOWN = "discord:dm:cooldown"
_MAX_WAIT = 5.0


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        try:
            body = response.json()
        except ValueError, RecursionError:
            return None
        if not isinstance(body, dict):
            return None
        value = body.get("retry_after")
    try:
        seconds = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _request(
    client: httpx.Client, path: str, data: dict[str, object] | None = None, *, method: str = "GET"
) -> dict | list | DeliveryResult:
    if data is not None:
        method = "POST"
    route_key = f"{_COOLDOWN}:{path}"
    if cache.get(route_key):
        return DeliveryResult.RATE_LIMITED
    response = client.request(method, path, json=data)
    if response.status_code == 429:
        delay = _retry_after(response)
        if delay is not None and delay <= _MAX_WAIT:
            time.sleep(delay)
            response = client.request(method, path, json=data)
        if response.status_code == 429:
            # При долгом ограничении освобождаем воркер и не шлём новые запросы.
            delay = _retry_after(response)
            if delay:
                global_limit = response.headers.get("X-RateLimit-Global") == "true"
                key = _COOLDOWN if global_limit else route_key
                cache.set(key, True, timeout=min(math.ceil(delay), 86400))
            return DeliveryResult.RATE_LIMITED

    body = response.json()
    if response.is_success and isinstance(body, dict | list):
        return body
    if not isinstance(body, dict):
        return DeliveryResult.FAILED
    if response.status_code == 404 and body.get("code") == 10003:
        return DeliveryResult.UNKNOWN_CHANNEL
    if body.get("code") == 50007:
        return DeliveryResult.UNDELIVERABLE
    return DeliveryResult.FAILED


def _post(client: httpx.Client, path: str, data: dict[str, object]) -> str | DeliveryResult:
    body = _request(client, path, data)
    if isinstance(body, DeliveryResult):
        return body
    object_id = body.get("id") if isinstance(body, dict) else None
    if isinstance(object_id, str) and object_id.isdecimal():
        return object_id
    return DeliveryResult.FAILED


def send_direct_message(discord_id: str, content: str, *, color: int = 0x3AA6C8) -> DeliveryResult:
    token = settings.DISCORD_BOT_TOKEN
    if not token or not discord_id.isdecimal() or not content.strip() or len(content) > 4096:
        return DeliveryResult.FAILED
    if cache.get(_COOLDOWN):
        return DeliveryResult.RATE_LIMITED

    try:
        with _client() as client:
            channel = _post(client, "users/@me/channels", {"recipient_id": discord_id})
            if isinstance(channel, DeliveryResult):
                return channel
            return _send(client, channel, content, color=color)
    except httpx.HTTPError, ValueError, RecursionError:
        # После тайм-аута сообщение уже могло дойти. Повтор создаст дубликат.
        return DeliveryResult.FAILED


def _client() -> httpx.Client:
    return httpx.Client(
        base_url="https://discord.com/api/v10/",
        headers={"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"},
        timeout=5.0,
    )


def _send(
    client: httpx.Client, channel: str, content: str, *, color: int = 0x3AA6C8
) -> DeliveryResult:
    message = _post(
        client,
        f"channels/{channel}/messages",
        {"embeds": [{"description": content, "color": color}], "allowed_mentions": {"parse": []}},
    )
    return message if isinstance(message, DeliveryResult) else DeliveryResult.SENT


_VIEW = 1 << 10
_SEND = 1 << 11
_EMBED_LINKS = 1 << 14
_HISTORY = 1 << 16


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and value.isascii() and value.isdecimal()


def _permissions(client: httpx.Client, discord_id: str) -> list[dict] | None:
    guild = settings.DISCORD_GUILD_ID
    member = _request(client, f"guilds/{guild}/members/{discord_id}")
    if not isinstance(member, dict) or not isinstance(member.get("user"), dict):
        return None
    if member["user"].get("id") != discord_id:
        return None
    return _channel_rules(client, discord_id)


def _channel_rules(client: httpx.Client, discord_id: str) -> list[dict] | None:
    guild = settings.DISCORD_GUILD_ID
    bot = _request(client, "users/@me")
    if not isinstance(bot, dict) or not _valid_id(bot.get("id")) or bot["id"] == discord_id:
        return None
    return [
        {"id": guild, "type": 0, "allow": "0", "deny": str(_VIEW)},
        {"id": discord_id, "type": 1, "allow": str(_VIEW | _HISTORY), "deny": "0"},
        {"id": bot["id"], "type": 1, "allow": str(_VIEW | _SEND | _EMBED_LINKS), "deny": "0"},
    ]


def _private(channel: object, permissions: list[dict]) -> bool:
    if not isinstance(channel, dict):
        return False
    rules = channel.get("permission_overwrites")
    # В ранее созданных каналах право вставки ссылок наследуется от роли бота.
    legacy = permissions[-1] | {"allow": str(_VIEW | _SEND)}
    return (
        _valid_id(channel.get("id"))
        and channel.get("type") == 0
        and channel.get("guild_id") == settings.DISCORD_GUILD_ID
        and channel.get("parent_id") == settings.DISCORD_NOTIFICATION_CATEGORY_ID
        and isinstance(rules, list)
        and len(rules) == len(permissions)
        and all(rule in rules for rule in permissions[:-1])
        and (permissions[-1] in rules or legacy in rules)
    )


def _configured(discord_id: str) -> bool:
    return bool(
        settings.DISCORD_BOT_TOKEN
        and _valid_id(discord_id)
        and _valid_id(settings.DISCORD_GUILD_ID)
        and _valid_id(settings.DISCORD_NOTIFICATION_CATEGORY_ID)
    )


def ensure_private_channel(discord_id: str) -> str | None:
    if not _configured(discord_id) or cache.get(_COOLDOWN):
        return None
    guild = settings.DISCORD_GUILD_ID
    category = settings.DISCORD_NOTIFICATION_CATEGORY_ID
    path = f"guilds/{guild}/channels"
    try:
        with _client() as client:
            permissions = _permissions(client, discord_id)
            if not permissions:
                return None
            channels = _request(client, path)
            if not isinstance(channels, list) or not all(isinstance(c, dict) for c in channels):
                return None
            if not any(
                c.get("id") == category and c.get("type") == 4 and c.get("guild_id") == guild
                for c in channels
            ):
                return None
            # После тайм-аута создания канал уже может существовать в Discord.
            name = f"notifications-{discord_id}"
            for channel in channels:
                if _private(channel, permissions):
                    return channel["id"]
            if any(c.get("name") == name and c.get("parent_id") == category for c in channels):
                return None
            created = _request(
                client,
                path,
                {
                    "type": 0,
                    "name": name,
                    "parent_id": category,
                    "permission_overwrites": permissions,
                },
            )
            return created["id"] if _private(created, permissions) else None
    except httpx.HTTPError, ValueError, RecursionError:
        return None


def _available(client: httpx.Client, discord_id: str, channel_id: str) -> bool:
    permissions = _permissions(client, discord_id)
    if not permissions:
        return False
    channel = _request(client, f"channels/{channel_id}")
    return _private(channel, permissions) and channel["id"] == channel_id


def private_channel_available(discord_id: str, channel_id: str) -> bool:
    if not _configured(discord_id) or not _valid_id(channel_id) or cache.get(_COOLDOWN):
        return False
    try:
        with _client() as client:
            return _available(client, discord_id, channel_id)
    except httpx.HTTPError, ValueError, RecursionError:
        return False


def send_private_message(
    discord_id: str, channel_id: str, content: str, *, color: int = 0x3AA6C8
) -> DeliveryResult:
    if (
        not _configured(discord_id)
        or not _valid_id(channel_id)
        or not content.strip()
        or len(content) > 4096
    ):
        return DeliveryResult.FAILED
    if cache.get(_COOLDOWN):
        return DeliveryResult.RATE_LIMITED
    try:
        with _client() as client:
            if not _available(client, discord_id, channel_id):
                return DeliveryResult.FAILED
            return _send(client, channel_id, content, color=color)
    except httpx.HTTPError, ValueError, RecursionError:
        return DeliveryResult.FAILED


def delete_private_channel(discord_id: str, channel_id: str) -> bool:
    """Удаляем только проверенный канал игрока, даже если он уже покинул сервер."""
    if not _configured(discord_id) or not _valid_id(channel_id) or cache.get(_COOLDOWN):
        return False
    path = f"channels/{channel_id}"
    try:
        with _client() as client:
            channel = _request(client, path)
            if channel is DeliveryResult.UNKNOWN_CHANNEL:
                return True
            if not isinstance(channel, dict) or channel.get("id") != channel_id:
                return False
            rules = _channel_rules(client, discord_id)
            if not rules or not _private(channel, rules):
                return False
            deleted = _request(client, path, method="DELETE")
            return deleted is DeliveryResult.UNKNOWN_CHANNEL or (
                isinstance(deleted, dict) and deleted.get("id") == channel_id
            )
    except httpx.HTTPError, ValueError, RecursionError:
        return False
