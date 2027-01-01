"""Бизнес-логика игроков."""

import hashlib
import re
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.signing import BadSignature, Signer
from django.db import DatabaseError, connection, transaction
from django.db.models import CharField, Count, Exists, F, Func, Max, OuterRef, Q, QuerySet, Value
from django.db.models.fields.json import KT
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django_q.tasks import async_task, schedule

from accounts import discord, mojang
from accounts.microsoft import TransferClaim
from accounts.models import DiscordStatus, MinecraftAccount, Notification, User, UserRole
from core.models import AuditLog
from core.services import has_role, record_audit
from core.templatetags.event_time import MOSCOW, player_time
from core.time import now_ts, valid_timezone
from scores.models import ReplayPlayer, ScoreEntry
from seasons.models import Race, Season
from seasons.services import archived_races
from teams.models import ChangeRequest, GameRole, Membership, Team
from teams.services import (
    account_change_blocker,
    complete_verification,
    current_seats,
    detach_memberships,
    remove_player_memberships,
    restore_memberships,
)

DISCORD_CDN = "https://cdn.discordapp.com"
PROFILE_NOTIFY_CHANNELS = (
    User.NotifyChannel.SITE,
    User.NotifyChannel.DM,
    User.NotifyChannel.CHANNEL,
)

_NOTIFICATION_MESSAGES = {
    "race_reminder": (
        gettext_noop("Race “%(race_name)s” in season “%(season_name)s” starts on %(starts_at)s."),
        {"race_id", "race_name", "season_name", "starts_at"},
    ),
    "request_approved": (
        gettext_noop(
            "Roster request #%(request_id)s for team “%(team_name)s” "
            "in race “%(race_name)s” was approved."
        ),
        {"request_id", "team_name", "race_name"},
    ),
    "request_rejected": (
        gettext_noop(
            "Roster request #%(request_id)s for team “%(team_name)s” "
            "in race “%(race_name)s” was rejected."
        ),
        {"request_id", "team_name", "race_name"},
    ),
    "request_swap_locked": (
        gettext_noop(
            "Swap request #%(request_id)s for team “%(team_name)s” was cancelled because "
            "race “%(race_name)s” already has a result."
        ),
        {"request_id", "team_name", "race_name"},
    ),
    "request_swap_mode_changed": (
        gettext_noop(
            "Swap request #%(request_id)s for team “%(team_name)s” in race “%(race_name)s” "
            "was cancelled because the substitution policy changed."
        ),
        {"request_id", "team_name", "race_name"},
    ),
    "request_cancelled": (
        gettext_noop(
            "Roster request #%(request_id)s for team “%(team_name)s” "
            "was cancelled because race “%(race_name)s” finished."
        ),
        {"request_id", "team_name", "race_name"},
    ),
    "team_member_added": (
        gettext_noop("%(player)s joined team “%(team_name)s”."),
        {"team_name", "player_id"},
    ),
    "team_member_kicked": (
        gettext_noop("%(player)s was removed from team “%(team_name)s”."),
        {"team_name", "player_id"},
    ),
    "team_moved": (
        gettext_noop("You were moved from team “%(team_name)s” to “%(destination)s”."),
        {"team_name", "destination"},
    ),
    "team_member_moved": (
        gettext_noop("%(player)s was moved from team “%(team_name)s” to “%(destination)s”."),
        {"team_name", "player_id", "destination"},
    ),
    "team_role": (
        gettext_noop("Your new role in team “%(team_name)s” is %(role)s."),
        {"team_name", "role"},
    ),
    "team_member_role": (
        gettext_noop("New role for %(player)s in team “%(team_name)s”: %(role)s."),
        {"team_name", "player_id", "role"},
    ),
    "team_deleted": (gettext_noop("Team “%(team_name)s” was disbanded."), {"team_name"}),
    "team_renamed": (
        gettext_noop("Team “%(team_name)s” was renamed to “%(new_name)s”."),
        {"team_name", "new_name"},
    ),
    "team_swap": (
        gettext_noop(
            "Team “%(team_name)s” has a new racer: %(player)s. "
            "The previous racer is now a pit stopper."
        ),
        {"team_name", "account_id"},
    ),
    "team_kicked": (gettext_noop("You were removed from team “%(team_name)s”."), {"team_name"}),
    "ban_issued": (
        gettext_noop("You have been banned. See your %(profile)s for the duration and reason."),
        set(),
    ),
    "ban_removed_from_teams": (
        gettext_noop(
            "You have been banned and removed from the following teams: %(teams)s. "
            "See your %(profile)s for the duration and reason."
        ),
        {"teams"},
    ),
    "player_banned": (
        gettext_noop("Team “%(team_name)s”: %(player)s was removed because of a ban."),
        {"team_name", "player_id"},
    ),
    "verification_required": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s must verify Minecraft ownership "
            "through Microsoft by %(deadline_at)s to keep their place."
        ),
        {"team_name", "player_id", "deadline_at"},
    ),
    "verification_waiting": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s must verify Minecraft ownership through "
            "Microsoft. The deadline will be set after the race."
        ),
        {"team_name", "player_id"},
    ),
    "verification_removed": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s lost their place because there was "
            "no time left for Microsoft verification."
        ),
        {"team_name", "player_id"},
    ),
    "rebind_required": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s must link a new Minecraft account "
            "by %(deadline_at)s to keep their place."
        ),
        {"team_name", "player_id", "deadline_at"},
    ),
    "rebind_waiting": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s needs a new Minecraft account. "
            "The deadline will be set after the race."
        ),
        {"team_name", "player_id"},
    ),
    "rebind_removed": (
        gettext_noop(
            "Team “%(team_name)s”: %(player)s lost their place because "
            "there was no time left to link a new Minecraft account."
        ),
        {"team_name", "player_id"},
    ),
    "manual_entry_removed": (
        gettext_noop(
            "Team “%(team_name)s”: the manual entry for %(nickname)s was removed because "
            "the player already has a place this season."
        ),
        {"team_name", "account_id"},
    ),
    "team_added": (gettext_noop("You were added to team “%(team_name)s”."), {"team_name"}),
    "minecraft_account_transferred": (
        gettext_noop(
            "Your Minecraft account was unlinked after another player verified ownership."
        ),
        set(),
    ),
}


def update_notify_channel(user: User, channel: str) -> str:
    if channel not in PROFILE_NOTIFY_CHANNELS:
        raise ValidationError(_("Choose an available notification channel."))
    if channel == User.NotifyChannel.CHANNEL and not ensure_notification_channel(
        user, recheck=True
    ):
        channel = User.NotifyChannel.SITE
    user.notify_channel = channel
    user.save(update_fields=["notify_channel"])
    return channel


def update_race_reminder(user: User, value: str) -> None:
    minutes = None
    if value != "off":
        match = re.fullmatch(r"([0-9]{2}):([0-5][0-9])", value)
        if not match or value == "00:00":
            raise ValidationError(_("Enter an interval from 00:01 to 99:59."))
        minutes = int(match[1]) * 60 + int(match[2])
    user.reminder_minutes = minutes
    user.save(update_fields=["reminder_minutes"])


def _upcoming_races(now: int) -> QuerySet[Race]:
    return Race.objects.filter(
        archived_at=None,
        season__archived_at=None,
        season__status=Season.Status.RUNNING,
        status__in=(Race.Status.BUILDING, Race.Status.REGISTRATION),
        starts_at__gt=now,
        starts_at__lte=now + 5999 * 60,
    )


def _reminder_players(race: Race, now: int) -> QuerySet[User]:
    return User.objects.filter(
        memberships__season_id=race.season_id,
        is_anonymized=False,
        reminder_minutes__gte=(race.starts_at - now + 59) // 60,
    )


def send_race_reminders() -> int:
    """Раз в минуту. Каждый старт перепроверяется в своей транзакции."""
    ids = list(_upcoming_races(now_ts()).values_list("pk", flat=True))
    return sum(_send_race_reminders(pk) for pk in ids)


@transaction.atomic
def _send_race_reminders(race_id: int) -> int:
    now = now_ts()
    race = _upcoming_races(now).select_related("season").filter(pk=race_id).first()
    if not race:
        return 0
    key = f"reminder:{race.pk}:{race.starts_at}"
    previous = Notification.objects.filter(user_id=OuterRef("pk"), kind="race_reminder")
    blocked = previous.filter(
        Q(event_key=key) | Q(payload__race_id=race.pk, created_at__gt=now - 300)
    )
    players = _reminder_players(race, now).filter(~Exists(blocked))
    count = 0
    for player in players:
        create_notification(
            player,
            "race_reminder",
            {
                "race_id": race.pk,
                "race_name": race.name,
                "season_name": race.season.name,
                "starts_at": race.starts_at,
            },
            event_key=key,
        )
        count += 1
    return count


@transaction.atomic
def notify_team_event(user: User, event_key: str, kind: str, payload: dict[str, str | int]) -> None:
    """Проверки и запись идут под общей блокировкой транзакции IMMEDIATE."""
    if user.notifications.filter(event_key=event_key).exists():
        return
    recent = user.notifications.filter(
        event_key__isnull=False, created_at__gt=now_ts() - 60
    ).exclude(kind="race_reminder")
    if recent.count() >= 10:
        return
    create_notification(user, kind, payload, event_key=event_key)


def _valid_notification_value(key: str, value: Any) -> bool:
    if key == "teams" and isinstance(value, list):
        return bool(value) and all(
            isinstance(team, dict)
            and team.keys() == {"team_name", "team_id", "season_id"}
            and all(_valid_notification_value(k, v) for k, v in team.items())
            for team in value
        )
    if key in {
        "deadline_at",
        "starts_at",
        "player_id",
        "account_id",
        "race_id",
        "season_id",
        "team_id",
        "destination_id",
    }:
        return type(value) is int
    return isinstance(value, str)


@transaction.atomic
def create_notification(
    user: User,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    event_key: str | None = None,
) -> Notification:
    """Сохраняет только данные события. Язык выбирается при показе."""
    if kind not in _NOTIFICATION_MESSAGES:
        raise ValueError(f"Unknown notification kind: {kind}")
    _, fields = _NOTIFICATION_MESSAGES[kind]
    data = payload or {}
    if "account_id" in data and (kind == "player_banned" or kind.startswith("team_member_")):
        fields = (fields - {"player_id"}) | {"account_id"}
    if "role" in fields and data.get("role") not in GameRole.values:
        raise ValueError(f"Invalid game role for notification: {kind}")
    if "team_name" in fields and "team_id" in data:
        fields = fields | {"team_id", "season_id"}
        if "destination" in fields:
            fields = fields | {"destination_id"}
        if "race_name" in fields:
            fields = fields | {"race_id"}
    if data.keys() != fields or not all(
        _valid_notification_value(key, value) for key, value in data.items()
    ):
        raise ValueError(f"Invalid payload for notification: {kind}")

    notification = Notification.objects.create(
        user=user,
        kind=kind,
        event_key=event_key,
        payload=data or None,
        is_read=user.notify_channel != User.NotifyChannel.SITE,
        discord_status=None
        if user.notify_channel == User.NotifyChannel.SITE
        else DiscordStatus.PENDING,
    )
    if user.notify_channel in (User.NotifyChannel.DM, User.NotifyChannel.CHANNEL):
        task = (
            "accounts.services.deliver_direct_message"
            if user.notify_channel == User.NotifyChannel.DM
            else "accounts.services.deliver_channel_message"
        )
        # ORM-брокер пишет в ту же БД. При откате уведомления исчезнет и задача.
        try:
            with transaction.atomic():
                async_task(task, notification.pk)
        except DatabaseError:
            notification.discord_status = DiscordStatus.FAILED
            notification.save(update_fields=["discord_status"])
    return notification


def notification_summary(user: User, after: str = "") -> dict[str, Any]:
    unread = user.notifications.filter(is_read=False)
    summary = unread.aggregate(count=Count("pk"), latest=Max("pk", default=0))
    if (
        user.notify_channel == User.NotifyChannel.SITE
        and re.fullmatch(r"[0-9]{1,19}", after)
        and int(after) < summary["latest"]
    ):
        # Верхняя граница совпадает со снимком счётчика, даже если пришло ещё сообщение.
        items = unread.filter(pk__gt=int(after), pk__lte=summary["latest"]).order_by("pk")
        summary["alerts"] = [{"id": item.pk, "text": notification_text(item)} for item in items]
    return summary


class NotificationPart(NamedTuple):
    text: str
    url: str = ""


def notification_color(notification: Notification) -> str:
    kind = notification.kind
    if kind == "race_reminder":
        return "#83D72C"
    if kind.startswith("request_"):
        return "#E7B82C"
    if kind in {"ban_issued", "ban_removed_from_teams", "player_banned"}:
        return "#E5533D"
    if kind.startswith(("verification_", "rebind_", "minecraft_")):
        return "#F9801D"
    return "#3AA6C8"


def _event_links(data: dict[str, Any]) -> dict[str, str]:
    links = {}
    race_id = data.get("race_id")
    if not race_id and re.fullmatch(r"[0-9]{1,18}", data.get("request_id", "")):
        # Старые заявки хранили только номер заявки и названия.
        change = ChangeRequest.objects.filter(pk=data["request_id"]).first()
        if change:
            race_id = change.race_id
            data["team_id"] = change.team_id
    if race_id:
        race = Race.objects.select_related("season").filter(pk=race_id).first()
        if not race:
            return links
        season = race.season
        archived = race.archived_at is not None or season.archived_at is not None
        links["race_name"] = reverse(
            "archive_race" if archived else "race_detail", args=[season.pk, race.pk]
        )
    elif data.get("season_id"):
        season = Season.objects.filter(pk=data["season_id"]).first()
        if not season:
            return links
    else:
        return links
    archived = season.archived_at is not None
    overview = reverse("archive_season" if archived else "season_detail", args=[season.pk])
    links["season_name"] = overview
    if "team_id" in data:
        ids = {data["team_id"], data.get("destination_id")}
        active = (
            set()
            if archived
            else set(Team.objects.filter(season=season, pk__in=ids).values_list("pk", flat=True))
        )
        for key in ("team_name", "new_name", "destination"):
            pk = data.get("destination_id" if key == "destination" else "team_id")
            links[key] = f"{overview}#team-{pk}" if pk in active else overview
    return links


def notification_parts(
    notification: Notification, *, links: bool = True, moscow_only: bool = False
) -> list[NotificationPart]:
    message, _fields = _NOTIFICATION_MESSAGES[notification.kind]
    data = dict(notification.payload or {})
    if "player_id" in data:
        data["player"] = str(User.objects.get(pk=data["player_id"]))
    if "account_id" in data:
        field = "nickname" if notification.kind == "manual_entry_removed" else "player"
        data[field] = str(MinecraftAccount.objects.get(pk=data["account_id"]))
    if "role" in data:
        data["role"] = str(GameRole(data["role"]).label).lower()
    if "deadline_at" in data or "starts_at" in data:
        field = "starts_at" if "starts_at" in data else "deadline_at"
        timestamp = data[field]
        zone = MOSCOW.key if moscow_only else notification.user.timezone
        tz = ZoneInfo(zone) if zone and valid_timezone(zone) else MOSCOW
        date = datetime.fromtimestamp(timestamp, tz)
        if moscow_only:
            data[field] = f"{date:%d.%m.%Y %H:%M} {_('MSK')}"
        else:
            data[field] = f"{date:%d.%m.%Y} {player_time(timestamp, zone)}"
    urls = _event_links(data) if links else {}
    if notification.kind in {"ban_issued", "ban_removed_from_teams"}:
        data["profile"] = _("profile")
        urls["profile"] = reverse("profile")
    parts = []
    # Делим шаблон до подстановки, чтобы текст игрока не мог добавить ссылку.
    for index, key in enumerate(re.split(r"%\((\w+)\)s", _(message))):
        if index % 2 == 0:
            parts.append(NotificationPart(key))
        elif key == "teams" and isinstance(data[key], list):
            for i, team in enumerate(data[key]):
                if i:
                    parts.append(NotificationPart(", "))
                url = _event_links(team).get("team_name", "") if links else ""
                parts.extend(
                    [
                        NotificationPart(_("“")),
                        NotificationPart(team["team_name"], url),
                        NotificationPart(_("”")),
                    ]
                )
        else:
            parts.append(NotificationPart(str(data[key]), urls.get(key, "")))
    return parts


def notification_text(notification: Notification) -> str:
    return "".join(part.text for part in notification_parts(notification, links=False))


def notification_description(notification: Notification) -> str:
    result = []
    for text, url in notification_parts(notification, moscow_only=True):
        escaped = re.sub(r"([\\`*_~|<>\[\]])", r"\\\1", text)
        if url:
            escaped = f"[{escaped}]({settings.SITE_URL}{url})"
        result.append(escaped)
    return "".join(result)


def ensure_notification_channel(user: User, *, recheck: bool = False) -> str | None:
    """Создаёт канал при выборе в профиле. Во время HTTP база остаётся свободной."""
    key = f"discord:channel:create:{user.pk}"
    if not cache.add(key, True, timeout=120):
        return None
    try:
        try:
            account = SocialAccount.objects.select_related("user").get(
                provider="discord", user_id=user.pk, user__is_anonymized=False
            )
        except SocialAccount.DoesNotExist, SocialAccount.MultipleObjectsReturned:
            return None
        channel_id = account.user.discord_channel_id
        if (
            channel_id
            and recheck
            and not discord.private_channel_available(account.uid, channel_id)
        ):
            return None
        if not channel_id:
            channel_id = discord.ensure_private_channel(account.uid)
            if not channel_id:
                return None
            updated = User.objects.filter(
                pk=user.pk,
                is_anonymized=False,
                discord_channel_id__isnull=True,
                socialaccount__provider="discord",
                socialaccount__uid=account.uid,
            ).update(discord_channel_id=channel_id)
            if not updated:
                return None
        user.discord_channel_id = channel_id
        return channel_id
    finally:
        cache.delete(key)


_CLEANUP_TASK = "accounts.services.cleanup_finished_channel"


def queue_channel_cleanup(season_id: int, finish_id: int) -> None:
    """Состав и каналы фиксируются в транзакции завершения сезона."""
    players = User.objects.filter(
        memberships__season_id=season_id, discord_channel_id__isnull=False
    ).values_list("pk", "discord_channel_id")
    for user_id, channel_id in players:
        async_task(_CLEANUP_TASK, season_id, finish_id, user_id, channel_id)


def cleanup_finished_channel(
    season_id: int, finish_id: int, user_id: int, channel_id: str, delay: int = 2
) -> None:
    if not Season.objects.filter(pk=season_id, status=Season.Status.FINISHED).exists():
        return
    # После повторного завершения сезона действует только новая очередь.
    latest = (
        AuditLog.objects.filter(object_type="season", object_id=season_id, action="status_change")
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
    )
    if latest != finish_id:
        return
    player = User.objects.filter(pk=user_id, discord_channel_id=channel_id)
    if not player.exists():
        return
    try:
        discord_id = SocialAccount.objects.values_list("uid", flat=True).get(
            user_id=user_id, provider="discord"
        )
    except SocialAccount.DoesNotExist, SocialAccount.MultipleObjectsReturned:
        deleted = False
    else:
        deleted = discord.delete_private_channel(discord_id, channel_id)

    with transaction.atomic():
        if deleted:
            player.update(notify_channel=User.NotifyChannel.SITE, discord_channel_id=None)
        elif player.update(notify_channel=User.NotifyChannel.SITE):
            schedule(
                _CLEANUP_TASK,
                season_id,
                finish_id,
                user_id,
                channel_id,
                min(delay * 2, 1440),
                next_run=timezone.now() + timedelta(minutes=delay),
            )


def deliver_direct_message(notification_id: int) -> None:
    _deliver(notification_id, User.NotifyChannel.DM)


def deliver_channel_message(notification_id: int) -> None:
    _deliver(notification_id, User.NotifyChannel.CHANNEL)


def _deliver(notification_id: int, channel: str) -> None:
    """Воркер читает актуальные данные перед отправкой, без блокировки БД на время HTTP."""
    pending = Notification.objects.filter(pk=notification_id, discord_status=DiscordStatus.PENDING)
    notification = pending.first()
    if notification is None:
        return

    if notification.kind == "race_reminder":
        now = now_ts()
        race = (
            _upcoming_races(now)
            .filter(pk=notification.payload["race_id"], starts_at=notification.payload["starts_at"])
            .first()
        )
        if not race or not _reminder_players(race, now).filter(pk=notification.user_id).exists():
            pending.update(discord_status=DiscordStatus.FAILED)
            return

    status = DiscordStatus.FAILED
    try:
        discord_id, channel_id = SocialAccount.objects.values_list(
            "uid", "user__discord_channel_id"
        ).get(
            provider="discord",
            user_id=notification.user_id,
            user__notify_channel=channel,
            user__is_anonymized=False,
        )
    except SocialAccount.DoesNotExist, SocialAccount.MultipleObjectsReturned:
        pass
    else:
        content = notification_description(notification)
        color = int(notification_color(notification)[1:], 16)
        if channel == User.NotifyChannel.DM:
            result = discord.send_direct_message(discord_id, content, color=color)
        else:
            result = discord.send_private_message(discord_id, channel_id, content, color=color)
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


def _role_users(actor: User) -> QuerySet[User]:
    if not has_role(actor, UserRole.ADMIN) or actor.is_anonymized:
        raise PermissionDenied
    discord = SocialAccount.objects.filter(provider="discord", user_id=OuterRef("pk")).order_by(
        "pk"
    )
    return (
        User.objects.filter(is_anonymized=False)
        .only("display_name", "role", "avatar_url")
        .annotate(
            discord_id=discord.values("uid")[:1],
            discord_name=discord.annotate(handle=KT("extra_data__username"))
            .annotate(
                handle_type=Func(
                    F("extra_data"),
                    Value("$.username"),
                    function="JSON_TYPE",
                    output_field=CharField(),
                )
            )
            .filter(handle_type="text")
            .values("handle")[:1],
            nickname=F("minecraft_account__nickname"),
            minecraft_uuid=F("minecraft_account__uuid"),
        )
    )


def _sorted_role_users(users: QuerySet[User]) -> list[User]:
    return sorted(
        users,
        key=lambda user: (
            (user.discord_name or user.display_name or _("Player")).casefold(),
            user.pk,
        ),
    )


def registered_users(actor: User) -> list[User]:
    return _sorted_role_users(_role_users(actor))


def search_role_users(actor: User, query: str) -> list[User]:
    users = _role_users(actor)
    query = query.strip().casefold()
    if not query:
        return []
    _count_search(actor.pk)
    number = re.fullmatch(r"№\s*([0-9]+)", query)
    if number:
        digits = number[1].lstrip("0") or "0"
        return list(users.filter(pk=int(digits))) if len(digits) <= 19 else []
    # SQLite не учитывает регистр кириллицы при поиске через icontains.
    uuid = query.replace("-", "")
    return [
        user
        for user in _sorted_role_users(users)
        if query == str(user.pk)
        or query == user.discord_id
        or uuid == user.minecraft_uuid
        or query in (user.discord_name or "").casefold()
        or query in (user.display_name or "").casefold()
        or query in (user.nickname or "").casefold()
    ]


@transaction.atomic
def change_user_role(*, actor: User, user_id: int, role: str) -> User:
    users = User.objects.filter(is_anonymized=False)
    admins = users.filter(role=User.Role.ADMIN)
    if not admins.filter(pk=actor.pk).exists():
        raise PermissionDenied
    if role not in User.Role.values:
        raise ValidationError(_("Choose a valid site role."))
    user = users.filter(pk=user_id).first()
    if user is None:
        raise ValidationError(_("This user is no longer available."))
    if user.role == role:
        raise ValidationError(_("This user already has that role."))
    if actor.pk == user.pk and not admins.exclude(pk=actor.pk).exists():
        raise ValidationError(_("Assign another administrator before changing your own role."))

    previous = user.role
    user.role = role
    user.save(update_fields=["role"])
    record_audit(
        actor_user=actor,
        action="role_change",
        object_type="user",
        object_id=user.pk,
        before={"role": previous},
        after={"role": role},
    )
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


def _source_account(user: User, replace_id: int | None) -> MinecraftAccount | None:
    if replace_id is None:
        _check_unlinked(user)
        return None
    account = MinecraftAccount.objects.filter(pk=replace_id, user=user).first()
    if not account:
        raise ValidationError(_("Your Minecraft account changed. Refresh your profile."))
    if reason := account_change_blocker(user):
        raise ValidationError(reason)
    return account


def _release(
    user: User, account: MinecraftAccount, *, replacement: MinecraftAccount | None, at: int
) -> None:
    if replacement is None:
        detach_memberships(user, account, at=at)
    else:
        # При замене место восстанавливается в этой же транзакции без запуска срока.
        current_seats(user).filter(account=account).update(account=None)
    account.user = None
    account.verified = False
    account.verified_at = None
    account.save(update_fields=["user", "verified", "verified_at"])
    if user.role != User.Role.PLAYER:
        record_audit(
            actor_user=user,
            action="settings_change",
            object_type="minecraft_account",
            object_id=account.pk,
            before={"account_id": account.pk},
            after={"account_id": replacement.pk if replacement else None},
        )


@transaction.atomic
def unlink_minecraft(user: User, account_id: int) -> None:
    account = _source_account(user, account_id)
    _release(user, account, replacement=None, at=now_ts())


def lookup_minecraft(user: User, nickname: str) -> mojang.Profile:
    _count_search(user.pk)
    result = mojang.by_nickname(nickname)
    if result == mojang.LookupFailure.INVALID:
        raise ValidationError(_("Use 1–16 letters A–Z, digits or underscores."))
    if result == mojang.LookupFailure.NOT_FOUND:
        raise ValidationError(_("Minecraft account not found. Check the nickname."))
    if result == mojang.LookupFailure.UNAVAILABLE:
        raise ValidationError(_("Mojang is temporarily unavailable. Try again later."))

    return result


def search_minecraft(
    user: User, nickname: str, *, replace_id: int | None = None
) -> tuple[str, str, bool]:
    source = _source_account(user, replace_id)
    result = lookup_minecraft(user, nickname)
    if source and source.uuid == result.uuid:
        raise ValidationError(_("Choose a different Minecraft account."))
    account = MinecraftAccount.objects.filter(uuid=result.uuid, user__isnull=False).first()
    if account and account.verified:
        raise ValidationError(
            _("This Minecraft account is already linked to another player and verified.")
        )
    owner_id = account.user_id if account else None
    token = secrets.token_urlsafe(24)
    cache.set(
        f"minecraft:link:{user.pk}:{preview_id(token)}",
        (result, now_ts(), owner_id, replace_id),
        timeout=300,
    )
    return result.nickname, token, owner_id is not None


def _pending_link(user: User, token: str) -> tuple[mojang.Profile, int, int | None, int | None]:
    key = f"minecraft:link:{user.pk}:{preview_id(token)}"
    pending = cache.get(key) if re.fullmatch(r"[a-zA-Z0-9_-]{32}", token) else None
    if pending is None:
        raise ValidationError(_("Search for the nickname again before linking."))
    # Результаты поиска до обновления ещё пять минут хранятся без ID заменяемой привязки.
    return (*pending, None) if len(pending) == 3 else pending


def needs_verified_replacement(user: User) -> bool:
    return (
        current_seats(user)
        .filter(
            Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=now_ts()),
            season__require_verification=True,
        )
        .exists()
    )


def _target(uuid: str, owner_id: int | None) -> MinecraftAccount:
    target = MinecraftAccount.objects.select_related("user").filter(uuid=uuid).first()
    if owner_id is None:
        if target and target.user_id:
            raise ValidationError(_("This Minecraft account is already linked to another player."))
        return target or MinecraftAccount(uuid=uuid)
    if not target or target.user_id != owner_id or target.verified:
        raise ValidationError(_("Search for the nickname again before linking."))
    return target


def prepare_transfer(user: User, token: str) -> TransferClaim:
    profile, _synced_at, owner_id, replace_id = _pending_link(user, token)
    _source_account(user, replace_id)
    if owner_id is None and not needs_verified_replacement(user):
        raise ValidationError(_("Search for the nickname again before linking."))
    _target(profile.uuid, owner_id)
    return {"uuid": profile.uuid, "owner_id": owner_id, "replace_id": replace_id}


def _bind_account(
    user: User,
    profile: mojang.Profile,
    *,
    owner_id: int | None,
    replace_id: int | None,
    verified: bool,
    synced_at: int,
) -> None:
    if not User.objects.filter(pk=user.pk, is_anonymized=False).exists():
        raise PermissionDenied
    source = _source_account(user, replace_id)
    if not verified and needs_verified_replacement(user):
        raise ValidationError(_("This season requires Microsoft verification."))
    account = _target(profile.uuid, owner_id)
    at = now_ts()
    if owner_id is not None:
        previous = account.user
        create_notification(previous, "minecraft_account_transferred")
        detach_memberships(previous, account, at=at)
    account.nickname = profile.nickname
    account.nickname_synced_at = synced_at
    if source:
        if account.pk is None:
            account.save()
        _release(user, source, replacement=account, at=at)
    account.user = user
    account.verified_at = at if verified else None
    account.verified = verified
    account.save()
    restore_memberships(user, account, at=at)


@transaction.atomic
def transfer_minecraft(user: User, profile: mojang.Profile, claim: TransferClaim) -> None:
    if profile.uuid != claim["uuid"]:
        raise ValidationError(
            _("The Microsoft account does not match the selected Minecraft account.")
        )
    _bind_account(
        user,
        profile,
        owner_id=claim["owner_id"],
        replace_id=claim.get("replace_id"),
        verified=True,
        synced_at=now_ts(),
    )


@transaction.atomic
def link_minecraft(user: User, token: str) -> None:
    profile, synced_at, owner_id, replace_id = _pending_link(user, token)
    if owner_id is not None:
        raise ValidationError(_("Search for the nickname again before linking."))
    _bind_account(
        user, profile, owner_id=None, replace_id=replace_id, verified=False, synced_at=synced_at
    )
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
        at = now_ts()
        complete_verification(account, at=at)
        account.verified = True
        account.verified_at = at
        account.save(update_fields=["verified", "verified_at"])


def preview_id(token: str) -> str:
    """В URL картинки не должен попадать одноразовый код привязки."""
    return hashlib.sha256(token.encode()).hexdigest()


def minecraft_skin(user: User, preview: str | None) -> str | None:
    if preview is None:
        account = getattr(user, "minecraft_account", None)
        uuid = account.uuid if account else None
    elif re.fullmatch(r"[a-f0-9]{64}", preview):
        pending = (
            cache.get(f"minecraft:link:{user.pk}:{preview}")
            or cache.get(f"minecraft:team-add:{user.pk}:{preview}")
            or cache.get(f"minecraft:request:{user.pk}:{preview}")
            or cache.get(f"minecraft:ban:{user.pk}:{preview}")
        )
        uuid = pending[0].uuid if pending else None
    else:
        return None
    return mojang.skin_url(uuid) if uuid else None


def head_reference(account_id: int, staff_only: bool = False, *, archived: bool = False) -> str:
    """Стабильная ссылка без UUID, чтобы не менять версию фрагмента при каждом опросе."""
    scope = "archive" if archived and not staff_only else staff_only
    return Signer(salt="minecraft-head").sign_object((account_id, scope))


def player_skin(user: User | AnonymousUser, reference: str) -> str | None:
    try:
        account_id, scope = Signer(salt="minecraft-head").unsign_object(reference)
    except BadSignature:
        return None
    accounts = MinecraftAccount.objects.filter(pk=account_id, uuid__isnull=False).exclude(
        user__is_anonymized=True
    )
    replays = ReplayPlayer.objects.filter(account_id=OuterRef("pk"), replay__published=True)
    if scope == "archive":
        scores = ScoreEntry.objects.filter(account_id=OuterRef("pk"), race__in=archived_races())
        accounts = accounts.filter(
            Exists(scores) | Exists(replays.filter(replay__race__in=archived_races()))
        )
    elif scope:
        if not has_role(user, UserRole.HELPER):
            return None
    else:
        members = Membership.objects.filter(account_id=OuterRef("pk"), season__archived_at=None)
        scores = ScoreEntry.objects.filter(
            account_id=OuterRef("pk"), race__season__archived_at=None
        ).exclude(race__archived_at__isnull=False, roster__game_role=GameRole.PIT_STOPPER)
        accounts = accounts.filter(
            Exists(members)
            | Exists(scores)
            | Exists(
                replays.filter(
                    replay__race__archived_at=None, replay__race__season__archived_at=None
                )
            )
        )
    uuid = accounts.values_list("uuid", flat=True).first()
    return mojang.skin_url(uuid) if uuid else None


def mark_notification_read(user: User, notification_id: int) -> Notification:
    notification = user.notifications.get(pk=notification_id)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=["is_read"])
    return notification


def search_rule_mentions(actor: User, query: str) -> list[dict[str, str]]:
    if actor.role not in (User.Role.ADMIN, User.Role.ORGANIZER) or actor.is_anonymized:
        raise PermissionDenied
    query = query.strip().casefold()
    if not query:
        return []
    _count_search(actor.pk)
    users = (
        User.objects.filter(is_anonymized=False)
        .order_by("display_name", "pk")
        .values_list("pk", "display_name", "minecraft_account__nickname")
    )
    matches = []
    for pk, name, nickname in users:
        if str(pk) == query.removeprefix("№").strip():
            matches.insert(
                0, {"id": str(pk), "name": name or _("Player"), "nickname": nickname or ""}
            )
        elif len(matches) < 10 and (
            query in (name or "").casefold() or query in (nickname or "").casefold()
        ):
            matches.append({"id": str(pk), "name": name or _("Player"), "nickname": nickname or ""})
    return matches[:10]


def preview_ban_target(actor: User, target: str) -> tuple[mojang.Profile, str]:
    if len(target) > 16:
        _count_search(actor.pk)
        profile = mojang.by_uuid(target)
        if profile == mojang.LookupFailure.UNAVAILABLE:
            raise ValidationError(_("Mojang is temporarily unavailable. Try again later."))
        if not isinstance(profile, mojang.Profile):
            raise ValidationError(_("Minecraft account not found. Check the UUID."))
    else:
        profile = lookup_minecraft(actor, target)
    token = secrets.token_urlsafe(24)
    cache.set(f"minecraft:ban:{actor.pk}:{preview_id(token)}", (profile, now_ts()), timeout=300)
    return profile, token


def pending_ban_target(actor: User, token: str) -> mojang.Profile:
    pending = cache.get(f"minecraft:ban:{actor.pk}:{preview_id(token)}")
    if not pending or pending[1] + 300 <= now_ts():
        raise ValidationError(_("Search for the account again before issuing a ban."))
    return pending[0]


def discard_ban_target(actor: User, token: str) -> None:
    cache.delete(f"minecraft:ban:{actor.pk}:{preview_id(token)}")


def _clear_player_sessions(user: User, uuid: str | None) -> None:
    for session in Session.objects.all():
        data = session.get_decoded()
        if data.get(SESSION_KEY) == str(user.pk):
            session.delete()
            continue
        attempt = data.get("minecraft_verification") or {}
        transfer = attempt.get("transfer") or {}
        if transfer.get("owner_id") == user.pk or (uuid and transfer.get("uuid") == uuid):
            del data["minecraft_verification"]
            session.session_data = Session.objects.encode(data)
            session.save(update_fields=["session_data"])


def _clear_minecraft_cache(user: User, uuid: str | None) -> None:
    # Ключи предпросмотра содержат случайный токен. Проверяем также поиски других игроков.
    prefix = cache.make_key("")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT cache_key FROM cache_table WHERE cache_key LIKE %s OR cache_key LIKE %s",
            [prefix + "minecraft:%", prefix + "mojang:%"],
        )
        keys = [key.removeprefix(prefix) for (key,) in cursor.fetchall()]
    remove = []
    for key, value in cache.get_many(keys).items():
        profile = value[0] if isinstance(value, tuple) and value else value
        if (
            (uuid and isinstance(profile, mojang.Profile) and profile.uuid == uuid)
            or key == f"mojang:skin:{uuid}"
            or (key.startswith("minecraft:") and key.split(":")[2:3] == [str(user.pk)])
        ):
            remove.append(key)
    cache.delete_many(remove)


_DELETE_CHANNEL = "accounts.services.delete_anonymized_channel"


def delete_anonymized_channel(discord_id: str, channel_id: str, delay: int = 2) -> None:
    if not discord.delete_private_channel(discord_id, channel_id):
        schedule(
            _DELETE_CHANNEL,
            discord_id,
            channel_id,
            min(1440, delay * 2),
            next_run=timezone.now() + timedelta(minutes=delay),
            q_options={"save": False},
        )


@transaction.atomic
def anonymize_player(user: User) -> None:
    player = User.objects.get(pk=user.pk)
    if player.is_anonymized:
        return
    if (
        player.role == User.Role.ADMIN
        and not User.objects.filter(role=User.Role.ADMIN, is_anonymized=False)
        .exclude(pk=player.pk)
        .exists()
    ):
        raise ValidationError(_("Assign another administrator before deleting your data."))

    accounts = SocialAccount.objects.filter(user=player)
    if player.discord_channel_id:
        discord_id = accounts.filter(provider="discord").values_list("uid", flat=True).first()
        if discord_id:
            async_task(_DELETE_CHANNEL, discord_id, player.discord_channel_id, save=False)

    remove_player_memberships(player)
    account = MinecraftAccount.objects.filter(user=player)
    uuid = account.values_list("uuid", flat=True).first()
    _clear_player_sessions(player, uuid)
    _clear_minecraft_cache(player, uuid)
    account.update(
        user=None,
        nickname=None,
        uuid=None,
        verified=False,
        verified_at=None,
        nickname_synced_at=None,
    )
    accounts.delete()
    player.notifications.all().delete()
    player.username = secrets.token_hex(24)
    player.set_unusable_password()
    player.display_name = player.avatar_url = player.discord_channel_id = None
    player.notify_channel = User.NotifyChannel.SITE
    player.reminder_minutes = None
    player.timezone = None
    player.is_anonymized = True
    player.anonymized_at = now_ts()
    player.save()
    if player.role != User.Role.PLAYER:
        record_audit(actor_user=player, action="anonymize", object_type="user", object_id=player.pk)
