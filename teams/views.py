from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from seasons.services import visible_seasons
from teams.forms import TeamCreationForm, TeamJoinForm
from teams.models import TEAM_COLOR_HEX, TeamColor
from teams.services import (
    change_team_access,
    create_team,
    eligible_account,
    join_account,
    join_team,
    leave_team,
)


@login_required
@require_http_methods(["GET", "POST"])
def team_create(request: HttpRequest, season_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    form = TeamCreationForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            create_team(season_id=season.pk, user=request.user, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            return redirect("season_detail", season_id=season.pk)
    try:
        eligible_account(season, request.user)
    except ValidationError as error:
        return render(request, "teams/create.html", {"season": season, "reason": error.messages[0]})
    taken = set(season.teams.values_list("color", flat=True))
    colors = [(color, TEAM_COLOR_HEX[color], color in taken) for color in TeamColor]
    return render(request, "teams/create.html", {"season": season, "form": form, "colors": colors})


@login_required
@require_http_methods(["GET", "POST"])
def team_join(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    team = get_object_or_404(season.teams, pk=team_id)
    form = TeamJoinForm(request.POST if request.method == "POST" else None)
    reason = None
    try:
        if form.is_valid():
            join_team(season_id=season_id, team_id=team_id, user=request.user, **form.cleaned_data)
            return redirect("season_detail", season_id=season_id)
        join_account(team, request.user)
    except ValidationError as error:
        reason = error.messages[0]
    return render(
        request, "teams/join.html", {"season": season, "team": team, "form": form, "reason": reason}
    )


@login_required
@require_POST
def team_access(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        change_team_access(
            season_id=season.pk,
            team_id=team_id,
            user=request.user,
            access_mode=request.POST.get("access_mode", ""),
        )
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _("Team access saved."))
    return redirect("season_detail", season_id=season.pk)


@login_required
@require_POST
def team_leave(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        leave_team(season_id=season.pk, team_id=team_id, user=request.user)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _("You have left the team."))
    return redirect("season_detail", season_id=season.pk)
