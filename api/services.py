import json
from hashlib import sha256

from django.db import transaction
from django.db.models import Case, Prefetch, Q, QuerySet, When
from django.utils.translation import gettext as _
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from api.access import may_change_status
from core.models import ApiKey, IdempotencyKey
from core.time import now_ts
from scores.models import ScoreEntry
from scores.services import lookup_result_profile, save_uuid_result
from seasons.models import Race, Season
from seasons.services import nearest_race, save_with_audit, visible_races, visible_seasons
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


@transaction.atomic
def set_status(
    *, actor: ApiKey, data: object, model: type[Race] | type[Season], event_id: int
) -> dict[str, int | str]:
    key = ApiKey.objects.select_related("created_by").filter(pk=actor.pk).first()
    if key is None or not may_change_status(key):
        raise PermissionDenied
    if model is Race:
        event = get_object_or_404(visible_races(), pk=event_id, season__archived_at=None)
    else:
        event = _season(event_id)
    if (
        not isinstance(data, dict)
        or data.keys() != {"status"}
        or data["status"] not in event.Status.values
    ):
        raise ValidationError({"detail": _("Invalid event status.")})
    if event.status != data["status"]:
        event.status = data["status"]
        save_with_audit(event, key.created_by, actor_api_key=key)
    return {"id": event.pk, "status": event.status}


class ResultConflict(APIException):
    status_code = 409


type ResultResponse = tuple[int, dict[str, str | int]]


def _replay(actor: ApiKey, key: str, digest: str, uuid: str) -> ResultResponse | None:
    previous = IdempotencyKey.objects.filter(api_key=actor, key=key).first()
    if previous is None:
        return None
    if previous.request_hash != digest:
        raise ResultConflict(_("This Idempotency-Key was used for another request."))
    return previous.response_status, {"uuid": uuid, **json.loads(previous.response_body)}


def _writable_race(race_id: int) -> Race:
    race = get_object_or_404(
        visible_races().select_related("season"), pk=race_id, season__archived_at=None
    )
    if nearest_race(race.season) != race:
        raise ResultConflict(_("Only the current or next race accepts results."))
    return race


def submit_result(
    *, actor: ApiKey, race_id: int, key: str, uuid: str, time_ticks: int
) -> ResultResponse:
    if not key:
        raise ValidationError({"Idempotency-Key": _("The Idempotency-Key header is required.")})
    digest = sha256(f"{race_id}:{uuid}:{time_ticks}".encode()).hexdigest()
    if previous := _replay(actor, key, digest, uuid):
        return previous

    _writable_race(race_id)
    profile = lookup_result_profile(uuid)
    with transaction.atomic():
        # За время поиска ника другой воркер мог принять запрос или изменились права.
        if not ApiKey.objects.filter(pk=actor.pk, revoked_at=None, can_write_scores=True).exists():
            raise PermissionDenied
        if previous := _replay(actor, key, digest, uuid):
            return previous
        race = _writable_race(race_id)
        entry = save_uuid_result(
            actor=actor, race=race, uuid=uuid, time_ticks=time_ticks, profile=profile
        )
        body = {
            "time_ticks": entry.time_ticks,
            "penalty_ticks": entry.penalty_ticks,
            "place": entry.place,
            "points": entry.points,
        }
        IdempotencyKey.objects.create(
            api_key=actor,
            key=key,
            request_hash=digest,
            response_status=200,
            response_body=json.dumps(body),
        )
        return 200, {"uuid": uuid, **body}
