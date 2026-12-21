"""Бизнес-логика игроков."""

import hashlib
import re
import secrets
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from allauth.socialaccount.models import SocialAccount
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django_q.tasks import async_task

from accounts import discord, mojang
from accounts.microsoft import TransferClaim
from accounts.models import DiscordStatus, MinecraftAccount, Notification, User
from core.templatetags.event_time import MOSCOW, player_time
from core.time import now_ts, valid_timezone
from teams.services import detach_memberships, restore_memberships

DISCORD_CDN = "https://cdn.discordapp.com"
AVAILABLE_NOTIFY_CHANNELS = (User.NotifyChannel.SITE, User.NotifyChannel.DM)

_NOTIFICATION_MESSAGES = {
    "rebind_required": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s must link a new Minecraft account "
            "by %(deadline_at)s to keep their place."
        ),
        {"team_name", "player", "deadline_at"},
    ),
    "rebind_waiting": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s needs a new Minecraft account. "
            "The deadline will be set after the race."
        ),
        {"team_name", "player"},
    ),
    "rebind_removed": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s lost their place because "
            "there was no time left to link a new Minecraft account."
        ),
        {"team_name", "player"},
    ),
    "team_added": (gettext_noop("You were added to team “%(team_name)s”."), {"team_name"}),
    "minecraft_account_transferred": (
        gettext_noop(
            "Your Minecraft account was unlinked after another player verified ownership."
        ),
        set(),
    ),
}


def update_notify_channel(user: User, channel: str) -> None:
    if channel not in AVAILABLE_NOTIFY_CHANNELS:
        raise ValidationError(_("Choose an available notification channel."))
    user.notify_channel = channel
    user.save(update_fields=["notify_channel"])


@transaction.atomic
def create_notification(
    user: User, kind: str, payload: dict[str, str | int] | None = None
) -> Notification:
    """Сохраняет только данные события. Язык выбирается при показе."""
    if kind not in _NOTIFICATION_MESSAGES:
        raise ValueError(f"Unknown notification kind: {kind}")
    _, fields = _NOTIFICATION_MESSAGES[kind]
    data = payload or {}
    if data.keys() != fields or not all(
        type(value) is int if key == "deadline_at" else isinstance(value, str)
        for key, value in data.items()
    ):
        raise ValueError(f"Invalid payload for notification: {kind}")

    notification = Notification.objects.create(
        user=user,
        kind=kind,
        payload=data or None,
        is_read=user.notify_channel != User.NotifyChannel.SITE,
        discord_status=None
        if user.notify_channel == User.NotifyChannel.SITE
        else DiscordStatus.PENDING,
    )
    if user.notify_channel == User.NotifyChannel.DM:
        # ORM-брокер пишет в ту же БД. При откате уведомления исчезнет и задача.
        try:
            with transaction.atomic():
                async_task("accounts.services.deliver_direct_message", notification.pk)
        except DatabaseError:
            notification.discord_status = DiscordStatus.FAILED
            notification.save(update_fields=["discord_status"])
    return notification


def notification_text(notification: Notification) -> str:
    message, _fields = _NOTIFICATION_MESSAGES[notification.kind]
    data = dict(notification.payload or {})
    if "deadline_at" in data:
        timestamp = data["deadline_at"]
        zone = notification.user.timezone
        tz = ZoneInfo(zone) if zone and valid_timezone(zone) else MOSCOW
        date = datetime.fromtimestamp(timestamp, tz)
        data["deadline_at"] = f"{date:%d.%m.%Y} {player_time(timestamp, zone)}"
    return _(message) % data


def deliver_direct_message(notification_id: int) -> None:
    """Воркер читает актуальные данные перед отправкой, без блокировки БД на время HTTP."""
    pending = Notification.objects.filter(pk=notification_id, discord_status=DiscordStatus.PENDING)
    notification = pending.first()
    if notification is None:
        return

    status = DiscordStatus.FAILED
    try:
        discord_id = SocialAccount.objects.values_list("uid", flat=True).get(
            provider="discord",
            user_id=notification.user_id,
            user__notify_channel=User.NotifyChannel.DM,
            user__is_anonymized=False,
        )
    except SocialAccount.DoesNotExist, SocialAccount.MultipleObjectsReturned:
        pass
    else:
        result = discord.send_direct_message(discord_id, notification_text(notification))
        if result == discord.DeliveryResult.SENT:
            status = DiscordStatus.SENT
    pending.update(discord_status=status)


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


class SearchLimitExceeded(ValidationError):
    pass


@transaction.atomic
def _count_search(user_id: int) -> None:
    # IMMEDIATE сериализует чтение и запись общего DatabaseCache между воркерами.
    key = f"minecraft:searches:{user_id}"
    now = now_ts()
    recent = [t for t in cache.get(key, []) if t > now - 60]
    if len(recent) >= 10:
        raise SearchLimitExceeded(_("Too many searches. Try again in a minute."))
    cache.set(key, [*recent, now], timeout=60)


def _check_unlinked(user: User) -> None:
    if MinecraftAccount.objects.filter(user=user).exists():
        raise ValidationError(_("You already have a linked Minecraft account."))


def _check_available(user: User, uuid: str) -> None:
    _check_unlinked(user)
    if MinecraftAccount.objects.filter(uuid=uuid, user__isnull=False).exists():
        raise ValidationError(_("This Minecraft account is already linked to another player."))


def search_minecraft(user: User, nickname: str) -> tuple[str, str, bool]:
    _count_search(user.pk)
    result = mojang.by_nickname(nickname)
    if result == mojang.LookupFailure.INVALID:
        raise ValidationError(_("Use 1–16 letters A–Z, digits or underscores."))
    if result == mojang.LookupFailure.NOT_FOUND:
        raise ValidationError(_("Minecraft account not found. Check the nickname."))
    if result == mojang.LookupFailure.UNAVAILABLE:
        raise ValidationError(_("Mojang is temporarily unavailable. Try again later."))

    _check_unlinked(user)
    account = MinecraftAccount.objects.filter(uuid=result.uuid, user__isnull=False).first()
    if account and account.verified:
        raise ValidationError(
            _("This Minecraft account is already linked to another player and verified.")
        )
    owner_id = account.user_id if account else None
    token = secrets.token_urlsafe(24)
    cache.set(
        f"minecraft:link:{user.pk}:{preview_id(token)}", (result, now_ts(), owner_id), timeout=300
    )
    return result.nickname, token, owner_id is not None


def _pending_link(user: User, token: str) -> tuple[mojang.Profile, int, int | None]:
    key = f"minecraft:link:{user.pk}:{preview_id(token)}"
    pending = cache.get(key) if re.fullmatch(r"[a-zA-Z0-9_-]{32}", token) else None
    if pending is None:
        raise ValidationError(_("Search for the nickname again before linking."))
    # Результаты поиска до обновления ещё пять минут хранятся без ID владельца.
    return (*pending, None) if len(pending) == 2 else pending


def prepare_transfer(user: User, token: str) -> TransferClaim:
    profile, _synced_at, owner_id = _pending_link(user, token)
    _check_unlinked(user)
    if (
        owner_id is None
        or not MinecraftAccount.objects.filter(
            uuid=profile.uuid, user_id=owner_id, verified=False
        ).exists()
    ):
        raise ValidationError(_("Search for the nickname again before linking."))
    return {"uuid": profile.uuid, "owner_id": owner_id}


@transaction.atomic
def transfer_minecraft(user: User, profile: mojang.Profile, claim: TransferClaim) -> None:
    if profile.uuid != claim["uuid"]:
        raise ValidationError(
            _("The Microsoft account does not match the selected Minecraft account.")
        )
    _check_unlinked(user)
    account = (
        MinecraftAccount.objects.select_related("user")
        .filter(uuid=claim["uuid"], user_id=claim["owner_id"], verified=False)
        .first()
    )
    if account is None:
        raise ValidationError(_("Search for the nickname again before linking."))
    previous = account.user
    at = now_ts()
    create_notification(previous, "minecraft_account_transferred")
    detach_memberships(previous, account, at=at)
    account.user = user
    account.nickname = profile.nickname
    account.nickname_synced_at = account.verified_at = at
    account.verified = True
    account.save(
        update_fields=["user", "nickname", "nickname_synced_at", "verified", "verified_at"]
    )
    restore_memberships(user, account, at=at)


@transaction.atomic
def link_minecraft(user: User, token: str) -> None:
    profile, synced_at, owner_id = _pending_link(user, token)
    if owner_id is not None:
        raise ValidationError(_("Search for the nickname again before linking."))
    _check_available(user, profile.uuid)
    account, _created = MinecraftAccount.objects.update_or_create(
        uuid=profile.uuid,
        defaults={
            "user": user,
            "nickname": profile.nickname,
            "nickname_synced_at": synced_at,
            "verified": False,
            "verified_at": None,
        },
    )
    restore_memberships(user, account, at=now_ts())
    cache.delete(f"minecraft:link:{user.pk}:{preview_id(token)}")


@transaction.atomic
def verify_minecraft(user: User, profile: mojang.Profile) -> None:
    # За время входа в Microsoft игрок мог сменить привязку.
    account = MinecraftAccount.objects.filter(user=user, uuid=profile.uuid).first()
    if account is None:
        raise ValidationError(
            _("This Microsoft account does not match the linked Minecraft account."),
            code="minecraft_mismatch",
        )
    if not account.verified:
        account.verified = True
        account.verified_at = now_ts()
        account.save(update_fields=["verified", "verified_at"])


def preview_id(token: str) -> str:
    """В URL картинки не должен попадать одноразовый код привязки."""
    return hashlib.sha256(token.encode()).hexdigest()


def minecraft_skin(user: User, preview: str | None) -> str | None:
    if preview is None:
        account = getattr(user, "minecraft_account", None)
        uuid = account.uuid if account else None
    elif re.fullmatch(r"[a-f0-9]{64}", preview):
        pending = cache.get(f"minecraft:link:{user.pk}:{preview}")
        uuid = pending[0].uuid if pending else None
    else:
        return None
    return mojang.skin_url(uuid) if uuid else None


def mark_notification_read(user: User, notification_id: int) -> Notification:
    notification = user.notifications.get(pk=notification_id)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=["is_read"])
    return notification
