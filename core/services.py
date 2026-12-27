import re
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from difflib import unified_diff
from zoneinfo import ZoneInfo

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, CharField, Exists, F, OuterRef, Q, QuerySet, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.db.transaction import TransactionManagementError
from django.utils.translation import gettext as _

from accounts.models import MinecraftAccount, User, UserRole
from core.models import AuditLog, RulesVersion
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
    actor_user: User,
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
        action=action,
        object_type=object_type,
        object_id=object_id,
        before=before,
        after=after,
    )


def staff_bans(viewer: User) -> QuerySet:
    if not has_role(viewer, UserRole.HELPER):
        raise PermissionDenied
    at = now_ts()
    return (
        Ban.objects.annotate(
            active=Q(revoked_at=None, expires_at__gt=at),
            remaining=F("expires_at") - at,
            duration=F("expires_at") - F("created_at"),
            player=Case(
                When(user__is_anonymized=True, then=Value(_("Anonymous player"))),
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
        | Q(object_type="user", action="role_change")
        | Q(
            object_type="change_request",
            action__in=("request_approved", "request_rejected", "request_cancelled"),
        )
        | Q(object_type="membership", action__in=("game_role_change", "staff_add"))
        | Q(action__in=("ban", "unban", "kick", "move", "score_change"))
        | Q(object_type__in=("ban", "score_entry"))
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
        When(Exists(kicked_user.filter(is_anonymized=True)), then=Value(_("Anonymous player"))),
        default=Coalesce(kicked_account.values("nickname"), kicked_user.values("display_name")),
    )
    return Case(
        When(object_type="user", then=users.values("label")),
        When(object_type="season", then=Season.objects.filter(pk=pk).values("name")),
        When(object_type="race", then=Race.objects.filter(pk=pk).values("name")),
        When(object_type="team", then=Team.objects.filter(pk=pk).values("name")),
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


RULE_MENTION = re.compile(r"@\{([1-9][0-9]{0,18})\}")


def rule_mention_names(texts: Iterable[str]) -> dict[str, str]:
    ids = {int(number) for text in texts for number in RULE_MENTION.findall(text)}
    users = User.objects.filter(pk__in=[pk for pk in ids if pk < 2**63]).only(
        "display_name", "is_anonymized"
    )
    return {
        str(user.pk): _("Anonymous player")
        if user.is_anonymized
        else user.display_name or _("Player")
        for user in users
    }


def rules_diff(previous: RulesVersion | None, version: RulesVersion) -> list[str]:
    before = previous.body.split("\n") if previous else []
    # Имена файлов заменяет заголовок с номерами версий.
    return list(unified_diff(before, version.body.split("\n"), lineterm=""))[2:]
