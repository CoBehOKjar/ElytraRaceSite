from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe

from seasons.services import (
    registration_closed_reason,
    season_teams,
    visible_races,
    visible_seasons,
)


@require_safe
def season_list(request: HttpRequest) -> HttpResponse:
    return render(request, "seasons/list.html", {"seasons": visible_seasons()})


@require_safe
def season_detail(request: HttpRequest, season_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    return render(
        request,
        "seasons/detail.html",
        {
            "season": season,
            "races": visible_races(season),
            "teams": season_teams(season),
            "my_team_id": request.user.is_authenticated
            and season.memberships.filter(user=request.user)
            .values_list("team_id", flat=True)
            .first(),
            "closed_reason": registration_closed_reason(season, request.user),
        },
    )


@require_safe
def race_detail(request: HttpRequest, season_id: int, race_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    races = visible_races(season)
    race = get_object_or_404(races, pk=race_id)
    return render(request, "seasons/race.html", {"season": season, "races": races, "race": race})
