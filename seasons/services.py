"""Сезоны, гонки и доступность записи."""

from collections import Counter
from functools import partial
from io import BytesIO
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Case, Prefetch, Q, QuerySet, When
from django.utils.translation import gettext as _
from PIL import Image, ImageOps

from accounts.models import User
from core.models import ApiKey
from core.services import has_role, record_audit
from core.time import now_ts
from seasons.models import PointsRule, Race, Season
from seasons.tasks import queue_auto_start
from seasons.track_download import MAX_IMAGE_BYTES, download_track_image
from teams.models import TEAM_COLOR_HEX, GameRole, Membership, RoleLimit, Team


@transaction.atomic
def save_with_audit(
    obj: Season | Race, actor: User | None, *, actor_api_key: ApiKey | None = None
) -> None:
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
    if isinstance(obj, Season):
        _cancel_changed_swaps(obj, before, actor)
    if isinstance(obj, Race) and status_changed and obj.status == Race.Status.FINISHED:
        from teams.services import cancel_race_requests, finish_rebind_waits

        cancel_race_requests(obj, actor)
        finish_rebind_waits(obj)
    after = model.objects.values().get(pk=obj.pk)
    if before == after:
        return
    action = "create" if before is None else "settings_change"
    entry = record_audit(
        actor_user=actor,
        actor_api_key=actor_api_key,
        action="status_change" if status_changed else action,
        object_type=obj._meta.model_name,
        object_id=obj.pk,
        before=before,
        after=after,
    )
    if (
        isinstance(obj, Race)
        and obj.auto_start
        and (not before or not before["auto_start"] or before["starts_at"] != obj.starts_at)
    ):
        queue_auto_start(obj.pk, obj.starts_at)
    if isinstance(obj, Season) and status_changed and obj.status == Season.Status.RUNNING:
        # Время старта могло пройти до открытия сезона.
        now = now_ts()
        current = nearest_race(obj, at=now)
        if current and current.auto_start and current.starts_at <= now:
            queue_auto_start(current.pk, current.starts_at)
    if isinstance(obj, Season) and status_changed and obj.status == Season.Status.FINISHED:
        from accounts.services import queue_channel_cleanup

        queue_channel_cleanup(obj.pk, entry.pk)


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


@transaction.atomic
def auto_start_race(race_id: int, expected_start: int) -> bool:
    # SQLite IMMEDIATE исключает параллельную запись между проверками и аудитом.
    now = now_ts()
    if expected_start > now:
        return False
    race = (
        Race.objects.select_related("season")
        .filter(
            pk=race_id,
            auto_start=True,
            starts_at=expected_start,
            status__in=(Race.Status.BUILDING, Race.Status.REGISTRATION),
            archived_at=None,
            season__archived_at=None,
            season__status=Season.Status.RUNNING,
        )
        .first()
    )
    if race is None or nearest_race(race.season, at=now) != race:
        return False
    race.status = Race.Status.RUNNING
    race.auto_start = False
    save_with_audit(race, None)
    return True


def registration_closed_reason(
    season: Season, user: User | AnonymousUser, *, at: int | None = None
) -> str | None:
    """Пустой результат означает, что статусы не ограничивают действия игрока."""
    if has_role(user, User.Role.HELPER):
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


def archived_seasons() -> QuerySet[Season]:
    return Season.objects.filter(archived_at__isnull=False).order_by("-archived_at", "-pk")


def archived_races() -> QuerySet[Race]:
    """При архивации сезона у его гонок сохраняется прежнее archived_at."""
    return Race.objects.filter(
        Q(archived_at__isnull=False) | Q(season__archived_at__isnull=False)
    ).order_by("starts_at", "pk")


def visible_seasons() -> QuerySet[Season]:
    return Season.objects.filter(archived_at=None).order_by("pk")


def visible_races(season: Season | None = None) -> QuerySet[Race]:
    races = season.races.all() if season is not None else Race.objects.all()
    return races.filter(archived_at=None).order_by("starts_at", "pk")


def initial_race_preview(season: Season, *, at: int) -> Race | None:
    race = nearest_race(season, at=at)
    if race is None or race.status != Race.Status.FINISHED:
        return race
    # Для записи будущий старт учитывается даже при досрочном завершении.
    return min(
        (
            item
            for item in season.races.all()
            if item.starts_at > at
            and item.archived_at is None
            and item.status != Race.Status.FINISHED
        ),
        key=lambda item: (item.starts_at, item.pk),
        default=None,
    )


def managed_seasons() -> QuerySet[Season]:
    return visible_seasons().prefetch_related(
        Prefetch("races", queryset=visible_races(), to_attr="managed_races")
    )


def season_teams(season: Season) -> list[tuple[Team, str]]:
    members = (
        Membership.objects.filter(season=season)
        .select_related("account", "user")
        .order_by(
            Case(When(game_role=GameRole.RACER, then=0), default=1),
            "-is_captain",
            "joined_at",
            "pk",
        )
    )
    teams = season.teams.order_by("pk").prefetch_related(Prefetch("memberships", queryset=members))
    return [(team, TEAM_COLOR_HEX[team.color]) for team in teams]


def season_capacity(season: Season, teams: list[tuple[Team, str]]) -> tuple[int, int, int]:
    """Свободные команды, свободные места и полная вместимость с учётом лимитов ролей."""
    limits = dict(season.role_limits.values_list("game_role", "max_per_team"))

    def available(occupied: Counter[str]) -> int:
        by_role = sum(
            max(0, limits.get(role, season.max_team_size) - occupied[role]) for role in GameRole
        )
        return max(0, min(season.max_team_size - occupied.total(), by_role))

    empty_size = available(Counter())
    new_teams = max(0, season.max_teams - len(teams)) if empty_size else 0
    places = new_teams * empty_size
    for team, _color in teams:
        places += available(Counter(member.game_role for member in team.memberships.all()))
    return new_teams, places, season.max_teams * empty_size


def points_for_place(season: Season, place: int) -> int:
    return season.points_rules.filter(place=place).values_list("points", flat=True).first() or 0


def _season_snapshot(season: Season) -> dict[str, object]:
    data = Season.objects.values().get(pk=season.pk)
    data["role_limits"] = dict(
        season.role_limits.order_by("game_role").values_list("game_role", "max_per_team")
    )
    data["points_rules"] = list(season.points_rules.order_by("place").values("place", "points"))
    return data


def _organizer(actor: User) -> User:
    operator = User.objects.filter(pk=actor.pk, is_anonymized=False).first()
    if not operator or not has_role(operator, User.Role.ORGANIZER):
        raise PermissionDenied
    return operator


@transaction.atomic
def change_event_status(
    *, actor: User, season_id: int, status: str, race_id: int | None = None
) -> Season | Race:
    operator = _organizer(actor)
    season = visible_seasons().get(pk=season_id)
    event = season if race_id is None else visible_races(season).get(pk=race_id)
    if status not in event.Status.values:
        raise ValidationError(_("Invalid event status."))
    if status != event.status:
        event.status = status
        save_with_audit(event, operator)
    return event


@transaction.atomic
def archive_event(*, actor: User, season_id: int, race_id: int | None = None) -> None:
    operator = User.objects.filter(pk=actor.pk, is_anonymized=False).first()
    if not operator or not has_role(operator, User.Role.ADMIN):
        raise PermissionDenied
    season = visible_seasons().get(pk=season_id)
    event = season if race_id is None else visible_races(season).get(pk=race_id)
    if archive_blocked(event):
        raise ValidationError(_("Finish the running race before archiving."))
    before = type(event).objects.values().get(pk=event.pk)
    event.archived_at = now_ts()
    event.save(update_fields=["archived_at"])
    record_audit(
        actor_user=operator,
        action="archive",
        object_type=event._meta.model_name,
        object_id=event.pk,
        before=before,
        after={**before, "archived_at": event.archived_at},
    )


def archive_blocked(event: Season | Race) -> bool:
    if isinstance(event, Race):
        return event.status == Race.Status.RUNNING
    return visible_races(event).filter(status=Race.Status.RUNNING).exists()


def _prepare_track_image(upload: UploadedFile) -> ContentFile:
    if upload.size > MAX_IMAGE_BYTES:
        raise ValidationError({"track_image": _("The image must be at most 10 MB.")})
    output = BytesIO()
    try:
        with Image.open(upload, formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 24_000_000:
                raise ValidationError({"track_image": _("The image must be at most 24 MP.")})
            image.thumbnail((1920, 1920))
            ImageOps.exif_transpose(image, in_place=True)
            image.save(output, "WEBP", quality=88)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValidationError(
            {"track_image": _("Upload a valid JPEG, PNG or WebP image.")}
        ) from exc
    return ContentFile(output.getvalue(), name=f"{uuid4().hex}.webp")


def save_race(
    *,
    actor: User,
    season_id: int,
    race_id: int | None,
    name: str,
    difficulty: str,
    starts_at: int,
    laps: int,
    auto_start: bool,
    track_image: UploadedFile | None = None,
    track_url: str = "",
    remove_image: bool = False,
) -> Race:
    # Декодируем изображение до захвата блокировки записи SQLite.
    if track_url:
        _organizer(actor)
        track_image = download_track_image(track_url)
    prepared = _prepare_track_image(track_image) if track_image is not None else None
    saved_name = None
    try:
        with transaction.atomic():
            operator = _organizer(actor)
            season = visible_seasons().get(pk=season_id)
            race = Race(season=season) if race_id is None else visible_races(season).get(pk=race_id)
            race.name = name.strip()
            if difficulty:
                race.difficulty = difficulty
            race.auto_start = auto_start
            race.starts_at = starts_at
            race.laps = laps
            race.full_clean()
            old_name = race.track_image.name
            storage = race.track_image.storage
            if prepared:
                race.track_image.save(prepared.name, prepared, save=False)
                saved_name = race.track_image.name
            elif remove_image:
                race.track_image = ""
            save_with_audit(race, operator)
            if old_name and old_name != race.track_image.name:
                transaction.on_commit(partial(storage.delete, old_name), robust=True)
    except Exception:
        if saved_name:
            storage.delete(saved_name)
        raise
    return race


def _cancel_changed_swaps(season: Season, before: dict | None, actor: User | None) -> None:
    if before and before["swap_mode"] != season.swap_mode:
        from teams.services import cancel_swap_requests

        cancel_swap_requests(season=season, actor=actor, at=now_ts())


@transaction.atomic
def save_season(
    *,
    actor: User,
    season_id: int | None,
    name: str,
    max_teams: int,
    max_team_size: int,
    require_verification: bool,
    racer: int | None,
    pit_stopper: int | None,
    points: dict[int, int],
    swap_mode: str | None = None,
) -> Season:
    """Настройки и обе таблицы сезона образуют одно действие в журнале."""
    operator = _organizer(actor)
    if season_id is None:
        season = Season(require_verification=require_verification)
        before = None
    else:
        season = visible_seasons().get(pk=season_id)
        before = _season_snapshot(season)
        if season.require_verification != require_verification:
            raise ValidationError(
                _("Microsoft verification can only be configured when creating a season.")
            )

    season.name = name.strip()
    season.max_teams = max_teams
    season.max_team_size = max_team_size
    if swap_mode is not None:
        season.swap_mode = swap_mode
    season.full_clean()
    season.save()
    _cancel_changed_swaps(season, before, operator)

    for role, limit in ((GameRole.RACER, racer), (GameRole.PIT_STOPPER, pit_stopper)):
        if limit is None:
            season.role_limits.filter(game_role=role).delete()
        elif limit < 0:
            raise ValidationError(_("Role limits cannot be negative."))
        else:
            RoleLimit.objects.update_or_create(
                season=season, game_role=role, defaults={"max_per_team": limit}
            )

    if any(place < 1 or value < 0 for place, value in points.items()):
        raise ValidationError(_("Places start at 1 and points cannot be negative."))
    season.points_rules.exclude(place__in=points.keys()).delete()
    PointsRule.objects.bulk_create(
        [PointsRule(season=season, place=place, points=value) for place, value in points.items()],
        update_conflicts=True,
        unique_fields=["season", "place"],
        update_fields=["points"],
    )
    after = _season_snapshot(season)
    if before is not None and before["points_rules"] != after["points_rules"]:
        from scores.services import recalculate_season_points

        recalculate_season_points(season=season, actor=operator)
    if before != after:
        record_audit(
            actor_user=operator,
            action="create" if before is None else "settings_change",
            object_type="season",
            object_id=season.pk,
            before=before,
            after=after,
        )
    return season
