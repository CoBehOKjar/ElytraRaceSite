from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe

from seasons.models import Season
from seasons.services import (
    registration_closed_reason,
    season_teams,
    visible_races,
    visible_seasons,
)
from teams.forms import TeamAccessForm


@require_safe
def season_list(request: HttpRequest) -> HttpResponse:
    return render(request, "seasons/list.html", {"seasons": visible_seasons()})


@require_safe
def season_detail(request: HttpRequest, season_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    member = None
    access_form = None
    if request.user.is_authenticated:
        member = season.memberships.select_related("team").filter(user=request.user).first()
        if member and member.is_captain and season.status == Season.Status.RUNNING:
            access_form = TeamAccessForm(initial={"access_mode": member.team.access_mode})
    return render(
        request,
        "seasons/detail.html",
        {
            "season": season,
            "races": visible_races(season),
            "teams": season_teams(season),
            "my_team_id": member.team_id if member else None,
            "access_form": access_form,
            "is_captain": member and member.is_captain,
            "closed_reason": registration_closed_reason(season, request.user),
        },
    )


@require_safe
def race_detail(request: HttpRequest, season_id: int, race_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    races = visible_races(season)
    race = get_object_or_404(races, pk=race_id)
    return render(request, "seasons/race.html", {"season": season, "races": races, "race": race})
