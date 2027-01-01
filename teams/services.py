from collections import Counter
from dataclasses import dataclass
from secrets import choice, token_urlsafe
from uuid import UUID, uuid4

from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.utils.crypto import salted_hmac
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django_q.models import Schedule

from accounts.models import MinecraftAccount, User
from accounts.mojang import Profile
from core.models import ApiKey
from core.services import has_role, record_audit
from core.time import now_ts
from seasons.models import Race, Season
from seasons.services import nearest_race, registration_closed_reason
from teams.models import (
    TEAM_NAME_MAX_LENGTH,
    Ban,
    ChangeRequest,
    GameRole,
    Invite,
    Membership,
    Team,
    TeamColor,
)


def has_active_ban(season: Season, user: User | None, account: MinecraftAccount) -> bool:
    target = Q(account=account)
    if user is not None:
        target |= Q(user=user)
    return Ban.objects.filter(
        Q(season=None) | Q(season=season),
        target,
        revoked_at=None,
        expires_at__gt=now_ts(),
    ).exists()


def eligible_account(season: Season, user: User, *, creating: bool = True) -> MinecraftAccount:
    if reason := registration_closed_reason(season, user):
        raise ValidationError(reason)
    account = MinecraftAccount.objects.filter(user=user, uuid__isnull=False).first()
    if not account:
        raise ValidationError(_("Link a Minecraft account in your profile first."))
    if has_active_ban(season, user, account):
        raise ValidationError(_("You are banned from participating in this season."))
    if season.require_verification and not account.verified:
        raise ValidationError(_("This season requires Microsoft verification."))
    if season.memberships.filter(Q(user=user) | Q(account=account)).exists():
        raise ValidationError(_("You already belong to a team in this season."))
    if creating and season.teams.count() >= season.max_teams:
        raise ValidationError(_("The season has reached its team limit."))
    return account


class RoleLimitExceeded(ValidationError):
    """Можно повторить заявку с другой ролью."""


def _check_team_size(team: Team) -> None:
    if team.memberships.count() >= team.season.max_team_size:
        raise ValidationError(_("This team is full."))


def _check_role_limits(
    season: Season, *, team: Team | None, added: tuple[str, ...], removed: tuple[str, ...] = ()
) -> None:
    if any(role not in GameRole.values for role in added):
        raise ValidationError(_("Choose a valid game role."))
    # При обмене проверяем только роли, для которых нужно дополнительное место.
    increases = Counter(added) - Counter(removed)
    for limit in season.role_limits.filter(game_role__in=increases.keys()):
        role = limit.game_role
        occupied = team.memberships.filter(game_role=role).count() if team else 0
        if occupied + increases[role] > limit.max_per_team:
            raise RoleLimitExceeded(
                _("No places available for the role “%(role)s”. Team limit: %(limit)s.")
                % {"role": GameRole(role).label, "limit": limit.max_per_team}
            )


def _validate_team_details(
    season: Season, name: str, color: str, *, exclude_id: int | None = None
) -> str:
    """Вызывать внутри транзакции записи. SQLite не учитывает регистр кириллицы."""
    name = name.strip()
    if not name or len(name) > TEAM_NAME_MAX_LENGTH:
        raise ValidationError(_("Enter a team name of up to 30 characters."))
    if color not in TeamColor.values:
        raise ValidationError(_("Choose a valid team color."))
    others = season.teams.exclude(pk=exclude_id)
    for existing, taken in others.values_list("name", "color"):
        if existing.casefold() == name.casefold():
            raise ValidationError(_("This team name is already taken."))
        if taken == color:
            raise ValidationError(_("This team color is already taken."))
    return name


@transaction.atomic
def create_team(
    *,
    season_id: int,
    user: User,
    name: str,
    color: str,
    game_role: str,
    access_mode: str = Team.AccessMode.OPEN,
) -> Team:
    season = Season.objects.get(pk=season_id)
    user = User.objects.get(pk=user.pk)
    account = eligible_account(season, user)
    name = _validate_team_details(season, name, color)
    _check_role_limits(season, team=None, added=(game_role,))
    validate_access_mode(access_mode)
    team = Team.objects.create(season=season, name=name, color=color, access_mode=access_mode)
    Membership.objects.create(
        season=season, team=team, user=user, account=account, game_role=game_role, is_captain=True
    )
    if user.role != User.Role.PLAYER:
        record_audit(
            actor_user=user,
            action="create",
            object_type="team",
            object_id=team.pk,
            after={
                "season_id": season.pk,
                "name": name,
                "color": color,
                "game_role": game_role,
                "access_mode": access_mode,
            },
        )
    return team


def validate_access_mode(access_mode: str) -> None:
    if access_mode not in Team.AccessMode.values:
        raise ValidationError(_("Choose a valid team access mode."))


def _captain(*, season_id: int, team_id: int, user: User) -> Membership:
    captain = (
        Membership.objects.select_related("team", "season", "user")
        .filter(
            team_id=team_id,
            season_id=season_id,
            team__season_id=season_id,
            season__archived_at=None,
            user=user,
            is_captain=True,
        )
        .first()
    )
    if captain is None:
        raise ValidationError(_("Only the team captain can perform this action."))
    return captain


@dataclass(frozen=True)
class TeamEditor:
    team: Team
    actor: User
    can_delete: bool


def team_editor(*, season_id: int, team_id: int, user: User) -> TeamEditor:
    actor = User.objects.filter(pk=user.pk, is_anonymized=False).first()
    if actor is None:
        raise PermissionDenied
    if has_role(actor, User.Role.HELPER):
        team = Team.objects.select_related("season").get(
            pk=team_id, season_id=season_id, season__archived_at=None
        )
        can_delete = (
            has_role(actor, User.Role.ORGANIZER)
            or team.memberships.filter(user=actor, season_id=season_id, is_captain=True).exists()
        )
        return TeamEditor(team, actor, can_delete)
    captain = _captain(season_id=season_id, team_id=team_id, user=actor)
    if reason := registration_closed_reason(captain.season, actor):
        raise ValidationError(reason)
    return TeamEditor(captain.team, actor, can_delete=True)


def _team_captains(*teams: Team) -> QuerySet[User]:
    return User.objects.filter(
        memberships__team_id__in=[team.pk for team in teams if team.pk],
        memberships__is_captain=True,
        is_anonymized=False,
    ).distinct()


def _notify_member_change(
    member: Membership,
    event_key: str,
    action: str,
    *,
    destination: Team | None = None,
    role: str | None = None,
    notify_captain: bool = True,
) -> None:
    from accounts.services import notify_team_event

    data: dict[str, str | int] = {
        "team_name": member.team.name,
        "team_id": member.team_id,
        "season_id": member.season_id,
    }
    if destination:
        data["destination"] = destination.name
        data["destination_id"] = destination.pk
    if role:
        data["role"] = role
    if member.user_id:
        notify_team_event(member.user, event_key, f"team_{action}", data)
    if not notify_captain:
        return
    teams = (member.team, destination) if destination else (member.team,)
    target = (
        {"account_id": member.account_id} if member.account_id else {"player_id": member.user_id}
    )
    for captain in _team_captains(*teams).exclude(pk=member.user_id):
        notify_team_event(captain, event_key, f"team_member_{action}", data | target)


@transaction.atomic
def edit_team(
    *, season_id: int, team_id: int, user: User, name: str | None = None, color: str | None = None
) -> None:
    editor = team_editor(season_id=season_id, team_id=team_id, user=user)
    team = editor.team
    color = team.color if color is None else color
    name = _validate_team_details(
        team.season, team.name if name is None else name, color, exclude_id=team.pk
    )
    before = {"name": team.name, "color": team.color}
    after = {"name": name, "color": color}
    if before == after:
        return
    team.name, team.color = name, color
    team.save(update_fields=["name", "color"])
    if before["name"] != name:
        from accounts.services import notify_team_event

        for captain in _team_captains(team):
            notify_team_event(
                captain,
                f"rename:{uuid4()}",
                "team_renamed",
                {
                    "team_name": before["name"],
                    "season_id": team.season_id,
                    "team_id": team.pk,
                    "new_name": name,
                },
            )
    if editor.actor.role != User.Role.PLAYER:
        record_audit(
            actor_user=editor.actor,
            action="edit_team",
            object_type="team",
            object_id=team.pk,
            before=before,
            after=after,
        )


def team_captain(*, season_id: int, team_id: int, user: User) -> Membership:
    captain = _captain(season_id=season_id, team_id=team_id, user=user)
    if captain.season.status != Season.Status.RUNNING:
        raise ValidationError(_("Team access can only be changed during a running season."))
    return captain


@transaction.atomic
def change_team_access(*, season_id: int, team_id: int, user: User, access_mode: str) -> None:
    captain = team_captain(season_id=season_id, team_id=team_id, user=user)
    validate_access_mode(access_mode)
    team = captain.team
    previous = team.access_mode
    if previous == access_mode:
        return
    team.access_mode = access_mode
    team.save(update_fields=["access_mode"])
    team.invites.filter(is_active=True).update(is_active=False)
    if captain.user.role != User.Role.PLAYER:
        record_audit(
            actor_user=captain.user,
            action="settings_change",
            object_type="team",
            object_id=team.pk,
            before={"access_mode": previous},
            after={"access_mode": access_mode},
        )


INVITE_HOURS = {
    1: gettext_lazy("1 hour"),
    24: gettext_lazy("24 hours"),
    168: gettext_lazy("7 days"),
}


def invite_captain(*, season_id: int, team_id: int, user: User) -> Membership:
    captain = team_captain(season_id=season_id, team_id=team_id, user=user)
    if captain.team.access_mode != Team.AccessMode.INVITE:
        raise ValidationError(_("This team does not accept invitations."))
    return captain


def active_invites(team: Team) -> QuerySet[Invite]:
    return team.invites.filter(is_active=True, expires_at__gt=now_ts())


@transaction.atomic
def create_invite(
    *, season_id: int, team_id: int, user: User, hours: int, request_id: UUID | None = None
) -> Invite:
    captain = invite_captain(season_id=season_id, team_id=team_id, user=user)
    if hours not in INVITE_HOURS:
        raise ValidationError(_("Choose a valid invitation duration."))
    # Повтор той же формы даёт тот же код, но из открытого ID формы код не получить.
    digest = salted_hmac(
        "teams.invite", f"{team_id}:{user.pk}:{request_id or uuid4()}", algorithm="sha256"
    ).digest()
    code = urlsafe_base64_encode(digest[:16])
    existing = captain.team.invites.filter(created_by=user, code=code).first()
    if existing:
        return existing
    created = now_ts()
    if user.created_invites.filter(created_at__gt=created - 60).count() >= 10:
        raise ValidationError(_("You can create up to 10 invitations per minute."))
    invite = Invite.objects.create(
        team=captain.team,
        code=code,
        created_by=user,
        created_at=created,
        expires_at=created + hours * 3600,
    )
    if captain.user.role != User.Role.PLAYER:
        record_audit(
            actor_user=captain.user,
            action="create",
            object_type="invite",
            object_id=invite.pk,
            after={"team_id": team_id, "expires_at": invite.expires_at, "is_active": True},
        )
    return invite


@transaction.atomic
def revoke_invite(*, season_id: int, team_id: int, user: User, invite_id: int) -> None:
    captain = invite_captain(season_id=season_id, team_id=team_id, user=user)
    if not active_invites(captain.team).filter(pk=invite_id).update(is_active=False):
        raise ValidationError(_("This invitation is invalid or has expired."))
    if captain.user.role != User.Role.PLAYER:
        record_audit(
            actor_user=captain.user,
            action="revoke",
            object_type="invite",
            object_id=invite_id,
            before={"is_active": True},
            after={"is_active": False},
        )


def join_account(team: Team, user: User, *, code: str | None = None) -> MinecraftAccount:
    if code is not None:
        if (
            team.access_mode != Team.AccessMode.INVITE
            or not code
            or not active_invites(team).filter(code=code).exists()
        ):
            raise ValidationError(_("This invitation is invalid or has expired."))
    elif team.access_mode != Team.AccessMode.OPEN:
        raise ValidationError(_("This team is not open for joining."))
    if team.season.archived_at is not None:
        raise ValidationError(_("This team is not open for joining."))
    account = eligible_account(team.season, user, creating=False)
    _check_team_size(team)
    return account


@transaction.atomic
def join_team(
    *, season_id: int, team_id: int, user: User, game_role: str, code: str | None = None
) -> Membership:
    try:
        team = Team.objects.select_related("season").get(pk=team_id, season_id=season_id)
    except Team.DoesNotExist as error:
        raise ValidationError(_("This team is no longer available.")) from error
    user = User.objects.get(pk=user.pk)
    account = join_account(team, user, code=code)
    _check_role_limits(team.season, team=team, added=(game_role,))
    member = Membership.objects.create(
        season=team.season, team=team, user=user, account=account, game_role=game_role
    )
    if user.role != User.Role.PLAYER:
        record_audit(
            actor_user=user,
            action="join",
            object_type="membership",
            object_id=member.pk,
            after={
                "season_id": season_id,
                "team_id": team_id,
                "account_id": account.pk,
                "game_role": game_role,
            },
        )
    return member


def addition_target(*, season_id: int, team_id: int, user: User) -> tuple[Team, User]:
    actor = User.objects.filter(pk=user.pk, is_anonymized=False).first()
    if not actor:
        raise PermissionDenied
    if has_role(actor, User.Role.HELPER):
        team = (
            Team.objects.select_related("season")
            .filter(pk=team_id, season_id=season_id, season__archived_at=None)
            .first()
        )
        if not team:
            raise ValidationError(_("This team is no longer available."))
        return team, actor
    captain = _captain(season_id=season_id, team_id=team_id, user=user)
    if captain.team.access_mode != Team.AccessMode.MANUAL:
        raise ValidationError(_("Manual additions are disabled for this team."))
    if reason := registration_closed_reason(captain.season, captain.user):
        raise ValidationError(reason)
    _check_team_size(captain.team)
    return captain.team, captain.user


def preview_player(
    *, season_id: int, team_id: int, user: User, nickname: str
) -> tuple[str, str, str]:
    from accounts.services import lookup_minecraft, preview_id

    profile = lookup_minecraft(user, nickname)
    addition_target(season_id=season_id, team_id=team_id, user=user)
    token = token_urlsafe(24)
    preview = preview_id(token)
    cache.set(
        f"minecraft:team-add:{user.pk}:{preview}",
        (profile, season_id, team_id, now_ts()),
        timeout=300,
    )
    return profile.nickname, token, preview


def pending_player(
    *, season_id: int, team_id: int, user: User, token: str
) -> tuple[Profile, int, str]:
    from accounts.services import preview_id

    key = f"minecraft:team-add:{user.pk}:{preview_id(token)}"
    pending = cache.get(key)
    if not pending or pending[1:3] != (season_id, team_id):
        raise ValidationError(_("Search for the nickname again before adding the player."))
    return pending[0], pending[-1], key


def _add_account(
    team: Team, account: MinecraftAccount, game_role: str, at: int, *, via_request: bool = False
) -> Membership:
    player = account.user
    member = Membership.objects.create(
        team=team,
        season=team.season,
        user=player,
        account=account,
        game_role=game_role,
        joined_at=at,
    )
    if player is not None:
        start_verification_deadline(member.pk, new_entry=True)
    # По заявке капитан уже получает одно сообщение о решении, включая парную замену.
    _notify_member_change(member, f"add:{member.pk}", "added", notify_captain=not via_request)
    return member


@transaction.atomic
def add_player(
    *, season_id: int, team_id: int, user: User, token: str, game_role: str, confirmation: str = ""
) -> Membership:
    from accounts.services import preview_id

    team, actor = addition_target(season_id=season_id, team_id=team_id, user=user)
    profile, synced_at, key = pending_player(
        season_id=season_id, team_id=team_id, user=user, token=token
    )
    season = team.season
    moderating = has_role(actor, User.Role.HELPER)
    if not moderating:
        _check_role_limits(season, team=team, added=(game_role,))
    at = now_ts()
    account, _created = MinecraftAccount.objects.update_or_create(
        uuid=profile.uuid, defaults={"nickname": profile.nickname, "nickname_synced_at": synced_at}
    )
    _check_open_seat(season, account)
    if moderating:
        exceeded = _roster_limits(
            None, team, actor, confirmation, game_role=game_role, preview=preview_id(token)
        )
    member = _add_account(team, account, game_role, at)
    if moderating:
        record_audit(
            actor_user=actor,
            action="staff_add",
            object_type="membership",
            object_id=member.pk,
            after={
                "season_id": season_id,
                "team_id": team_id,
                "account_id": account.pk,
                "user_id": member.user_id,
                "game_role": game_role,
                "exceeded_limits": exceeded,
            },
        )
    cache.delete(key)
    return member


def _disband_team(team: Team) -> None:
    waiting = [f"rebind:{pk}" for pk in team.memberships.values_list("pk", flat=True)]
    Schedule.objects.filter(func=_WAIT_TASK, name__in=waiting).delete()
    team.delete()


@transaction.atomic
def delete_team(*, season_id: int, team_id: int, user: User, confirmed: bool) -> bool:
    editor = team_editor(season_id=season_id, team_id=team_id, user=user)
    team = editor.team
    if not editor.can_delete:
        raise PermissionDenied
    if not confirmed:
        return False
    from accounts.services import notify_team_event

    for member in team.memberships.filter(user__is_anonymized=False).select_related("user"):
        notify_team_event(
            member.user,
            f"delete:{team_id}",
            "team_deleted",
            {"team_name": team.name, "season_id": team.season_id, "team_id": team_id},
        )
    _disband_team(team)
    if editor.actor.role != User.Role.PLAYER:
        record_audit(
            actor_user=editor.actor,
            action="delete",
            object_type="team",
            object_id=team_id,
            before={"season_id": season_id, "name": team.name, "color": team.color},
        )
    return True


def remove_member(member: Membership) -> int | None:
    """Вызывать внутри транзакции. Возвращает ID нового капитана, если он сменился."""
    team = member.team
    member.delete()
    return _after_departure(team, was_captain=member.is_captain)


def _after_departure(team: Team, *, was_captain: bool) -> int | None:
    registered = list(team.memberships.filter(user_id__isnull=False).values_list("pk", flat=True))
    if not registered:
        _disband_team(team)
    elif was_captain:
        successor = choice(registered)
        team.memberships.filter(pk=successor).update(is_captain=True)
        return successor
    return None


@transaction.atomic
def leave_team(*, season_id: int, team_id: int, user: User) -> None:
    user = User.objects.get(pk=user.pk)
    member = (
        Membership.objects.select_related("team", "season")
        .filter(
            team_id=team_id,
            team__season_id=season_id,
            season_id=season_id,
            season__archived_at=None,
            user=user,
        )
        .first()
    )
    if member is None:
        raise ValidationError(_("You are not a member of this team."))
    if reason := registration_closed_reason(member.season, user):
        raise ValidationError(reason)
    member_id = member.pk
    successor = remove_member(member)
    if user.role != User.Role.PLAYER:
        record_audit(
            actor_user=user,
            action="leave",
            object_type="membership",
            object_id=member_id,
            before={"season_id": season_id, "team_id": team_id, "is_captain": member.is_captain},
            after={"new_captain_membership_id": successor, "disbanded": member.team.pk is None},
        )


_UNVERIFIED = Q(
    season__require_verification=True,
    user__isnull=False,
    account__verified=False,
    account__user_id=F("user_id"),
)
_NEEDS_ACTION = Q(account=None) | _UNVERIFIED


def _awaiting_verification() -> QuerySet[Membership]:
    return (
        Membership.objects.select_related("team", "season", "user")
        .filter(_UNVERIFIED, season__archived_at=None, rebind_deadline_at=None)
        .exclude(season__status=Season.Status.FINISHED)
    )


@transaction.atomic
def expire_rebind_deadlines() -> int:
    # Подстраховка для мест, добавленных вручную без вызова сервиса.
    for member in _awaiting_verification():
        if not _waiting_for_finish(member).exists():
            _start_deadline(member, at=member.joined_at)
    expired = (
        Membership.objects.filter(
            _NEEDS_ACTION, season__archived_at=None, rebind_deadline_at__lte=now_ts()
        )
        .exclude(season__status=Season.Status.FINISHED)
        .select_related("team")
        .order_by("is_captain", "pk")
    )
    count = 0
    for member in expired:
        remove_member(member)
        count += 1
    return count


def deadline_before_start(starts_at: int, *, at: int) -> int:
    """Срок для предстоящего старта. Результат, равный текущему времени, означает исключение."""
    day = 24 * 3600
    if 0 < starts_at - at <= day:
        return max(at, starts_at - 3 * 3600)
    return at + day


_WAIT_TASK = "teams.services.resume_rebind"


def _notify_deadline(member: Membership, kind: str) -> None:
    from accounts.services import create_notification

    data: dict[str, str | int] = {
        "team_name": member.team.name,
        "team_id": member.team_id,
        "season_id": member.season_id,
        "player_id": member.user_id,
    }
    if member.rebind_deadline_at is not None:
        data["deadline_at"] = member.rebind_deadline_at
    create_notification(member.user, kind, data)
    captain = member.team.memberships.select_related("user").filter(is_captain=True).first()
    if captain and captain.user_id and captain.user_id != member.user_id:
        create_notification(captain.user, kind, data)


def _start_deadline(member: Membership, *, at: int, new_entry: bool = False) -> None:
    race = nearest_race(member.season, at=at)
    prefix = "verification" if member.account_id else "rebind"
    if race and race.status == Race.Status.RUNNING:
        member.rebind_deadline_at = None
        Schedule.objects.create(
            name=f"rebind:{member.pk}",
            func=_WAIT_TASK,
            args=f"{race.pk},{member.pk}",
            schedule_type=Schedule.MINUTES,
            minutes=1,
            repeats=-1,
        )
        kind = f"{prefix}_waiting"
    else:
        deadline = deadline_before_start(race.starts_at, at=at) if race else at + 86400
        if deadline <= at:
            if new_entry:
                raise ValidationError(
                    _(
                        "The race starts in three hours or less. The player must verify their "
                        "Minecraft account through Microsoft before you can add them."
                    )
                )
            member.rebind_deadline_at = None
            _notify_deadline(member, f"{prefix}_removed")
            remove_member(member)
            return
        member.rebind_deadline_at = deadline
        kind = f"{prefix}_required"
    member.save(update_fields=["account", "rebind_deadline_at"])
    _notify_deadline(member, kind)


@transaction.atomic
def start_verification_deadline(
    member_id: int, *, linked_at: int | None = None, new_entry: bool = False
) -> None:
    """Вызывать при ручном добавлении игрока или привязке ранее добавленного ника."""
    member = _awaiting_verification().filter(pk=member_id).first()
    if member and not _waiting_for_finish(member).exists():
        _start_deadline(
            member, at=member.joined_at if linked_at is None else linked_at, new_entry=new_entry
        )


def _waiting_for_finish(member: Membership) -> QuerySet[Schedule]:
    return Schedule.objects.filter(func=_WAIT_TASK, name=f"rebind:{member.pk}")


def remove_player_memberships(user: User) -> None:
    """При обезличивании исключаем игрока и из закрытых и архивных сезонов."""
    for member in user.memberships.select_related("team"):
        _waiting_for_finish(member).delete()
        remove_member(member)


def _already_expired(member: Membership, at: int) -> bool:
    if member.rebind_deadline_at is not None and member.rebind_deadline_at <= at:
        remove_member(member)
        return True
    return False


@transaction.atomic
def complete_verification(account: MinecraftAccount, *, at: int) -> None:
    members = (
        current_seats(account.user)
        .filter(account=account, season__require_verification=True)
        .select_related("team")
    )
    for member in members:
        if _already_expired(member, at):
            continue
        _waiting_for_finish(member).delete()
        if member.rebind_deadline_at is not None:
            member.rebind_deadline_at = None
            member.save(update_fields=["rebind_deadline_at"])


def current_seats(user: User) -> QuerySet[Membership]:
    return user.memberships.filter(season__archived_at=None).exclude(
        season__status=Season.Status.FINISHED
    )


def account_change_blocker(user: User) -> str | None:
    at = now_ts()
    for member in current_seats(user).select_related("season"):
        if reason := registration_closed_reason(member.season, user, at=at):
            return _("%(season)s — %(reason)s") % {"season": member.season.name, "reason": reason}
    return None


@transaction.atomic
def detach_memberships(user: User, account: MinecraftAccount, *, at: int) -> None:
    for member in (
        current_seats(user).filter(account=account).select_related("team", "season", "user")
    ):
        if _already_expired(member, at):
            continue
        _waiting_for_finish(member).delete()
        member.account = None
        _start_deadline(member, at=at)


@transaction.atomic
def resume_rebind(race_id: int, member_id: int) -> None:
    waiting = Schedule.objects.filter(
        func=_WAIT_TASK, name=f"rebind:{member_id}", args=f"{race_id},{member_id}"
    )
    if not waiting.exists():
        return
    member = (
        Membership.objects.select_related("season", "team", "user")
        .filter(_NEEDS_ACTION, pk=member_id, rebind_deadline_at=None)
        .first()
    )
    if member is None:
        waiting.delete()
        return
    race = Race.objects.get(pk=race_id, season_id=member.season_id)
    if race.status != Race.Status.FINISHED or race.finished_at is None:
        return
    waiting.delete()
    _start_deadline(member, at=race.finished_at)


def finish_rebind_waits(race: Race) -> None:
    pending = race.season.memberships.filter(_NEEDS_ACTION, rebind_deadline_at=None)
    for member_id in pending.values_list("pk", flat=True):
        resume_rebind(race.pk, member_id)


def _remove_manual_duplicate(entry: Membership, account: MinecraftAccount, user: User) -> None:
    from accounts.services import create_notification

    captain = entry.team.memberships.select_related("user").filter(is_captain=True).first()
    if user.role != User.Role.PLAYER:
        record_audit(
            actor_user=user,
            action="remove_duplicate",
            object_type="membership",
            object_id=entry.pk,
            before={
                "team_id": entry.team_id,
                "account_id": account.pk,
                "season_id": entry.season_id,
            },
        )
    entry.delete()
    if captain and captain.user_id:
        create_notification(
            captain.user,
            "manual_entry_removed",
            {
                "team_name": entry.team.name,
                "team_id": entry.team_id,
                "season_id": entry.team.season_id,
                "account_id": account.pk,
            },
        )


@transaction.atomic
def restore_memberships(user: User, account: MinecraftAccount, *, at: int) -> None:
    """Сначала восстанавливаем действующие места, затем связываем оставшиеся ручные записи."""
    from accounts.services import notify_team_event

    for member in current_seats(user).filter(account=None).select_related("season", "team"):
        if _already_expired(member, at):
            continue
        if has_active_ban(member.season, user, account):
            raise ValidationError(_("You are banned from participating in this season."))
        duplicate = member.season.memberships.select_related("team").filter(account=account).first()
        if duplicate:
            if duplicate.user_id is not None:
                raise ValidationError(_("You already belong to a team in this season."))
            _remove_manual_duplicate(duplicate, account, user)
        _waiting_for_finish(member).delete()
        member.account = account
        member.rebind_deadline_at = None
        member.save(update_fields=["account", "rebind_deadline_at"])

    # Исключение по истёкшему сроку могло расформировать команду вместе с ручной записью.
    pending = (
        account.memberships.filter(user=None, season__archived_at=None)
        .exclude(season__status=Season.Status.FINISHED)
        .select_related("season", "team")
    )
    for member in pending:
        if has_active_ban(member.season, user, account):
            raise ValidationError(_("You are banned from participating in this season."))
        if member.season.memberships.filter(user=user).exists():
            raise ValidationError(_("You already belong to a team in this season."))
        member.user = user
        member.save(update_fields=["user"])
        if member.season.require_verification and not account.verified:
            start_verification_deadline(member.pk, linked_at=at)
            if not Membership.objects.filter(pk=member.pk).exists():
                continue
        if user.role != User.Role.PLAYER:
            record_audit(
                actor_user=user,
                action="link",
                object_type="membership",
                object_id=member.pk,
                before={"user_id": None},
                after={"user_id": user.pk},
            )
        notify_team_event(
            user,
            f"add:{member.pk}",
            "team_added",
            {
                "team_name": member.team.name,
                "team_id": member.team_id,
                "season_id": member.season_id,
            },
        )


def role_swap_candidates(
    captain: Membership, race: Race | None, *, at: int
) -> tuple[list[Membership], list[Membership]]:
    """Ограничения сезона на обмен действуют только во время текущей гонки."""
    from scores.services import roster_fixed

    if (
        not captain.is_captain
        or captain.season.archived_at is not None
        or (captain.rebind_deadline_at is not None and captain.rebind_deadline_at <= at)
        or (
            captain.season.status != Season.Status.RUNNING and captain.user.role == User.Role.PLAYER
        )
    ):
        return [], []
    if race and (captain.season.swap_mode == Season.SwapMode.FORBIDDEN or roster_fixed(race)):
        return [], []
    members = (
        captain.team.memberships.filter(
            Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=at),
            season_id=captain.season_id,
        )
        .select_related("account", "user")
        .order_by("-is_captain", "joined_at", "pk")
    )
    racers = [member for member in members if member.game_role == GameRole.RACER]
    reserves = [
        member
        for member in members
        if member.game_role == GameRole.PIT_STOPPER
        and member.account_id
        and member.account.nickname
    ]
    return racers, reserves


@transaction.atomic
def swap_roles(*, season_id: int, team_id: int, user: User, racer: int, pit_stopper: int) -> bool:
    """Возвращает True, если обмен ожидает решения модерации."""
    captain = _captain(season_id=season_id, team_id=team_id, user=user)
    at = now_ts()
    race = request_race(captain, at=at)
    racers, reserves = role_swap_candidates(captain, race, at=at)
    outgoing = next((member for member in racers if member.pk == racer), None)
    incoming = next((member for member in reserves if member.pk == pit_stopper), None)
    if outgoing is None or incoming is None:
        raise ValidationError(_("This swap is no longer available. Check the current roster."))
    if not race:
        _exchange_roles(captain, outgoing, incoming)
        record_audit(
            actor_user=captain.user,
            action="swap_roles",
            object_type="team",
            object_id=team_id,
            before={"racer_id": racer, "pit_stopper_id": pit_stopper},
            after={"racer_id": pit_stopper, "pit_stopper_id": racer},
        )
        return False

    for member in (incoming, outgoing):
        _check_request_target(race.pk, member.user, member.account)
    common = dict(
        race=race,
        team=captain.team,
        requested_by=captain.user,
        kind=ChangeRequest.Kind.SWAP,
        created_at=at,
    )
    pair = ChangeRequest.objects.create(
        **common,
        target_user=outgoing.user,
        target_account=outgoing.account,
        game_role=GameRole.PIT_STOPPER,
    )
    change = ChangeRequest.objects.create(
        **common,
        target_user=incoming.user,
        target_account=incoming.account,
        game_role=GameRole.RACER,
        paired_request=pair,
    )
    pair.paired_request = change
    pair.save(update_fields=["paired_request"])
    if captain.season.swap_mode == Season.SwapMode.ALLOWED:
        _resolve_request(change, ChangeRequest.Status.APPROVED, captain.user, at, automatic=True)
        return False
    record_audit(
        actor_user=captain.user,
        action="create",
        object_type="change_request",
        object_id=change.pk,
        after={
            "kind": change.kind,
            "race_id": race.pk,
            "team_id": team_id,
            "paired_request_id": pair.pk,
        },
    )
    return True


def _exchange_roles(captain: Membership, outgoing: Membership, incoming: Membership) -> None:
    previous = (outgoing.game_role, incoming.game_role)
    outgoing.game_role, incoming.game_role = incoming.game_role, outgoing.game_role
    _check_role_limits(
        captain.season,
        team=captain.team,
        added=(outgoing.game_role, incoming.game_role),
        removed=previous,
    )
    Membership.objects.bulk_update([outgoing, incoming], ["game_role"])
    from accounts.services import notify_team_event

    event_key = f"swap:{uuid4()}"
    for member in (outgoing, incoming):
        _notify_member_change(
            member, event_key, "role", role=member.game_role, notify_captain=False
        )
    if captain.pk not in (outgoing.pk, incoming.pk):
        notify_team_event(
            captain.user,
            event_key,
            "team_swap",
            {
                "team_name": captain.team.name,
                "team_id": captain.team_id,
                "season_id": captain.team.season_id,
                "account_id": incoming.account_id,
            },
        )


def _moderation_target(
    actor: User, season_id: int, team_id: int, member_id: int
) -> tuple[User, Membership]:
    moderator = User.objects.filter(pk=actor.pk, is_anonymized=False).first()
    if not moderator or not has_role(moderator, User.Role.HELPER):
        raise PermissionDenied
    member = (
        Membership.objects.select_related("team", "account", "user")
        .filter(
            pk=member_id,
            season_id=season_id,
            season__archived_at=None,
            team_id=team_id,
            team__season_id=season_id,
        )
        .first()
    )
    if not member:
        raise ValidationError(_("This player is no longer on the team."))
    return moderator, member


def _member_snapshot(member: Membership) -> dict[str, int | str | None]:
    return {
        "season_id": member.season_id,
        "team_id": member.team_id,
        "user_id": member.user_id,
        "account_id": member.account_id,
        "game_role": member.game_role,
        "is_captain": member.is_captain,
    }


@transaction.atomic
def kick_member(*, actor: User, season_id: int, team_id: int, member_id: int) -> None:
    moderator, member = _moderation_target(actor, season_id, team_id, member_id)
    before = _member_snapshot(member)
    _waiting_for_finish(member).delete()
    successor = remove_member(member)
    _notify_member_change(member, f"kick:{member_id}", "kicked")
    record_audit(
        actor_user=moderator,
        action="kick",
        object_type="membership",
        object_id=member_id,
        before=before,
        after={"new_captain_membership_id": successor, "disbanded": member.team.pk is None},
    )


class RosterConfirmationRequired(ValidationError):
    def __init__(
        self, member: Membership | None, destination: Team, warnings: list[str], token: str
    ) -> None:
        super().__init__(warnings)
        self.member = member
        self.destination = destination
        self.token = token


def _roster_limits(
    member: Membership | None,
    destination: Team,
    actor: User,
    confirmation: str,
    *,
    game_role: str,
    preview: str | None = None,
) -> list[str]:
    warnings = []
    exceeded = []
    adding_place = member is None or destination.pk != member.team_id
    if adding_place:
        try:
            _check_team_size(destination)
        except ValidationError as error:
            warnings.extend(error.messages)
            exceeded.append("team")
    try:
        _check_role_limits(destination.season, team=destination, added=(game_role,))
    except RoleLimitExceeded as error:
        warnings.extend(error.messages)
        exceeded.append("role")
    if not exceeded:
        return []

    # Нельзя подтвердить превышение для другой команды или после изменения ограничений.
    state = [
        actor.pk,
        member.pk if member else preview,
        member.team_id if member else None,
        destination.pk,
        member.game_role if member else None,
        game_role,
        destination.season.max_team_size if adding_place else None,
        warnings,
    ]
    signer = signing.Signer(salt="teams.roster_limits")
    if confirmation:
        try:
            if signer.unsign_object(confirmation) == state:
                return exceeded
        except signing.BadSignature:
            pass
    raise RosterConfirmationRequired(member, destination, warnings, signer.sign_object(state))


def _require_current_place(member: Membership) -> None:
    if member.rebind_deadline_at is not None and member.rebind_deadline_at <= now_ts():
        raise ValidationError(_("This player's place has expired."))


@transaction.atomic
def move_member(
    *,
    actor: User,
    season_id: int,
    team_id: int,
    member_id: int,
    destination_id: int,
    confirmation: str = "",
) -> None:
    moderator, member = _moderation_target(actor, season_id, team_id, member_id)
    _require_current_place(member)
    destination = (
        Team.objects.select_related("season")
        .filter(pk=destination_id, season_id=season_id)
        .exclude(pk=team_id)
        .first()
    )
    if not destination:
        raise ValidationError(_("Choose another team in this season."))
    exceeded = _roster_limits(
        member, destination, moderator, confirmation, game_role=member.game_role
    )
    before = _member_snapshot(member)
    source = member.team
    # Меняем команду и капитанство одним UPDATE, сохраняя ID для задач перепривязки.
    Membership.objects.filter(pk=member_id).update(team=destination, is_captain=False)
    successor = _after_departure(source, was_captain=member.is_captain)
    audit = record_audit(
        actor_user=moderator,
        action="move",
        object_type="membership",
        object_id=member_id,
        before=before,
        after={
            "team_id": destination.pk,
            "is_captain": False,
            "new_captain_membership_id": successor,
            "disbanded": source.pk is None,
            "exceeded_limits": exceeded,
        },
    )
    _notify_member_change(member, f"move:{audit.pk}", "moved", destination=destination)


@transaction.atomic
def change_game_role(
    *,
    actor: User,
    season_id: int,
    team_id: int,
    member_id: int,
    game_role: str,
    confirmation: str = "",
) -> None:
    moderator, member = _moderation_target(actor, season_id, team_id, member_id)
    _require_current_place(member)
    if game_role == member.game_role:
        raise ValidationError(_("The player already has this game role."))
    if game_role == GameRole.RACER and not (member.account_id and member.account.nickname):
        raise ValidationError(_("A racer must have a Minecraft nickname."))
    exceeded = _roster_limits(member, member.team, moderator, confirmation, game_role=game_role)
    Membership.objects.filter(pk=member_id).update(game_role=game_role)
    audit = record_audit(
        actor_user=moderator,
        action="game_role_change",
        object_type="membership",
        object_id=member_id,
        before=_member_snapshot(member),
        after={"game_role": game_role, "exceeded_limits": exceeded},
    )
    _notify_member_change(member, f"role:{audit.pk}", "role", role=game_role)


def _moderator(actor: User) -> User:
    moderator = User.objects.filter(pk=actor.pk, is_anonymized=False).first()
    if not moderator or not has_role(moderator, User.Role.HELPER):
        raise PermissionDenied
    return moderator


def _remove_banned_members(ban: Ban) -> list[dict[str, object]]:
    from accounts.services import create_notification

    target = Q()
    if ban.user_id:
        target |= Q(user_id=ban.user_id)
    if ban.account_id:
        target |= Q(account_id=ban.account_id)
    members = Membership.objects.filter(target, season__archived_at=None)
    if ban.season_id:
        members = members.filter(season_id=ban.season_id)
    removed = []
    removed_teams = []
    # При совпадении двух мест в команде убираем капитана последним.
    for member in members.select_related("team", "account", "user").order_by("is_captain", "pk"):
        team = member.team
        team_info = {"team_id": team.pk, "season_id": team.season_id, "team_name": team.name}
        removed_teams.append(team_info)
        target_id = (
            {"account_id": member.account_id}
            if member.account_id
            else {"player_id": member.user_id}
        )
        snapshot = {"membership_id": member.pk, **_member_snapshot(member)}
        _waiting_for_finish(member).delete()
        successor = remove_member(member)
        removed.append(
            {**snapshot, "new_captain_membership_id": successor, "disbanded": team.pk is None}
        )
        if team.pk is None:
            captain = member.user
        else:
            captain = team.memberships.select_related("user").get(is_captain=True).user
        if captain and captain.pk != ban.user_id:
            create_notification(captain, "player_banned", team_info | target_id)
    if ban.user_id:
        if removed_teams:
            create_notification(ban.user, "ban_removed_from_teams", {"teams": removed_teams})
        else:
            create_notification(ban.user, "ban_issued")
    return removed


@transaction.atomic
def issue_ban(
    *,
    actor: User,
    season_id: int | None,
    hours: int,
    reason: str,
    admin_comment: str = "",
    member: Membership | None = None,
    token: str = "",
) -> Ban:
    from accounts.services import discard_ban_target, pending_ban_target

    at = now_ts()
    if not reason.strip() or hours < 1 or hours > (2**63 - 1 - at) // 3600:
        raise ValidationError(_("Provide a reason and a valid ban duration."))
    if season_id is not None and not Season.objects.filter(pk=season_id, archived_at=None).exists():
        raise ValidationError(_("Season unavailable."))
    if member is not None:
        moderator, current = _moderation_target(actor, member.season_id, member.team_id, member.pk)
        if season_id is not None and current.season_id != season_id:
            raise ValidationError(_("Season unavailable."))
        user = current.user
        account = current.account or MinecraftAccount.objects.filter(user=user).first()
        if user is None:
            user = account.user
    else:
        moderator = _moderator(actor)
        profile = pending_ban_target(moderator, token)
        account, _created = MinecraftAccount.objects.update_or_create(
            uuid=profile.uuid, defaults={"nickname": profile.nickname, "nickname_synced_at": at}
        )
        user = account.user
    ban = Ban.objects.create(
        user=user,
        account=account,
        season_id=season_id,
        reason=reason.strip(),
        admin_comment=admin_comment.strip(),
        issued_by=moderator,
        created_at=at,
        expires_at=at + hours * 3600,
    )
    removed = _remove_banned_members(ban)
    record_audit(
        actor_user=moderator,
        action="ban",
        object_type="ban",
        object_id=ban.pk,
        after={
            "season_id": season_id,
            "user_id": ban.user_id,
            "account_id": ban.account_id,
            "reason": ban.reason,
            "expires_at": ban.expires_at,
            "removed": removed,
        },
    )
    if member is None:
        discard_ban_target(moderator, token)
    return ban


@transaction.atomic
def revoke_ban(*, actor: User, ban_id: int) -> None:
    moderator = _moderator(actor)
    at = now_ts()
    updated = Ban.objects.filter(pk=ban_id, revoked_at=None, expires_at__gt=at).update(
        revoked_at=at, revoked_by=moderator
    )
    if not updated:
        raise ValidationError(_("This ban is no longer active."))
    record_audit(
        actor_user=moderator,
        action="unban",
        object_type="ban",
        object_id=ban_id,
        before={"revoked_at": None},
        after={"revoked_at": at},
    )


def profile_bans(user: User) -> QuerySet:
    target = Q(user=user)
    if account := getattr(user, "minecraft_account", None):
        target |= Q(account=account)
    at = now_ts()
    return (
        Ban.objects.filter(target, revoked_at=None, expires_at__gt=at)
        .order_by("-expires_at", "-pk")
        .values("season__name", "reason", "expires_at", remaining=F("expires_at") - at)
    )


def request_race(captain: Membership, *, at: int) -> Race | None:
    if (
        not captain.is_captain
        or captain.season.status != Season.Status.RUNNING
        or (captain.rebind_deadline_at is not None and captain.rebind_deadline_at <= at)
    ):
        return None
    race = nearest_race(captain.season, at=at)
    return race if race and race.status == Race.Status.RUNNING else None


def request_captain(*, season_id: int, team_id: int, race_id: int, user: User) -> Membership:
    captain = _captain(season_id=season_id, team_id=team_id, user=user)
    race = request_race(captain, at=now_ts())
    if not race or race.pk != race_id:
        raise ValidationError(_("Roster requests are only available during the current race."))
    return captain


def request_roster(team: Team) -> QuerySet[Membership]:
    return (
        team.memberships.filter(
            Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=now_ts()),
            season_id=team.season_id,
        )
        .select_related("user", "account")
        .order_by("-is_captain", "joined_at", "pk")
    )


def _check_request_target(
    race_id: int, user: User | None, account: MinecraftAccount | None
) -> None:
    target = Q()
    if user:
        target |= Q(target_user=user)
    if account:
        target |= Q(target_account=account)
    if ChangeRequest.objects.filter(
        target, race_id=race_id, status=ChangeRequest.Status.PENDING
    ).exists():
        raise ValidationError(_("This player already has a pending request for this race."))


def _check_request_join(captain: Membership, race_id: int, account: MinecraftAccount) -> None:
    _check_open_seat(captain.season, account)
    _check_request_target(race_id, account.user, account)


def _check_open_seat(season: Season, account: MinecraftAccount) -> None:
    if has_active_ban(season, account.user, account):
        raise ValidationError(_("This player is banned from participating in this season."))
    occupied = Q(account=account)
    if account.user_id:
        occupied |= Q(user_id=account.user_id)
    if season.memberships.filter(occupied).exists():
        raise ValidationError(_("This player already belongs to a team in this season."))


def replacement_options(captain: Membership, game_role: str) -> list[Membership] | None:
    """None — свободное место. При лимите роли освободить нужно именно её."""
    if game_role not in GameRole.values:
        raise ValidationError(_("Choose a valid game role."))
    team = captain.team
    size = team.memberships.count()
    limit = captain.season.role_limits.filter(game_role=game_role).first()
    occupied = team.memberships.filter(game_role=game_role).count()
    if size > captain.season.max_team_size or (limit and occupied > limit.max_per_team):
        raise ValidationError(_("One departure cannot free enough space for this player."))
    candidates = request_roster(team)
    if limit and occupied == limit.max_per_team:
        candidates = candidates.filter(game_role=game_role)
    elif size < captain.season.max_team_size:
        return None
    options = list(candidates)
    if not options:
        raise ValidationError(_("No eligible teammate can free a place for this role."))
    return options


def preview_request_join(
    captain: Membership, race_id: int, nickname: str, game_role: str
) -> tuple[Profile, str]:
    from accounts.services import lookup_minecraft, preview_id

    profile = lookup_minecraft(captain.user, nickname)
    account = MinecraftAccount.objects.select_related("user").filter(uuid=profile.uuid).first()
    if account:
        _check_request_join(captain, race_id, account)
    token = token_urlsafe(24)
    cache.set(
        f"minecraft:request:{captain.user_id}:{preview_id(token)}",
        (profile, (captain.pk, captain.team_id, race_id), game_role, now_ts()),
        timeout=300,
    )
    return profile, token


def _create_request_leave(
    captain: Membership, race_id: int, member_id: int, at: int
) -> ChangeRequest:
    member = request_roster(captain.team).filter(pk=member_id).first()
    if not member:
        raise ValidationError(_("Choose a current member of your team."))
    _check_request_target(race_id, member.user, member.account)
    return ChangeRequest.objects.create(
        race_id=race_id,
        team=captain.team,
        requested_by=captain.user,
        kind=ChangeRequest.Kind.LEAVE,
        target_user=member.user,
        target_account=member.account,
        created_at=at,
    )


@transaction.atomic
def submit_change_request(
    *,
    season_id: int,
    team_id: int,
    race_id: int,
    user: User,
    token: str | None = None,
    member_id: int | None = None,
) -> ChangeRequest:
    from accounts.services import preview_id

    captain = request_captain(season_id=season_id, team_id=team_id, race_id=race_id, user=user)
    at = now_ts()
    if token is None:
        if not member_id:
            raise ValidationError(_("Choose a current member of your team."))
        change = _create_request_leave(captain, race_id, member_id, at)
    else:
        key = f"minecraft:request:{user.pk}:{preview_id(token)}"
        pending = cache.get(key)
        if not pending or pending[1] != (captain.pk, team_id, race_id) or pending[3] + 300 <= at:
            raise ValidationError(_("Search for the player again before submitting the request."))
        profile, _target, role, synced_at = pending
        account, _created = MinecraftAccount.objects.get_or_create(
            uuid=profile.uuid,
            defaults={"nickname": profile.nickname, "nickname_synced_at": synced_at},
        )
        _check_request_join(captain, race_id, account)
        options = replacement_options(captain, role)
        paired = None
        if options is not None:
            if member_id not in {option.pk for option in options}:
                raise ValidationError(_("Choose a teammate who can free a place for this role."))
            paired = _create_request_leave(captain, race_id, member_id, at)
        elif member_id is not None:
            raise ValidationError(
                _("A place is available. Submit a join request without a replacement.")
            )
        change = ChangeRequest.objects.create(
            race_id=race_id,
            team=captain.team,
            requested_by=captain.user,
            kind=ChangeRequest.Kind.JOIN,
            game_role=role,
            target_user=account.user,
            target_account=account,
            paired_request=paired,
            created_at=at,
        )
        if paired:
            paired.paired_request = change
            paired.save(update_fields=["paired_request"])
        cache.delete(key)
    if captain.user.role != User.Role.PLAYER:
        record_audit(
            actor_user=captain.user,
            action="create",
            object_type="change_request",
            object_id=change.pk,
            after={
                "kind": change.kind,
                "race_id": race_id,
                "team_id": team_id,
                "paired_request_id": change.paired_request_id,
            },
        )
    return change


def pending_requests() -> QuerySet[ChangeRequest]:
    """Для пары показываем входящего игрока или нового гонщика."""
    return (
        ChangeRequest.objects.filter(status=ChangeRequest.Status.PENDING)
        .filter(
            Q(kind=ChangeRequest.Kind.JOIN)
            | Q(kind=ChangeRequest.Kind.SWAP, game_role=GameRole.RACER)
            | Q(kind=ChangeRequest.Kind.LEAVE, paired_request=None)
        )
        .select_related(
            "race__season",
            "team",
            "requested_by",
            "target_account",
            "target_user",
            "paired_request__target_account",
            "paired_request__target_user",
        )
        .order_by("created_at", "pk")
    )


def _swap_member(members: list[Membership], change: ChangeRequest) -> Membership:
    for member in members:
        if (
            member.user_id == change.target_user_id
            and member.account_id == change.target_account_id
            and member.joined_at <= change.created_at
            and (not member.account or member.account.user_id == member.user_id)
        ):
            return member
    raise ValidationError(_("This swap is no longer available. Check the current roster."))


def _apply_request(change: ChangeRequest, at: int) -> dict[str, object]:
    if not change.requested_by or change.requested_by.is_anonymized:
        raise ValidationError(_("The request author is no longer the team captain."))
    captain = request_captain(
        season_id=change.race.season_id,
        team_id=change.team_id,
        race_id=change.race_id,
        user=change.requested_by,
    )
    if change.kind == ChangeRequest.Kind.SWAP:
        racers, reserves = role_swap_candidates(captain, change.race, at=at)
        outgoing = _swap_member(racers, change.paired_request)
        incoming = _swap_member(reserves, change)
        _exchange_roles(captain, outgoing, incoming)
        return {"racer_id": incoming.pk, "pit_stopper_id": outgoing.pk}
    leave = change if change.kind == ChangeRequest.Kind.LEAVE else change.paired_request
    departing = None
    result = {}
    if leave:
        departing = (
            request_roster(captain.team)
            .filter(
                user_id=leave.target_user_id,
                account_id=leave.target_account_id,
                joined_at__lte=leave.created_at,
            )
            .first()
        )
        if not departing or (departing.account and departing.account.user_id != departing.user_id):
            raise ValidationError(_("The departing player's place or Minecraft link has changed."))
        result["removed_member_id"] = departing.pk
    if change.kind == ChangeRequest.Kind.JOIN:
        account = change.target_account
        if (
            not account
            or not account.uuid
            or not account.nickname
            or account.user_id != change.target_user_id
        ):
            raise ValidationError(_("The incoming player's Minecraft link has changed."))
        _check_open_seat(captain.season, account)
        options = replacement_options(captain, change.game_role)
        if options is not None and departing not in options:
            raise ValidationError(_("The request no longer fits the team or role limit."))
        if (
            departing
            and not account.user_id
            and not captain.team.memberships.exclude(pk=departing.pk)
            .filter(user__isnull=False)
            .exists()
        ):
            raise ValidationError(_("The replacement would leave the team without a captain."))
        # Новичок участвует в выборе преемника капитана.
        result["added_member_id"] = _add_account(
            captain.team, account, change.game_role, at, via_request=True
        ).pk
    if departing:
        _waiting_for_finish(departing).delete()
        result["new_captain_id"] = remove_member(departing)
        result["disbanded"] = departing.team.pk is None
    return result


def _resolve_request(
    change: ChangeRequest,
    status: ChangeRequest.Status,
    actor: User | ApiKey | None,
    at: int,
    *,
    automatic: bool = False,
    cancellation: str = "request_cancelled",
) -> None:
    from accounts.services import create_notification, notify_team_event

    pair = change.paired_request
    swap = change.kind == ChangeRequest.Kind.SWAP
    if swap and (
        not pair
        or pair.kind != change.kind
        or change.game_role != GameRole.RACER
        or pair.game_role != GameRole.PIT_STOPPER
    ):
        raise ValidationError(_("This roster request is no longer pending."))
    if pair and (
        pair.paired_request_id != change.pk
        or (
            not swap
            and (change.kind != ChangeRequest.Kind.JOIN or pair.kind != ChangeRequest.Kind.LEAVE)
        )
        or pair.team_id != change.team_id
        or pair.race_id != change.race_id
        or pair.requested_by_id != change.requested_by_id
        or pair.status != ChangeRequest.Status.PENDING
    ):
        raise ValidationError(_("This roster request is no longer pending."))
    ids = [change.pk, pair.pk] if pair else [change.pk]
    ChangeRequest.objects.filter(pk__in=ids).update(
        status=status,
        decided_at=at,
        decided_by=None if automatic or status == ChangeRequest.Status.CANCELLED else actor,
    )
    after = {
        "status": status,
        "team_id": change.team_id,
        "race_id": change.race_id,
        "paired_request_id": change.paired_request_id,
        "kind": change.kind,
        "game_role": change.game_role,
        "user_id": change.target_user_id,
        "account_id": change.target_account_id,
    }
    if swap:
        after.update(
            other_user_id=pair.target_user_id,
            other_account_id=pair.target_account_id,
            automatic=automatic or status == ChangeRequest.Status.CANCELLED,
        )
        if status == ChangeRequest.Status.CANCELLED:
            after["reason"] = cancellation
    elif pair:
        after.update(leaving_user_id=pair.target_user_id, leaving_account_id=pair.target_account_id)
    if status == ChangeRequest.Status.APPROVED:
        after.update(_apply_request(change, at))
    action = f"request_{status}"
    record_audit(
        actor_user=actor if isinstance(actor, User) else None,
        actor_api_key=actor if isinstance(actor, ApiKey) else None,
        action=action,
        object_type="change_request",
        object_id=change.pk,
        before={"status": ChangeRequest.Status.PENDING},
        after=after,
    )
    if swap and status == ChangeRequest.Status.APPROVED:
        # При обмене капитан уже получил уведомление о новых ролях.
        return
    if status == ChangeRequest.Status.CANCELLED:
        action = cancellation
    if change.requested_by and not change.requested_by.is_anonymized:
        payload = {
            "team_name": change.team.name,
            "team_id": change.team_id,
            "season_id": change.team.season_id,
            "race_name": change.race.name,
            "race_id": change.race_id,
            "request_id": str(change.pk),
        }
        if "added_member_id" in after:
            notify_team_event(
                change.requested_by, f"add:{after['added_member_id']}", action, payload
            )
        else:
            create_notification(change.requested_by, action, payload)


@transaction.atomic
def decide_request(*, actor: User, request_id: int, decision: str) -> None:
    moderator = _moderator(actor)
    status = {
        "approve": ChangeRequest.Status.APPROVED,
        "reject": ChangeRequest.Status.REJECTED,
    }.get(decision)
    if status is None:
        raise ValidationError(_("Choose a roster decision."))
    change = pending_requests().filter(Q(pk=request_id) | Q(paired_request_id=request_id)).first()
    if not change:
        raise ValidationError(_("This roster request is no longer pending."))
    _resolve_request(change, status, moderator, now_ts())


@transaction.atomic
def cancel_swap_requests(
    *, actor: User | ApiKey | None, at: int, race: Race | None = None, season: Season | None = None
) -> None:
    pending = pending_requests().filter(kind=ChangeRequest.Kind.SWAP)
    if race is not None:
        pending = pending.filter(race=race)
        reason = "request_swap_locked"
    elif season is not None:
        pending = pending.filter(race__season=season)
        reason = "request_swap_mode_changed"
    else:
        raise ValueError("A race or season is required")
    for change in pending:
        _resolve_request(change, ChangeRequest.Status.CANCELLED, actor, at, cancellation=reason)


@transaction.atomic
def cancel_race_requests(race: Race, actor: User) -> None:
    if race.status != Race.Status.FINISHED:
        return
    for change in pending_requests().filter(race=race):
        _resolve_request(change, ChangeRequest.Status.CANCELLED, actor, race.finished_at)
