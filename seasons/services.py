"""Сезоны, гонки и доступность записи."""

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch, QuerySet
from django.utils.translation import gettext as _

from accounts.models import User
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Race, Season
from teams.models import TEAM_COLOR_HEX, Membership, Team


@transaction.atomic
def save_with_audit(obj: Season | Race, actor: User) -> None:
    model = type(obj)
    before = model.objects.values().get(pk=obj.pk) if obj.pk is not None else None
    if (
        isinstance(obj, Season)
        and before
        and before["require_verification"] != obj.require_verification
    ):
        raise ValidationError(
            _("Microsoft verification can only be configured when creating a season.")
        )
    status_changed = before is not None and before["status"] != obj.status
    if isinstance(obj, Race) and (before is None or status_changed):
        obj.finished_at = now_ts() if obj.status == Race.Status.FINISHED else None

    obj.save()
    if isinstance(obj, Race) and status_changed and obj.status == Race.Status.FINISHED:
        from teams.services import finish_rebind_waits

        finish_rebind_waits(obj)
    after = model.objects.values().get(pk=obj.pk)
    if before == after:
        return
    action = "create" if before is None else "settings_change"
    AuditLog.objects.create(
        actor_user=actor,
        action="status_change" if status_changed else action,
        object_type=obj._meta.model_name,
        object_id=obj.pk,
        before=before,
        after=after,
    )


def nearest_race(season: Season, *, at: int | None = None) -> Race | None:
    """Сначала последняя стартовавшая гонка, после её завершения — следующая."""
    if season.archived_at is not None:
        return None
    now = now_ts() if at is None else at
    races = sorted(
        (race for race in season.races.all() if race.archived_at is None),
        key=lambda race: (race.starts_at, race.pk),
    )
    current = None
    for race in races:
        if race.starts_at > now:
            return current or race
        # Завершение последней гонки не возвращает нас к более ранним стартам.
        current = None if race.status == Race.Status.FINISHED else race
    return current


def registration_closed_reason(
    season: Season, user: User | AnonymousUser, *, at: int | None = None
) -> str | None:
    """Пустой результат означает, что статусы не ограничивают действия игрока."""
    if user.is_authenticated and user.role in (
        User.Role.HELPER,
        User.Role.ORGANIZER,
        User.Role.ADMIN,
    ):
        return None
    if season.status != Season.Status.RUNNING or season.archived_at is not None:
        return _("Registration is closed. The season is not running.")
    race = nearest_race(season, at=at)
    if race is None:
        return _("Registration is closed. There are no current or upcoming races.")
    if race.status not in (Race.Status.BUILDING, Race.Status.REGISTRATION, Race.Status.FINISHED):
        return _("Registration is closed while the race is running.")
    return None


def require_registration_open(season_id: int, user: User) -> None:
    """Вызывать внутри транзакции изменения состава, чтобы прочитать свежие статусы."""
    season = Season.objects.get(pk=season_id)
    reason = registration_closed_reason(season, user)
    if reason:
        raise PermissionDenied(reason)


def registration_notices(user: User | AnonymousUser, *, at: int) -> list[tuple[str, str]]:
    seasons = Season.objects.filter(archived_at=None).order_by("pk").prefetch_related("races")
    return [
        (season.name, reason)
        for season in seasons
        if (reason := registration_closed_reason(season, user, at=at))
    ]


def visible_seasons() -> QuerySet[Season]:
    return Season.objects.filter(archived_at=None).order_by("pk")


def visible_races(season: Season) -> QuerySet[Race]:
    return season.races.filter(archived_at=None).order_by("starts_at", "pk")


def season_teams(season: Season) -> list[tuple[Team, str]]:
    members = (
        Membership.objects.filter(season=season)
        .select_related("account")
        .order_by("-is_captain", "joined_at", "pk")
    )
    teams = season.teams.order_by("pk").prefetch_related(Prefetch("memberships", queryset=members))
    return [(team, TEAM_COLOR_HEX[team.color]) for team in teams]
