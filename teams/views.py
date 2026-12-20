from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from seasons.services import visible_seasons
from teams.forms import TeamCreationForm
from teams.models import TEAM_COLOR_HEX, TeamColor
from teams.services import create_team, eligible_account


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
