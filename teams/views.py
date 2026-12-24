from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.services import SearchLimitExceeded
from seasons.services import visible_seasons
from teams.forms import InviteForm, ManualPlayerForm, RoleSwapForm, TeamCreationForm, TeamJoinForm
from teams.models import TEAM_COLOR_HEX, GameRole, TeamColor
from teams.services import (
    active_invites,
    add_player,
    change_team_access,
    create_invite,
    create_team,
    eligible_account,
    invite_captain,
    join_account,
    join_team,
    leave_team,
    manual_captain,
    preview_player,
    revoke_invite,
    swap_roles,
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
@never_cache
def team_add(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        captain = manual_captain(season_id=season_id, team_id=team_id, user=request.user)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("season_detail", season_id=season_id)
    context = {"season": season, "team": captain.team}
    if request.method == "POST" and "token" in request.POST:
        try:
            member = add_player(
                season_id=season_id, team_id=team_id, user=request.user, token=request.POST["token"]
            )
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(
                request,
                _("Player %(nickname)s added to the team.") % {"nickname": member.account.nickname},
            )
            return redirect("season_detail", season_id=season_id)
        form = ManualPlayerForm()
    else:
        form = ManualPlayerForm(request.POST if request.method == "POST" else None)
    status = 200
    if form.is_valid():
        try:
            found, token, preview = preview_player(
                season_id=season_id, team_id=team_id, user=request.user, **form.cleaned_data
            )
        except ValidationError as error:
            form.add_error(None, error)
            if isinstance(error, SearchLimitExceeded):
                status = 429
        else:
            context.update(
                found=found,
                token=token,
                preview=preview,
                role=GameRole(form.cleaned_data["game_role"]).label,
            )
    return render(request, "teams/add.html", {**context, "form": form}, status=status)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_invites(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    form = InviteForm(request.POST if request.method == "POST" else None)
    try:
        if form.is_valid():
            create_invite(
                season_id=season_id, team_id=team_id, user=request.user, **form.cleaned_data
            )
            return redirect("team_invites", season_id=season_id, team_id=team_id)
        captain = invite_captain(season_id=season_id, team_id=team_id, user=request.user)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("season_detail", season_id=season_id)
    links = [
        (
            invite,
            request.build_absolute_uri(
                reverse("team_join", args=[season_id, team_id], query={"code": invite.code})
            ),
        )
        for invite in active_invites(captain.team).order_by("-pk")
    ]
    return render(
        request,
        "teams/invites.html",
        {"season": season, "team": captain.team, "form": form, "links": links},
    )


@login_required
@require_POST
def team_revoke_invite(
    request: HttpRequest, season_id: int, team_id: int, invite_id: int
) -> HttpResponse:
    get_object_or_404(visible_seasons(), pk=season_id)
    try:
        revoke_invite(season_id=season_id, team_id=team_id, user=request.user, invite_id=invite_id)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("season_detail", season_id=season_id)
    messages.success(request, _("Invitation disabled."))
    return redirect("team_invites", season_id=season_id, team_id=team_id)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_join(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    team = get_object_or_404(season.teams, pk=team_id)
    form = TeamJoinForm(request.POST if request.method == "POST" else None)
    code = request.GET["code"].strip() if "code" in request.GET else None
    reason = None
    try:
        if form.is_valid():
            join_team(
                season_id=season_id,
                team_id=team_id,
                user=request.user,
                code=code,
                **form.cleaned_data,
            )
            return redirect("season_detail", season_id=season_id)
        join_account(team, request.user, code=code)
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


@login_required
@require_POST
def team_swap_roles(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    form = RoleSwapForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Choose a racer and a pit stopper."))
    else:
        try:
            swap_roles(season_id=season.pk, team_id=team_id, user=request.user, **form.cleaned_data)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _("The players have swapped roles."))
    return redirect("season_detail", season_id=season.pk)
