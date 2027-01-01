from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserRole
from accounts.services import SearchLimitExceeded, preview_id
from core import previews
from core.decorators import role_required
from core.htmx import is_htmx
from seasons.models import Season
from seasons.services import visible_seasons
from teams.forms import (
    ConfirmPlayerForm,
    GameRoleForm,
    InviteForm,
    ManualPlayerForm,
    MoveMemberForm,
    RequestMemberForm,
    RequestPlayerForm,
    RoleSwapForm,
    TeamCreationForm,
    TeamDetailsForm,
    TeamJoinForm,
)
from teams.models import TEAM_COLOR_HEX, GameRole, Team, TeamColor
from teams.services import (
    RoleLimitExceeded,
    RosterConfirmationRequired,
    active_invites,
    add_player,
    addition_target,
    change_game_role,
    change_team_access,
    create_invite,
    create_team,
    delete_team,
    edit_team,
    eligible_account,
    invite_captain,
    join_account,
    join_team,
    kick_member,
    leave_team,
    move_member,
    pending_player,
    preview_player,
    preview_request_join,
    replacement_options,
    request_captain,
    request_roster,
    revoke_invite,
    submit_change_request,
    swap_roles,
    team_editor,
)


def _team_colors(
    season: Season, *, exclude_id: int | None = None
) -> list[tuple[TeamColor, str, bool]]:
    taken = set(season.teams.exclude(pk=exclude_id).values_list("color", flat=True))
    return [(color, TEAM_COLOR_HEX[color], color in taken) for color in TeamColor]


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_edit(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        editor = team_editor(season_id=season_id, team_id=team_id, user=request.user)
    except Team.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("season_detail", season_id=season_id)
    team = editor.team
    initial = {"name": team.name, "color": team.color}
    data = initial | request.POST.dict() if request.method == "POST" else None
    form = TeamDetailsForm(data, initial=initial)
    if form.is_valid():
        changes = {key: value for key, value in form.cleaned_data.items() if key in request.POST}
        try:
            edit_team(season_id=season_id, team_id=team_id, user=request.user, **changes)
        except Team.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Team details saved."))
            return redirect("season_detail", season_id=season_id)
    return render(
        request,
        "teams/edit.html",
        {
            "season": season,
            "team": team,
            "form": form,
            "can_delete": editor.can_delete,
            "colors": _team_colors(season, exclude_id=team.pk),
        },
    )


@login_required
@require_POST
def team_delete(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        deleted = delete_team(
            season_id=season.pk,
            team_id=team_id,
            user=request.user,
            confirmed=request.POST.get("confirm") == "yes",
        )
    except Team.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        if not deleted:
            messages.error(request, _("Confirm team deletion."))
            return redirect("team_edit", season_id=season.pk, team_id=team_id)
        messages.success(request, _("Team deleted."))
    return redirect("season_detail", season_id=season.pk)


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
    colors = _team_colors(season)
    return render(request, "teams/create.html", {"season": season, "form": form, "colors": colors})


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_add(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    target = {"season_id": season_id, "team_id": team_id, "user": request.user}
    try:
        team, _actor = addition_target(**target)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        if is_htmx(request):
            return HttpResponse(headers={"HX-Redirect": reverse("season_detail", args=[season_id])})
        return redirect("season_detail", season_id=season_id)
    context = {"season": season, "team": team}
    status = 200
    if "retry" in request.POST:
        form = ManualPlayerForm(initial={"game_role": request.POST.get("game_role")})
    elif "token" in request.POST:
        token = request.POST["token"]
        form = ConfirmPlayerForm(request.POST)
        try:
            if form.is_valid():
                try:
                    member = add_player(
                        **target,
                        token=token,
                        confirmation=request.POST.get("confirmation", ""),
                        **form.cleaned_data,
                    )
                except RosterConfirmationRequired as warning:
                    context.update(warning=warning, role=GameRole(form.cleaned_data["game_role"]))
                except RoleLimitExceeded as error:
                    form.add_error("game_role", error)
                else:
                    messages.success(
                        request,
                        _("Player %(nickname)s added to the team.")
                        % {"nickname": member.account.nickname},
                    )
                    return redirect("season_detail", season_id=season_id)
            profile, _synced_at, _key = pending_player(**target, token=token)
            context.update(found=profile.nickname, token=token, preview=preview_id(token))
        except ValidationError as error:
            messages.error(request, error.messages[0])
            form = ManualPlayerForm(initial={"game_role": request.POST.get("game_role")})
    else:
        form = ManualPlayerForm(request.POST if request.method == "POST" else None)
        if form.is_valid():
            try:
                found, token, preview = preview_player(
                    **target, nickname=form.cleaned_data["nickname"]
                )
            except ValidationError as error:
                form.add_error(None, error)
                if isinstance(error, SearchLimitExceeded):
                    status = 429
            else:
                context.update(found=found, token=token, preview=preview)
                form = ConfirmPlayerForm(initial={"game_role": form.cleaned_data["game_role"]})
    template = "teams/add_form.html" if is_htmx(request) else "teams/add.html"
    return render(request, template, {**context, "form": form}, status=status)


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


@never_cache
def team_join(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
    if request.method in ("GET", "HEAD") and "Discordbot" in request.headers.get("User-Agent", ""):
        preview = previews.invitation(season_id, team_id, request.GET.get("code", "").strip())
        if not preview:
            return HttpResponse(status=404)
        return render(request, "teams/invite_preview.html", {"link_preview": preview})
    return _join(request, season_id, team_id)


@login_required
@require_http_methods(["GET", "POST"])
def _join(request: HttpRequest, season_id: int, team_id: int) -> HttpResponse:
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
    except RoleLimitExceeded as error:
        form.add_error("game_role", error)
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


@role_required(UserRole.HELPER)
@require_POST
def team_kick(request: HttpRequest, season_id: int, team_id: int, member_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    try:
        kick_member(actor=request.user, season_id=season.pk, team_id=team_id, member_id=member_id)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _("Player removed from the team."))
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
            pending = swap_roles(
                season_id=season.pk, team_id=team_id, user=request.user, **form.cleaned_data
            )
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(
                request,
                _("Roster request submitted.") if pending else _("The players have swapped roles."),
            )
    return redirect("season_detail", season_id=season.pk)


@role_required(UserRole.HELPER)
@require_POST
def team_move(request: HttpRequest, season_id: int, team_id: int, member_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    form = MoveMemberForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Choose another team in this season."))
    else:
        try:
            move_member(
                actor=request.user,
                season_id=season.pk,
                team_id=team_id,
                member_id=member_id,
                **form.cleaned_data,
            )
        except RosterConfirmationRequired as warning:
            return render(request, "teams/move_limit.html", {"season": season, "warning": warning})
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _("Player moved to the new team."))
    return redirect("season_detail", season_id=season.pk)


@role_required(UserRole.HELPER)
@require_POST
def team_game_role(
    request: HttpRequest, season_id: int, team_id: int, member_id: int
) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    form = GameRoleForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Choose a valid game role."))
    else:
        try:
            change_game_role(
                actor=request.user,
                season_id=season.pk,
                team_id=team_id,
                member_id=member_id,
                **form.cleaned_data,
            )
        except RosterConfirmationRequired as warning:
            return render(
                request,
                "teams/move_limit.html",
                {
                    "season": season,
                    "warning": warning,
                    "game_role": GameRole(form.cleaned_data["game_role"]),
                },
            )
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, _("Game role changed."))
    return redirect("season_detail", season_id=season.pk)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_requests(request: HttpRequest, season_id: int, team_id: int, race_id: int) -> HttpResponse:
    target = {"season_id": season_id, "team_id": team_id, "race_id": race_id, "user": request.user}
    try:
        captain = request_captain(**target)
    except ValidationError as exc:
        messages.error(request, exc.message)
        return redirect("season_detail", season_id=season_id)
    action = request.POST.get("action")
    form = RequestPlayerForm(request.POST if action == "search" else None)
    status = 200
    context = {"season": captain.season, "team": captain.team, "form": form}
    if action == "search" and form.is_valid():
        try:
            role = form.cleaned_data["game_role"]
            options = replacement_options(captain, role)
            profile, token = preview_request_join(
                captain, race_id, form.cleaned_data["nickname"], role
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            if isinstance(exc, SearchLimitExceeded):
                status = 429
        else:
            context.update(
                found=profile.nickname,
                token=token,
                preview=preview_id(token),
                role=GameRole(role).label,
                options=options,
            )
    elif action in ("join", "leave"):
        selection = RequestMemberForm(request.POST)
        try:
            if not selection.is_valid():
                raise ValidationError(_("Choose a current member of your team."))
            change = submit_change_request(
                **target,
                member_id=selection.cleaned_data["member_id"],
                token=request.POST.get("token", "") if action == "join" else None,
            )
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            if change.paired_request_id:
                messages.success(request, _("Paired join and leave requests submitted."))
            else:
                messages.success(request, _("Roster request submitted."))
            return redirect("season_detail", season_id=season_id)
    context["members"] = request_roster(captain.team)
    return render(request, "teams/requests.html", context, status=status)
