import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from difflib import unified_diff
from hashlib import sha256
from zoneinfo import ZoneInfo

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.signing import BadSignature, Signer
from django.db import transaction
from django.db.models import (
    BigIntegerField,
    Case,
    CharField,
    Exists,
    F,
    Func,
    OuterRef,
    Q,
    QuerySet,
    Value,
    When,
)
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce, NullIf
from django.db.transaction import TransactionManagementError
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts import mojang
from accounts.models import MinecraftAccount, User, UserRole
from core.models import ApiKey, AuditLog, RulesVersion
from core.time import now_ts, valid_timezone
from seasons.models import Race, Season
from teams.models import Ban, ChangeRequest, Membership, Team

_ROLE_LEVEL = {
    UserRole.PLAYER: 0,
    UserRole.HELPER: 1,
    UserRole.ORGANIZER: 2,
    UserRole.ADMIN: 3,
}


def has_role(user: User | AnonymousUser, minimum: UserRole) -> bool:
    """Роль даёт доступ к действиям своего уровня и всех уровней ниже."""
    return (
        user.is_authenticated
        and user.is_active
        and minimum in _ROLE_LEVEL
        and _ROLE_LEVEL.get(user.role, -1) >= _ROLE_LEVEL[minimum]
    )


def record_audit(
    *,
    actor_user: User | None,
    actor_api_key: ApiKey | None = None,
    action: str,
    object_type: str,
    object_id: int | None,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
) -> AuditLog:
    """Вызывать внутри того же блока atomic, в котором изменяется объект."""
    if not transaction.get_connection().in_atomic_block:
        raise TransactionManagementError("record_audit requires transaction.atomic()")

    return AuditLog.objects.create(
        actor_user=actor_user,
        actor_api_key=actor_api_key,
        action=action,
        object_type=object_type,
        object_id=object_id,
        before=before,
        after=after,
    )


def _player_head_id() -> Case:
    return Case(
        When(user__is_anonymized=True, then=None),
        When(account__uuid__isnull=False, account__nickname__isnull=False, then=F("account_id")),
    )


def staff_bans(viewer: User) -> QuerySet:
    if not has_role(viewer, UserRole.HELPER):
        raise PermissionDenied
    at = now_ts()
    return (
        Ban.objects.annotate(
            head_id=_player_head_id(),
            active=Q(revoked_at=None, expires_at__gt=at),
            remaining=F("expires_at") - at,
            duration=F("expires_at") - F("created_at"),
            player=Case(
                When(user__is_anonymized=True, then=Value(_("Anonymous player"))),
                When(account__isnull=False, account__uuid=None, then=Value(_("Anonymous player"))),
                default=Coalesce(
                    NullIf("account__nickname", Value("")),
                    NullIf("user__display_name", Value("")),
                    "account__uuid",
                    Value(_("Player")),
                ),
                output_field=CharField(),
            ),
            comment=Case(
                When(Q(user=viewer) | Q(account__user=viewer), then=Value("")),
                default=F("admin_comment"),
                output_field=CharField(),
            ),
        )
        .order_by("-active", "-created_at", "-pk")
        .values(
            "pk",
            "player",
            "head_id",
            "user_id",
            "season__name",
            "created_at",
            "duration",
            "remaining",
            "reason",
            "comment",
            "active",
            "revoked_at",
        )
    )


def staff_audit_entries() -> QuerySet[AuditLog]:
    """Роль автора могла измениться. Личные действия не относятся к модерации."""
    return AuditLog.objects.filter(
        Q(object_type__in=("season", "race", "rules_version"))
        | Q(object_type="team", action__in=("edit_team", "delete", "swap_roles"))
        | Q(object_type="change_request", action="create", after__kind="swap")
        | Q(object_type="user", action="role_change")
        | Q(
            object_type="change_request",
            action__in=("request_approved", "request_rejected", "request_cancelled"),
        )
        | Q(object_type="membership", action__in=("game_role_change", "staff_add"))
        | Q(action__in=("ban", "unban", "kick", "move", "score_change"))
        | Q(object_type__in=("ban", "score_entry", "api_key"))
    )


def _audit_object_name() -> Case:
    """Читаем актуальные имена без копирования персональных данных в журнал."""
    pk = OuterRef("object_id")
    users = User.objects.filter(pk=pk).annotate(
        label=Case(
            When(is_anonymized=True, then=Value(_("Anonymous player"))),
            default=Coalesce(NullIf("display_name", Value("")), "minecraft_account__nickname"),
        )
    )
    player = Case(
        When(account__isnull=False, account__uuid=None, then=Value(_("Anonymous player"))),
        When(user__is_anonymized=True, then=Value(_("Anonymous player"))),
        default=Coalesce("account__nickname", "user__display_name"),
    )
    score_player = Case(
        When(uuid=None, then=Value(_("Anonymous player"))),
        When(user__is_anonymized=True, then=Value(_("Anonymous player"))),
        default=F("nickname"),
    )
    # После исключения самой записи membership уже нет.
    kicked_user = User.objects.filter(pk=OuterRef("before__user_id"))
    kicked_account = MinecraftAccount.objects.filter(pk=OuterRef("before__account_id"))
    kicked_name = Case(
        When(Exists(kicked_account.filter(uuid=None)), then=Value(_("Anonymous player"))),
        When(Exists(kicked_user.filter(is_anonymized=True)), then=Value(_("Anonymous player"))),
        default=Coalesce(kicked_account.values("nickname"), kicked_user.values("display_name")),
    )
    return Case(
        When(object_type="user", then=users.values("label")),
        When(object_type="season", then=Season.objects.filter(pk=pk).values("name")),
        When(object_type="race", then=Race.objects.filter(pk=pk).values("name")),
        When(object_type="team", then=Team.objects.filter(pk=pk).values("name")),
        When(object_type="api_key", then=ApiKey.objects.filter(pk=pk).values("name")),
        When(
            object_type="score_entry",
            then=MinecraftAccount.objects.filter(
                pk=Coalesce(OuterRef("after__account_id"), OuterRef("before__account_id"))
            ).values(label=score_player),
        ),
        When(
            object_type="change_request",
            then=ChangeRequest.objects.filter(pk=pk).values("team__name"),
        ),
        When(object_type="membership", action="kick", before__isnull=False, then=kicked_name),
        When(object_type="membership", then=Membership.objects.filter(pk=pk).values(label=player)),
        When(object_type="ban", then=Ban.objects.filter(pk=pk).values(label=player)),
        output_field=CharField(),
    )


def _audit_object_avatar() -> Case:
    """Берём аватар только там, где источником имени служит профиль Discord."""
    pk = OuterRef("object_id")
    users = User.objects.filter(is_anonymized=False, display_name__isnull=False).exclude(
        display_name=""
    )
    discord_only = Q(user__is_anonymized=False, account__nickname=None) & (
        Q(account=None) | Q(account__uuid__isnull=False)
    )
    account = MinecraftAccount.objects.filter(pk=OuterRef("before__account_id"))
    return Case(
        When(object_type="user", then=users.filter(pk=pk).values("avatar_url")),
        When(
            object_type="membership",
            action="kick",
            before__isnull=False,
            then=Case(
                When(Exists(account.filter(Q(uuid=None) | Q(nickname__isnull=False))), then=None),
                default=users.filter(pk=OuterRef("before__user_id")).values("avatar_url"),
            ),
        ),
        When(
            object_type="membership",
            then=Membership.objects.filter(discord_only, pk=pk).values("user__avatar_url"),
        ),
        When(
            object_type="ban",
            then=Ban.objects.filter(discord_only, pk=pk).values("user__avatar_url"),
        ),
        output_field=CharField(),
    )


def _audit_head_id() -> Case:
    """Голова только для объектов, у которых журнал показывает ник Minecraft."""
    pk = OuterRef("object_id")
    accounts = MinecraftAccount.objects.filter(uuid__isnull=False, nickname__isnull=False).exclude(
        user__is_anonymized=True
    )
    kicked = accounts.filter(pk=OuterRef("before__account_id"))
    anonymous = User.objects.filter(pk=OuterRef("before__user_id"), is_anonymized=True)
    return Case(
        When(
            object_type="user",
            then=accounts.filter(user_id=pk)
            .filter(Q(user__display_name=None) | Q(user__display_name=""))
            .values("pk"),
        ),
        When(
            object_type="score_entry",
            then=accounts.filter(
                pk=Coalesce(OuterRef("after__account_id"), OuterRef("before__account_id"))
            ).values("pk"),
        ),
        When(
            object_type="membership",
            action="kick",
            before__isnull=False,
            then=Case(When(Exists(anonymous), then=None), default=kicked.values("pk")),
        ),
        When(
            object_type="membership",
            then=Membership.objects.filter(pk=pk).values(head=_player_head_id()),
        ),
        When(object_type="ban", then=Ban.objects.filter(pk=pk).values(head=_player_head_id())),
        output_field=BigIntegerField(),
    )


def filter_audit(
    entries: QuerySet[AuditLog],
    *,
    zone: str | None,
    action: str,
    actor: str,
    object_type: str,
    object_id: int | None,
    start: date | None,
    end: date | None,
) -> QuerySet[AuditLog]:
    if action:
        entries = entries.filter(action=action)
    if actor == "unknown":
        entries = entries.filter(actor_user=None, actor_api_key=None)
    elif actor.startswith("key:"):
        entries = entries.filter(actor_api_key_id=int(actor.removeprefix("key:")))
    elif actor:
        entries = entries.filter(actor_user_id=int(actor))
    if object_type:
        entries = entries.filter(object_type=object_type)
    if object_id is not None:
        entries = entries.filter(object_id=object_id)

    tz = ZoneInfo(zone if zone and valid_timezone(zone) else "Europe/Moscow")
    if start:
        entries = entries.filter(created_at__gte=datetime.combine(start, time.min, tz).timestamp())
    if end and end < date.max:
        tomorrow = end + timedelta(days=1)
        entries = entries.filter(
            created_at__lt=datetime.combine(tomorrow, time.min, tz).timestamp()
        )
    return (
        entries.select_related("actor_user", "actor_api_key")
        .annotate(
            object_name=_audit_object_name(),
            object_avatar=_audit_object_avatar(),
            head_id=_audit_head_id(),
            active_ban=Exists(
                Ban.objects.filter(
                    pk=OuterRef("object_id"), revoked_at=None, expires_at__gt=now_ts()
                )
            ),
        )
        .order_by("-created_at", "-pk")
    )


@transaction.atomic
def publish_rules(*, actor: User, body: str, base_version: int) -> RulesVersion:
    author = User.objects.filter(pk=actor.pk, is_anonymized=False).first()
    if not author or not has_role(author, UserRole.ORGANIZER):
        raise PermissionDenied
    current = RulesVersion.objects.first()
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    if not body.strip():
        raise ValidationError(_("Enter the rules text."))
    if current and current.body == body:
        return current
    if base_version != (current.pk if current else 0):
        raise ValidationError(
            _(
                "The rules have changed. "
                "Compare your draft with the latest version before publishing."
            )
        )
    version = RulesVersion.objects.create(body=body, author=author)
    record_audit(
        actor_user=author,
        action="publish_rules",
        object_type="rules_version",
        object_id=version.pk,
        before={"version": current.pk} if current else None,
        after={"version": version.pk},
    )
    return version


RULE_MENTION = re.compile(
    r"@\{([1-9][0-9]{0,18})\}"
    r"|(?<![\w#/:])#([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    r"|[A-Za-z0-9_]{1,16})(?![\w-])"
)
_AVATAR = re.compile(
    r"https://cdn\.discordapp\.com/(?:avatars/[0-9]+/[A-Za-z0-9_]+|embed/avatars/[0-9]+)\.png(?:\?size=128)?"
)
_MC_SIGNER = Signer(salt="rules-minecraft")


def discord_avatar(url: str | None) -> str:
    return url if url and _AVATAR.fullmatch(url) else ""


@dataclass(frozen=True)
class RuleMention:
    name: str
    avatar: str = ""
    username: str = ""
    minecraft: str = ""


def rule_mentions(texts: Iterable[str]) -> dict[str, RuleMention]:
    ids = set()
    mentions = {}
    for text in texts:
        for match in RULE_MENTION.finditer(text):
            if match[1]:
                ids.add(int(match[1]))
            else:
                value = match[2].lower().replace("-", "")
                mentions[match[0]] = RuleMention(match[0], minecraft=_MC_SIGNER.sign(value))
    discord = (
        SocialAccount.objects.filter(provider="discord", user_id=OuterRef("pk"))
        .annotate(
            handle_type=Func(
                F("extra_data"), Value("$.username"), function="JSON_TYPE", output_field=CharField()
            )
        )
        .filter(handle_type="text")
    )
    users = User.objects.filter(pk__in=[pk for pk in ids if pk < 2**63]).values(
        "pk",
        "display_name",
        "avatar_url",
        "is_anonymized",
        discord_name=discord.annotate(handle=KT("extra_data__username")).values("handle")[:1],
    )
    for user in users:
        key = "@{" + str(user["pk"]) + "}"
        if user["is_anonymized"]:
            mentions[key] = RuleMention(_("Anonymous player"))
            continue
        avatar = user["avatar_url"] or ""
        username = user["discord_name"]
        mentions[key] = RuleMention(
            user["display_name"] or _("Player"),
            discord_avatar(avatar),
            username
            if isinstance(username, str) and re.fullmatch(r"[a-zA-Z0-9_.]{1,32}", username)
            else "",
        )
    return mentions


def rule_minecraft_profile(reference: str) -> mojang.Profile | None:
    try:
        value = _MC_SIGNER.unsign(reference)
    except BadSignature:
        return None
    return mojang.mention_profile(value)


def rules_diff(previous: RulesVersion | None, version: RulesVersion) -> list[str]:
    before = previous.body.split("\n") if previous else []
    # Имена файлов заменяет заголовок с номерами версий.
    return list(unified_diff(before, version.body.split("\n"), lineterm=""))[2:]


_API_KEY_PREFIX_LENGTH = 12


def _api_key_state(key: ApiKey) -> dict[str, object]:
    return {
        "name": key.name,
        "can_read": key.can_read,
        "can_write_scores": key.can_write_scores,
        "can_change_status": key.can_change_status,
        "revoked_at": key.revoked_at,
    }


def _require_key_manager(actor: User) -> None:
    if not isinstance(actor, User) or not has_role(User.objects.get(pk=actor.pk), UserRole.ADMIN):
        raise PermissionDenied


@sensitive_variables()
@transaction.atomic
def create_api_key(
    *,
    actor: User,
    name: str,
    can_read: bool,
    can_write_scores: bool,
    can_change_status: bool = False,
) -> tuple[ApiKey, str]:
    _require_key_manager(actor)
    name = name.strip()
    if not name:
        raise ValidationError(_("Enter a key name."))
    if not (can_read or can_write_scores or can_change_status):
        raise ValidationError(_("Select at least one permission."))

    secret = "er_" + secrets.token_urlsafe(32)
    key = ApiKey.objects.create(
        name=name,
        prefix=secret[:_API_KEY_PREFIX_LENGTH],
        key_hash=sha256(secret.encode()).hexdigest(),
        can_read=can_read,
        can_write_scores=can_write_scores,
        can_change_status=can_change_status,
        created_by=actor,
    )
    record_audit(
        actor_user=actor,
        action="create",
        object_type="api_key",
        object_id=key.pk,
        after=_api_key_state(key),
    )
    return key, secret


@sensitive_variables()
def authenticate_api_key(secret: str) -> ApiKey | None:
    """Обновляем время только у действующего ключа с совпадающим секретом."""
    if not isinstance(secret, str) or not re.fullmatch(r"er_[A-Za-z0-9_-]{43}", secret):
        return None
    key = ApiKey.objects.filter(prefix=secret[:_API_KEY_PREFIX_LENGTH], revoked_at=None).first()
    if key is None or not secrets.compare_digest(key.key_hash, sha256(secret.encode()).hexdigest()):
        return None
    key.last_used_at = now_ts()
    if not ApiKey.objects.filter(pk=key.pk, revoked_at=None).update(last_used_at=key.last_used_at):
        return None
    return key


@transaction.atomic
def revoke_api_key(*, actor: User, key_id: int) -> bool:
    _require_key_manager(actor)
    key = ApiKey.objects.get(pk=key_id)
    if key.revoked_at is not None:
        return False
    before = _api_key_state(key)
    key.revoked_at = now_ts()
    key.save(update_fields=["revoked_at"])
    record_audit(
        actor_user=actor,
        action="revoke_api_key",
        object_type="api_key",
        object_id=key.pk,
        before=before,
        after=_api_key_state(key),
    )
    return True
