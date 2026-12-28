from django.db.models import Case, Prefetch, Q, QuerySet, When
from rest_framework.generics import get_object_or_404

from core.time import now_ts
from scores.models import ScoreEntry
from seasons.models import Race, Season
from seasons.services import visible_races, visible_seasons
from teams.models import GameRole, Membership, Team


def _season(season_id: int) -> Season:
    return get_object_or_404(visible_seasons(), pk=season_id)


def season_races(season_id: int) -> QuerySet[Race]:
    return visible_races(_season(season_id))


def _members(season: Season) -> QuerySet[Membership]:
    return (
        season.memberships.filter(Q(rebind_deadline_at=None) | Q(rebind_deadline_at__gt=now_ts()))
        .select_related("account")
        .order_by(
            "team_id",
            Case(When(game_role=GameRole.RACER, then=0), default=1),
            "-is_captain",
            "joined_at",
            "pk",
        )
    )


def season_teams(season_id: int) -> QuerySet[Team]:
    season = _season(season_id)
    return season.teams.order_by("pk").prefetch_related(
        Prefetch("memberships", queryset=_members(season), to_attr="members")
    )


def season_participants(season_id: int) -> QuerySet[Membership]:
    return _members(_season(season_id)).select_related("team")


def race_results(race_id: int) -> QuerySet[ScoreEntry]:
    race = get_object_or_404(visible_races(), pk=race_id, season__archived_at=None)
    return race.scores.select_related("account", "roster").order_by("place", "pk")
