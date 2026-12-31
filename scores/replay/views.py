import json
from collections.abc import Iterator
from itertools import batched

from django.contrib import messages
from django.db.models.fields.files import FieldFile
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts.models import UserRole
from core.decorators import role_required
from scores.models import RaceReplay
from scores.replay.services import mapping_csv, public_players, publish_replay
from seasons.models import Race
from seasons.services import visible_races


def _numbers(field: FieldFile) -> Iterator[bytes]:
    # Оба файла состоят исключительно из числовых полей, сформированных импортом.
    with field.open("rb") as stream:
        first = True
        for rows in batched(stream, 2048, strict=False):
            if not first:
                yield b","
            first = False
            yield (
                b"["
                + b"".join(rows).rstrip(b"\n").replace(b"|", b",").replace(b"\n", b"],[")
                + b"]"
            )


def _payload(replay: RaceReplay) -> Iterator[bytes]:
    archived = replay.race.archived_at is not None or replay.race.season.archived_at is not None
    yield b'{"players":' + json.dumps(public_players(replay, archived=archived)).encode()
    if replay.race.replay_track:
        yield b',"track":'
        with replay.race.replay_track.open("rb") as track:
            yield from track.chunks()
    yield b',"positions":['
    yield from _numbers(replay.positions)
    yield b'],"events":['
    yield from _numbers(replay.events)
    yield b"]}"


@require_safe
@never_cache
def replay_data(request: HttpRequest, race_id: int, replay_id: int) -> HttpResponse:
    replay = get_object_or_404(
        RaceReplay.objects.select_related("race__season"),
        race_id=race_id,
        pk=replay_id,
        published=True,
    )
    return StreamingHttpResponse(_payload(replay), content_type="application/json")


@role_required(UserRole.ORGANIZER)
@require_safe
@never_cache
def replay_csv(
    request: HttpRequest, season_id: int, race_id: int, replay_id: int, part: str
) -> HttpResponse:
    replay = get_object_or_404(RaceReplay, pk=replay_id, race_id=race_id, race__season_id=season_id)
    if part == "mapping":
        return HttpResponse(
            mapping_csv(replay),
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="mapping.csv"'},
        )
    if part not in ("positions", "events"):
        raise Http404
    field = replay.positions if part == "positions" else replay.events
    return FileResponse(
        field.open("rb"),
        content_type="text/csv; charset=utf-8",
        as_attachment=True,
        filename=f"{part}.csv",
    )


@role_required(UserRole.ORGANIZER)
@require_POST
@never_cache
def select_replay(
    request: HttpRequest, season_id: int, race_id: int, replay_id: int
) -> HttpResponse:
    race = get_object_or_404(
        visible_races(), pk=race_id, season_id=season_id, season__archived_at=None
    )
    try:
        publish_replay(actor=request.user, race=race, replay_id=replay_id)
    except (Race.DoesNotExist, RaceReplay.DoesNotExist) as exc:
        raise Http404 from exc
    messages.success(request, _("Replay published."))
    return redirect("staff:race_result", season_id, race_id)
