from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q

from accounts.models import MinecraftAccount, User
from core.models import ApiKey, AuditLog
from core.services import has_role
from core.time import now_ts
from scores.models import RaceRoster, ScoreEntry, ScoreSource
from seasons.models import Race
from seasons.services import nearest_race
from teams.models import Membership


def _snapshot_roster(race: Race, at: int) -> None:
    members = (
        Membership.objects.filter(season_id=race.season_id)
        .filter(Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=at))
        .select_related("team")
    )
    RaceRoster.objects.bulk_create(
        [
            RaceRoster(
                race=race,
                team_id=member.team_id,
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


@transaction.atomic
def store_result(
    *,
    race: Race,
    account: MinecraftAccount,
    actor: User | ApiKey,
    time_ticks: int,
    place: int,
    points: int,
) -> ScoreEntry:
    """Сохранить результат с местом и очками, рассчитанными на сервере."""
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

    # Даже пустой состав зафиксирован, если уже есть результат.
    if not race.scores.exists():
        _snapshot_roster(race, at)

    entry = race.scores.filter(account=account).first()
    before = _score_state(entry) if entry else None
    if entry is None:
        entry = ScoreEntry(
            race=race,
            account=account,
            roster=race.roster.filter(account=account).first(),
            created_at=at,
        )
    entry.time_ticks = time_ticks
    entry.place = place
    entry.points = points
    entry.source = source
    entry.created_by_user = actor if isinstance(actor, User) else None
    entry.created_by_key = actor if isinstance(actor, ApiKey) else None
    entry.updated_at = at
    entry.save()
    AuditLog.objects.create(
        actor_user=entry.created_by_user,
        actor_api_key=entry.created_by_key,
        action="score_change",
        object_type="score_entry",
        object_id=entry.pk,
        before=before,
        after=_score_state(entry),
    )
    return entry
