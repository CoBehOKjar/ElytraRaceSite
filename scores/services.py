import json
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Min, Q, QuerySet, Sum
from django.utils.translation import gettext as _

from accounts import mojang
from accounts.models import MinecraftAccount, User
from core.models import ApiKey, AuditLog
from core.services import has_role
from core.time import now_ts
from scores.models import RaceRoster, ScoreEntry, ScoreSource
from seasons.models import Race, Season
from seasons.services import nearest_race, visible_races
from teams.models import TEAM_COLOR_HEX, GameRole, Membership


def _active_members(race: Race, at: int) -> QuerySet[Membership]:
    return Membership.objects.filter(season_id=race.season_id).filter(
        Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=at)
    )


def roster_fixed(race: Race) -> bool:
    # Журнал сохраняет факт фиксации даже для пустого снимка после удаления всех строк.
    return (
        race.scores.exists()
        or AuditLog.objects.filter(
            object_type="score_entry",
            action="score_change",
            before__race_id=race.pk,
            after__isnull=True,
        ).exists()
    )


def result_accounts(race: Race) -> QuerySet[MinecraftAccount]:
    if roster_fixed(race):
        racers = race.roster.filter(game_role=GameRole.RACER)
        outsiders = race.scores.filter(roster__isnull=True)
        eligible = Q(pk__in=racers.values("account_id")) | Q(pk__in=outsiders.values("account_id"))
    else:
        racers = _active_members(race, now_ts()).filter(game_role=GameRole.RACER)
        eligible = Q(pk__in=racers.values("account_id"))
    return MinecraftAccount.objects.filter(eligible).order_by("nickname", "pk")


def _snapshot_roster(race: Race, at: int) -> None:
    members = _active_members(race, at).select_related("team")
    RaceRoster.objects.bulk_create(
        [
            RaceRoster(
                race=race,
                team_id=member.team_id,
                original_team_id=member.team_id,
                team_name=member.team.name,
                team_color=member.team.color,
                user_id=member.user_id,
                account_id=member.account_id,
                game_role=member.game_role,
                is_captain=member.is_captain,
                created_at=at,
            )
            for member in members
        ]
    )


def _score_state(entry: ScoreEntry) -> dict[str, object]:
    return {
        "race_id": entry.race_id,
        "account_id": entry.account_id,
        "roster_id": entry.roster_id,
        "time_ticks": entry.time_ticks,
        "penalty_ticks": entry.penalty_ticks,
        "place": entry.place,
        "points": entry.points,
        "source": entry.source,
    }


def store_result_by_uuid(*, race: Race, uuid: str, actor: ApiKey, time_ticks: int) -> ScoreEntry:
    """Найти ник до транзакции. При записи store_result повторно проверит ключ и гонку."""
    if (
        not isinstance(actor, ApiKey)
        or not ApiKey.objects.filter(pk=actor.pk, can_write_scores=True, revoked_at=None).exists()
    ):
        raise PermissionDenied
    race = Race.objects.select_related("season").get(pk=race.pk)
    if nearest_race(race.season) != race:
        raise PermissionDenied
    if time_ticks < 0:
        raise ValidationError(_("Race time cannot be negative."))

    uuid = normalize_result_uuid(uuid)
    profile = lookup_result_profile(uuid)
    return save_uuid_result(
        race=race, uuid=uuid, actor=actor, time_ticks=time_ticks, profile=profile
    )


def normalize_result_uuid(uuid: str) -> str:
    try:
        parsed = UUID(uuid)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationError(_("Minecraft account not found. Check the UUID.")) from exc
    if uuid.lower() not in (parsed.hex, str(parsed)):
        raise ValidationError(_("Minecraft account not found. Check the UUID."))
    return parsed.hex


def lookup_result_profile(uuid: str) -> mojang.Profile | None:
    if MinecraftAccount.objects.filter(uuid=uuid).values_list("nickname", flat=True).first():
        return None
    profile = mojang.by_uuid(uuid)
    return profile if isinstance(profile, mojang.Profile) else None


@transaction.atomic
def save_uuid_result(
    *, race: Race, uuid: str, actor: ApiKey, time_ticks: int, profile: mojang.Profile | None
) -> ScoreEntry:
    account, _created = MinecraftAccount.objects.get_or_create(uuid=uuid)
    if not account.nickname and profile is not None:
        account.nickname = profile.nickname
        account.nickname_synced_at = now_ts()
        account.save(update_fields=["nickname", "nickname_synced_at"])
    return store_result(race=race, account=account, actor=actor, time_ticks=time_ticks)


@transaction.atomic
def store_result(
    *,
    race: Race,
    account: MinecraftAccount,
    actor: User | ApiKey,
    time_ticks: int,
    penalty_ticks: int | None = None,
) -> ScoreEntry:
    """Записать время, сохранив ручной штраф, и пересчитать гонку."""
    at = now_ts()
    race = Race.objects.select_related("season").get(pk=race.pk)
    if isinstance(actor, ApiKey):
        if not ApiKey.objects.filter(pk=actor.pk, can_write_scores=True, revoked_at=None).exists():
            raise PermissionDenied
        if nearest_race(race.season, at=at) != race:
            raise PermissionDenied
        source = ScoreSource.API
    else:
        if not has_role(User.objects.get(pk=actor.pk), User.Role.ORGANIZER):
            raise PermissionDenied
        source = ScoreSource.MANUAL

    if penalty_ticks is not None:
        if source == ScoreSource.API:
            raise PermissionDenied
        _validate_penalty(race, penalty_ticks)

    if not roster_fixed(race):
        from teams.services import cancel_swap_requests

        _snapshot_roster(race, at)
        cancel_swap_requests(race=race, actor=actor, at=at)

    entry = race.scores.select_related("account", "roster").filter(account=account).first()
    before = _score_state(entry) if entry else None
    if entry is None:
        entry = ScoreEntry(
            race=race,
            account_id=account.pk,
            roster=race.roster.filter(account=account).first(),
            created_at=at,
        )
    if penalty_ticks is not None:
        entry.penalty_ticks = penalty_ticks
    entry.time_ticks = time_ticks
    entry.source = source
    entry.created_by_user = actor if isinstance(actor, User) else None
    entry.created_by_key = actor if isinstance(actor, ApiKey) else None
    _save_standings(entry.race, actor, at, entry, before)
    return entry


def _validate_penalty(race: Race, penalty_ticks: int) -> None:
    if race.status != Race.Status.FINISHED:
        raise ValidationError(_("Penalties can only be set after the race has finished."))
    if penalty_ticks < 0:
        raise ValidationError(_("Penalty time cannot be negative."))


@transaction.atomic
def save_manual_result(
    *,
    race: Race,
    actor: User,
    account: MinecraftAccount,
    time_ticks: int | None,
    penalty_ticks: int | None,
    entry_id: int | None = None,
) -> ScoreEntry:
    race = visible_races().get(pk=race.pk, season_id=race.season_id, season__archived_at=None)
    if entry_id is not None:
        race.scores.get(pk=entry_id, account=account)
    if not result_accounts(race).filter(pk=account.pk).exists():
        raise ValidationError(_("Choose a player from the current list."))
    if time_ticks is not None:
        return store_result(
            race=race,
            actor=actor,
            account=account,
            time_ticks=time_ticks,
            penalty_ticks=penalty_ticks,
        )
    entry = race.scores.filter(account=account).first()
    if entry is None or penalty_ticks is None:
        raise ValidationError(_("Enter a race time for the first result."))
    return set_penalty(entry=entry, actor=actor, penalty_ticks=penalty_ticks)


@transaction.atomic
def set_penalty(*, entry: ScoreEntry, actor: User, penalty_ticks: int) -> ScoreEntry:
    entry = ScoreEntry.objects.select_related("race__season", "account", "roster").get(pk=entry.pk)
    if not isinstance(actor, User) or not has_role(
        User.objects.get(pk=actor.pk), User.Role.ORGANIZER
    ):
        raise PermissionDenied
    _validate_penalty(entry.race, penalty_ticks)

    before = _score_state(entry)
    entry.penalty_ticks = penalty_ticks
    _save_standings(entry.race, actor, now_ts(), entry, before)
    return entry


@transaction.atomic
def delete_result(*, race_id: int, season_id: int, entry_id: int, actor: User) -> None:
    if not has_role(User.objects.get(pk=actor.pk), User.Role.ORGANIZER):
        raise PermissionDenied
    race = (
        visible_races()
        .select_related("season")
        .get(pk=race_id, season_id=season_id, season__archived_at=None)
    )
    entry = race.scores.get(pk=entry_id)
    at = now_ts()
    AuditLog.objects.create(
        actor_user=actor,
        action="score_change",
        object_type="score_entry",
        object_id=entry.pk,
        before=_score_state(entry),
        after=None,
        created_at=at,
    )
    entry.delete()
    _save_standings(race, actor, at)


def _finish_order(entry: ScoreEntry) -> tuple[bool, int, bool, str, int]:
    nickname = entry.account.nickname or ""
    return (
        entry.roster_id is None,
        entry.time_ticks + entry.penalty_ticks,
        not nickname,
        nickname.casefold(),
        entry.account_id,
    )


def _save_standings(
    race: Race,
    actor: User | ApiKey,
    at: int,
    changed: ScoreEntry | None = None,
    before: dict[str, object] | None = None,
) -> None:
    rules = dict(race.season.points_rules.values_list("place", "points"))
    scores = race.scores.select_related("account", "roster")
    if changed is not None:
        scores = scores.exclude(pk=changed.pk)
    entries = list(scores)
    if changed is not None:
        entries.append(changed)
    entries.sort(key=_finish_order)

    # Вне состава нумерация начинается с 1000, но места не должны пересекаться.
    outsider_place = max(1000, 1 + sum(e.roster_id is not None for e in entries))
    for position, entry in enumerate(entries, start=1):
        if entry.roster_id is None:
            place = outsider_place
            outsider_place += 1
        else:
            place = position
        points = _points_for(entry, place, rules)
        if entry is not changed and (entry.place, entry.points) == (place, points):
            continue

        previous = before if entry is changed else _score_state(entry)
        entry.place = place
        entry.points = points
        _save_score(entry, previous, actor, at)


def _points_for(entry: ScoreEntry, place: int, rules: dict[int, int]) -> int:
    if entry.roster_id is None or entry.roster.game_role != GameRole.RACER:
        return 0
    return rules.get(place, 0)


def _save_score(
    entry: ScoreEntry, before: dict[str, object] | None, actor: User | ApiKey, at: int
) -> None:
    entry.updated_at = at
    entry.save()
    AuditLog.objects.create(
        actor_user=actor if isinstance(actor, User) else None,
        actor_api_key=actor if isinstance(actor, ApiKey) else None,
        action="score_change",
        object_type="score_entry",
        object_id=entry.pk,
        before=before,
        after=_score_state(entry),
        created_at=at,
    )


@transaction.atomic
def recalculate_season_points(*, season: Season, actor: User) -> None:
    """Применить новую таблицу к сохранённым местам, не меняя порядок финиша."""
    if not has_role(actor, User.Role.ORGANIZER):
        raise PermissionDenied
    rules = dict(season.points_rules.values_list("place", "points"))
    at = now_ts()
    entries = ScoreEntry.objects.filter(race__season=season).select_related("roster")
    for entry in entries:
        points = _points_for(entry, entry.place, rules)
        if entry.points != points:
            before = _score_state(entry)
            entry.points = points
            _save_score(entry, before, actor, at)


@dataclass(frozen=True)
class RaceResult:
    entry_id: int
    head_id: int | None
    editable: bool
    place: int
    player: str
    team_name: str | None
    team_color: str | None
    points: int
    time_ticks: int
    penalty_ticks: int


def race_results(race: Race) -> list[RaceResult]:
    """Места уже рассчитаны при записи. Данные команды берём только из снимка."""
    entries = race.scores.select_related("account", "roster").order_by("place", "pk")
    results = []
    for entry in entries:
        roster = entry.roster
        account = entry.account
        player = (account.nickname or account.uuid) if account.uuid else _("Anonymous player")
        results.append(
            RaceResult(
                entry_id=entry.pk,
                head_id=entry.account_id if account.uuid else None,
                editable=roster is None or roster.game_role == GameRole.RACER,
                place=entry.place,
                player=player,
                team_name=roster.team_name if roster else None,
                team_color=TEAM_COLOR_HEX[roster.team_color] if roster else None,
                points=entry.points,
                time_ticks=entry.time_ticks,
                penalty_ticks=entry.penalty_ticks,
            )
        )
    return results


def results_version(
    results: list[RaceResult] | SeasonStandings, *, can_manage: bool = False
) -> str:
    """Учитываем видимые данные и доступность меню без зависимости от времени записи."""
    data = json.dumps([can_manage, results], default=vars, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class SeasonResult:
    place: int
    account_id: int
    head_id: int | None
    player: str
    best_time_ticks: int
    points: int


def season_results(season: Season) -> list[SeasonResult]:
    """Суммируем сохранённые очки всех гонок, включая архивные."""
    totals = (
        ScoreEntry.objects.filter(race__season=season)
        .exclude(roster__game_role=GameRole.PIT_STOPPER)
        .values("account_id", nickname=F("account__nickname"), uuid=F("account__uuid"))
        .annotate(total=Sum("points"), best_time=Min("time_ticks"))
    )
    ordered = sorted(
        totals,
        key=lambda row: (
            -row["total"],
            not row["nickname"],
            (row["nickname"] or "").casefold(),
            row["account_id"],
        ),
    )
    return [
        SeasonResult(
            place=place,
            account_id=row["account_id"],
            head_id=row["account_id"] if row["uuid"] else None,
            player=(row["nickname"] or row["uuid"]) if row["uuid"] else _("Anonymous player"),
            best_time_ticks=row["best_time"],
            points=row["total"],
        )
        for place, row in enumerate(ordered, start=1)
    ]


@dataclass(frozen=True)
class StandingTeam:
    name: str
    color: str


type SeasonStandings = list[tuple[SeasonResult, list[StandingTeam]]]


def season_standings(season: Season) -> SeasonStandings:
    """Для каждой команды берём последний финиш игрока за неё в роли гонщика."""
    results = season_results(season)
    if not results:
        return []
    finishes = (
        ScoreEntry.objects.filter(race__season=season, roster__game_role=GameRole.RACER)
        .order_by("race__starts_at", "race_id")
        .values_list(
            "account_id", "roster__original_team_id", "roster__team_name", "roster__team_color"
        )
    )
    teams: dict[int, dict[int | tuple[str, str], StandingTeam]] = {}
    for account_id, team_id, name, color in finishes:
        # У команд, расформированных до миграции, остались только название и цвет.
        key = team_id if team_id is not None else (name, color)
        teams.setdefault(account_id, {})[key] = StandingTeam(name, TEAM_COLOR_HEX[color])
    return [(result, list(teams.get(result.account_id, {}).values())) for result in results]
