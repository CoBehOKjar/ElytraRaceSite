"""Бизнес-логика игроков."""

from collections.abc import Mapping
from typing import Any

from accounts.models import User

DISCORD_CDN = "https://cdn.discordapp.com"


def discord_avatar_url(profile: Mapping[str, Any]) -> str:
    """Адрес аватара из профиля Discord (/users/@me), а без своего аватара — стандартного."""
    user_id = str(profile["id"])
    avatar = profile.get("avatar")
    if avatar:
        return f"{DISCORD_CDN}/avatars/{user_id}/{avatar}.png?size=128"
    discriminator = str(profile.get("discriminator") or "0")
    if discriminator != "0":
        return f"{DISCORD_CDN}/embed/avatars/{int(discriminator) % 5}.png"
    # Новая система имён без дискриминатора: номер стандартного аватара считается от ID.
    index = (int(user_id) >> 22) % 6
    return f"{DISCORD_CDN}/embed/avatars/{index}.png"


def discord_display_name(profile: Mapping[str, Any]) -> str:
    return profile.get("global_name") or profile["username"]


def apply_discord_profile(user: User, profile: Mapping[str, Any]) -> list[str]:
    """Переносит имя и аватар из Discord в user. Возвращает изменённые поля, не сохраняет."""
    values = {
        "display_name": discord_display_name(profile),
        "avatar_url": discord_avatar_url(profile),
    }
    changed = [field for field, value in values.items() if getattr(user, field) != value]
    for field in changed:
        setattr(user, field, values[field])
    return changed
