"""Бизнес-логика игроков."""

from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from accounts.models import User
from core.time import valid_timezone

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


@transaction.atomic
def set_first_admin(discord_id: str) -> User:
    """Первого админа назначает оператор при развёртывании сайта."""
    if User.objects.filter(role=User.Role.ADMIN).exists():
        raise ValidationError(_("The site already has an administrator."))

    try:
        user = User.objects.get(
            socialaccount__provider="discord",
            socialaccount__uid=discord_id,
            is_anonymized=False,
        )
    except User.DoesNotExist as exc:
        raise ValidationError(
            _("No player found for this Discord ID. Sign in with Discord first.")
        ) from exc

    user.role = User.Role.ADMIN
    user.save(update_fields=["role"])
    return user


def update_timezone(user: User, zone: str) -> None:
    if not valid_timezone(zone):
        raise ValidationError(_("Unknown time zone."))
    if user.timezone != zone:
        user.timezone = zone
        user.save(update_fields=["timezone"])
