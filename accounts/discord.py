"""Личные сообщения через Discord REST API."""

import math
import time
from enum import StrEnum

import httpx
from django.conf import settings
from django.core.cache import cache


class DeliveryResult(StrEnum):
    SENT = "sent"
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


def _post(client: httpx.Client, path: str, data: dict[str, object]) -> str | DeliveryResult:
    """Возвращает ID созданного объекта или причину отказа."""
    route_key = f"{_COOLDOWN}:{path}"
    if cache.get(route_key):
        return DeliveryResult.RATE_LIMITED
    response = client.post(path, json=data)
    if response.status_code == 429:
        delay = _retry_after(response)
        if delay is not None and delay <= _MAX_WAIT:
            time.sleep(delay)
            response = client.post(path, json=data)
        if response.status_code == 429:
            # При долгом ограничении освобождаем воркер и не шлём новые запросы.
            delay = _retry_after(response)
            if delay:
                global_limit = response.headers.get("X-RateLimit-Global") == "true"
                key = _COOLDOWN if global_limit else route_key
                cache.set(key, True, timeout=min(math.ceil(delay), 86400))
            return DeliveryResult.RATE_LIMITED

    body = response.json()
    if not isinstance(body, dict):
        return DeliveryResult.FAILED
    if body.get("code") == 50007:
        return DeliveryResult.UNDELIVERABLE
    object_id = body.get("id")
    if response.is_success and isinstance(object_id, str) and object_id.isdecimal():
        return object_id
    return DeliveryResult.FAILED


def send_direct_message(discord_id: str, content: str) -> DeliveryResult:
    token = settings.DISCORD_BOT_TOKEN
    if not token or not discord_id.isdecimal() or not content.strip() or len(content) > 2000:
        return DeliveryResult.FAILED
    if cache.get(_COOLDOWN):
        return DeliveryResult.RATE_LIMITED

    try:
        with httpx.Client(
            base_url="https://discord.com/api/v10/",
            headers={"Authorization": f"Bot {token}"},
            timeout=5.0,
        ) as client:
            channel = _post(client, "users/@me/channels", {"recipient_id": discord_id})
            if isinstance(channel, DeliveryResult):
                return channel
            message = _post(
                client,
                f"channels/{channel}/messages",
                {"content": content, "allowed_mentions": {"parse": []}},
            )
            if isinstance(message, DeliveryResult):
                return message
            return DeliveryResult.SENT
    except httpx.HTTPError, ValueError, RecursionError:
        # После тайм-аута сообщение уже могло дойти. Повтор создаст дубликат.
        return DeliveryResult.FAILED
