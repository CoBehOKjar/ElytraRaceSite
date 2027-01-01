"""Обзор прав в разделе управления сайтом."""

import json
from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.functional import Promise
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts import services
from accounts.models import User, UserRole
from api.schema import documentation, openapi_schema
from core.decorators import role_required
from core.forms import ApiKeyForm, AuditFilters, BanForm, BanTargetForm
from core.htmx import is_htmx
from core.models import ApiKey
from core.services import (
    create_api_key,
    filter_audit,
    has_role,
    revoke_api_key,
    staff_audit_entries,
    staff_bans,
)
from scores.forms import ResultForm
from scores.models import ScoreEntry
from scores.replay.services import import_replay, upload_replay_track
from scores.replay.views import replay_csv, select_replay
from scores.services import delete_result, save_manual_result
from seasons.forms import PointsFormSet, RaceSettingsForm, SeasonForm
from seasons.htmx import with_statuses
from seasons.models import Race, Season
from seasons.services import (
    archive_blocked,
    archive_event,
    change_event_status,
    managed_seasons,
    save_race,
    save_season,
    visible_races,
    visible_seasons,
)
from teams.models import GameRole, Membership
from teams.services import decide_request, issue_ban, pending_requests, revoke_ban


@dataclass(frozen=True)
class StaffTab:
    name: str
    route: str
    label: Promise
    minimum: UserRole


MODERATION = StaffTab("moderation", "", _("Moderation"), UserRole.HELPER)
EVENTS = StaffTab("events", "events/", _("Seasons and races"), UserRole.ORGANIZER)
API_KEYS = StaffTab("api_keys", "api-keys/", _("API keys"), UserRole.ADMIN)
ACCESS = StaffTab("access", "access/", _("Roles and archives"), UserRole.ADMIN)
TABS = (
    MODERATION,
    EVENTS,
    API_KEYS,
    ACCESS,
)


def _render_tab(
    request: HttpRequest,
    tab: StaffTab,
    *,
    status: int = 200,
    template: str = "core/staff.html",
    **extra: object,
) -> HttpResponse:
    tabs = [item for item in TABS if has_role(request.user, item.minimum)]
    if tab == ACCESS and template == "core/staff.html":
        extra["registered_users"] = (
            extra.get("results", [])
            if extra.get("query")
            else services.registered_users(request.user)
        )
        extra["roles"] = UserRole.choices
        extra["archive_seasons"] = managed_seasons()
    return render(request, template, {"tabs": tabs, "current": tab, **extra}, status=status)


@require_safe
@never_cache
def overview(request: HttpRequest, tab: StaffTab) -> HttpResponse:
    if tab == MODERATION:
        return audit_log(request)
    if tab == EVENTS:
        return _render_tab(
            request,
            tab,
            template="seasons/manage.html",
            seasons=managed_seasons(),
            season_statuses=Season.Status.choices,
            race_statuses=Race.Status.choices,
        )
    return _render_tab(request, tab)


@role_required(API_KEYS.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
@sensitive_variables()
def api_keys(request: HttpRequest) -> HttpResponse:
    form = ApiKeyForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            key, secret = create_api_key(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return _render_tab(
                request, API_KEYS, template="core/api_key_created.html", key=key, secret=secret
            )
    keys = ApiKey.objects.defer("key_hash").select_related("created_by").order_by("-pk")
    return _render_tab(
        request,
        API_KEYS,
        template="core/api_keys.html",
        form=form,
        keys=keys,
        operations=documentation(),
    )


@role_required(API_KEYS.minimum)
@require_safe
@never_cache
def api_schema(request: HttpRequest) -> JsonResponse:
    return JsonResponse(
        openapi_schema(),
        json_dumps_params={"ensure_ascii": False, "indent": 2},
        headers={"Content-Disposition": 'attachment; filename="elytrarace-openapi.json"'},
    )


@role_required(API_KEYS.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
def api_key_revoke(request: HttpRequest, key_id: int) -> HttpResponse:
    key = get_object_or_404(ApiKey.objects.defer("key_hash"), pk=key_id)
    if request.method == "POST" and request.POST.get("confirm") == "yes":
        if revoke_api_key(actor=request.user, key_id=key_id):
            messages.success(request, gettext("API key revoked."))
        else:
            messages.info(request, gettext("This API key has already been revoked."))
        return redirect("staff:api_keys")
    return _render_tab(request, API_KEYS, template="core/api_key_revoke.html", key=key)


@role_required(UserRole.ADMIN)
@require_POST
@never_cache
def search_users(request: HttpRequest) -> HttpResponse:
    query = request.POST.get("query", "").strip()
    try:
        results = services.search_role_users(request.user, query)
    except services.SearchLimitExceeded as exc:
        return _render_tab(request, ACCESS, status=429, query=query, search_error=exc.message)
    return _render_tab(request, ACCESS, query=query, results=results)


@role_required(UserRole.ADMIN)
@require_safe
@never_cache
def player_skin(request: HttpRequest, user_id: int) -> HttpResponse:
    player = get_object_or_404(
        User.objects.select_related("minecraft_account"), pk=user_id, is_anonymized=False
    )
    url = services.minecraft_skin(player, preview=None)
    return redirect(url) if url else HttpResponse(status=204)


@role_required(UserRole.ADMIN)
@require_POST
@never_cache
def change_role(request: HttpRequest, user_id: int) -> HttpResponse:
    try:
        user = services.change_user_role(
            actor=request.user, user_id=user_id, role=request.POST.get("role", "")
        )
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            gettext("New role for user #%(id)s: %(role)s.")
            % {"id": user.pk, "role": user.get_role_display()},
        )
        if user.pk == request.user.pk:
            if is_htmx(request):
                return HttpResponse(headers={"HX-Redirect": reverse("home")})
            return redirect("home")
        if is_htmx(request):
            trigger = {
                "eventStatuses": {
                    "statuses": {f"role-{user.pk}": [user.role, user.get_role_display()]}
                }
            }
            return HttpResponse(headers={"HX-Trigger": json.dumps(trigger)})
    if is_htmx(request):
        return HttpResponse()
    return redirect("staff:access")


@role_required(MODERATION.minimum)
@require_safe
@never_cache
def redirect_audit(request: HttpRequest) -> HttpResponse:
    return redirect(reverse("staff:moderation", query=request.GET))


@never_cache
def audit_log(request: HttpRequest) -> HttpResponse:
    entries = staff_audit_entries()
    form = AuditFilters(request.GET, entries)
    page = numbers = None
    if form.is_valid():
        filtered = filter_audit(entries, zone=request.user.timezone, **form.cleaned_data)
        paginator = Paginator(filtered, 25)
        page = paginator.get_page(request.GET.get("page"))
        numbers = paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)
    return _render_tab(
        request,
        MODERATION,
        template="core/audit.html",
        form=form,
        page=page,
        numbers=numbers,
        queue=pending_requests(),
        bans=staff_bans(request.user),
    )


@role_required(EVENTS.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
def season_settings(request: HttpRequest, season_id: int | None = None) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id) if season_id is not None else None
    data = request.POST if request.method == "POST" else None
    form = SeasonForm(data, season=season)
    initial = (
        list(season.points_rules.order_by("place").values("place", "points")) if season else []
    )
    points = PointsFormSet(data, prefix="points", initial=initial)
    if season is None:
        points.extra = 1
    if data is not None and form.is_valid() and points.is_valid():
        try:
            save_season(
                actor=request.user, season_id=season_id, points=points.rules(), **form.cleaned_data
            )
        except Season.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, gettext("Season saved."))
            return redirect("staff:events")
    return _render_tab(
        request, EVENTS, template="seasons/settings.html", season=season, form=form, points=points
    )


@role_required(EVENTS.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
def race_result(
    request: HttpRequest, season_id: int, race_id: int, entry_id: int | None = None
) -> HttpResponse:
    race = get_object_or_404(
        visible_races().select_related("season"),
        pk=race_id,
        season_id=season_id,
        season__archived_at=None,
    )
    entry = None
    if entry_id is not None:
        entry = get_object_or_404(
            race.scores.exclude(roster__game_role=GameRole.PIT_STOPPER), pk=entry_id
        )
    uploading = entry is None and request.method == "POST"
    upload = uploading and "upload_replay" in request.POST
    upload_map = uploading and "upload_track" in request.POST
    form = ResultForm(
        request.POST if request.method == "POST" and not (upload or upload_map) else None,
        race=race,
        entry=entry,
    )
    replay_errors = []
    track_errors = []
    if upload_map:
        try:
            upload_replay_track(actor=request.user, race=race, track=request.FILES.get("track"))
        except Race.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            track_errors = exc.messages
        else:
            messages.success(request, gettext("Map uploaded."))
            return redirect("staff:race_result", season_id, race_id)
    elif upload:
        try:
            _, skipped = import_replay(
                actor=request.user,
                race=race,
                files=request.FILES.getlist("recordings"),
            )
        except Race.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            replay_errors = exc.messages
        else:
            messages.success(request, gettext("Replay published."))
            if skipped:
                messages.warning(
                    request,
                    gettext("Skipped players without a position or UUID: %s.") % ", ".join(skipped),
                )
            return redirect("staff:race_result", season_id, race_id)
    if form.is_valid():
        try:
            save_manual_result(
                race=race, actor=request.user, entry_id=entry_id, **form.cleaned_data
            )
        except (Race.DoesNotExist, ScoreEntry.DoesNotExist) as exc:
            raise Http404 from exc
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, gettext("Result saved."))
            if entry is not None:
                return redirect("race_detail", season_id, race_id)
            return redirect("staff:race_result", season_id, race_id)
    return _render_tab(
        request,
        EVENTS,
        template="scores/result_form.html",
        editing=entry is not None,
        replay_errors=replay_errors,
        track_errors=track_errors,
        race=race,
        form=form,
        finished=race.status == Race.Status.FINISHED,
    )


@role_required(EVENTS.minimum)
@require_POST
def remove_result(
    request: HttpRequest, season_id: int, race_id: int, entry_id: int
) -> HttpResponse:
    try:
        delete_result(season_id=season_id, race_id=race_id, entry_id=entry_id, actor=request.user)
    except (Race.DoesNotExist, ScoreEntry.DoesNotExist) as exc:
        raise Http404 from exc
    messages.success(request, gettext("Result deleted."))
    return redirect("race_detail", season_id, race_id)


@role_required(EVENTS.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
def race_settings(request: HttpRequest, season_id: int, race_id: int | None = None) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    race = get_object_or_404(visible_races(season), pk=race_id) if race_id is not None else None
    data = request.POST if request.method == "POST" else None
    # Скрипт определения пояса может обновить профиль уже после открытия формы.
    zone = request.POST.get("zone", request.user.timezone)
    form = RaceSettingsForm(data, request.FILES or None, race=race, zone=zone)
    if form.is_valid():
        try:
            save_race(actor=request.user, season_id=season_id, race_id=race_id, **form.cleaned_data)
        except (Season.DoesNotExist, Race.DoesNotExist) as exc:
            raise Http404 from exc
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, gettext("Race saved."))
            return redirect("staff:events")
    return _render_tab(
        request, EVENTS, template="seasons/race_settings.html", season=season, race=race, form=form
    )


@role_required(EVENTS.minimum)
@require_POST
def event_status(request: HttpRequest, season_id: int, race_id: int | None = None) -> HttpResponse:
    try:
        event = change_event_status(
            actor=request.user,
            season_id=season_id,
            race_id=race_id,
            status=request.POST.get("status", ""),
        )
    except (Season.DoesNotExist, Race.DoesNotExist) as exc:
        raise Http404 from exc
    except ValidationError as exc:
        messages.error(request, exc.message)
        if is_htmx(request):
            return HttpResponse()
    else:
        messages.success(request, gettext("Status saved."))
        if is_htmx(request):
            return with_statuses(HttpResponse(), event)

    source = request.POST.get("source")
    if source == "race" and race_id is not None:
        return redirect("race_detail", season_id, race_id)
    if source == "season":
        query = {"race": race_id} if race_id is not None else None
        return redirect(reverse("season_detail", args=[season_id], query=query))
    return redirect("staff:events")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
@never_cache
def archive_confirmation(
    request: HttpRequest, season_id: int, race_id: int | None = None
) -> HttpResponse:
    if request.method == "POST" and request.POST.get("confirm") == "yes":
        try:
            archive_event(actor=request.user, season_id=season_id, race_id=race_id)
        except (Season.DoesNotExist, Race.DoesNotExist) as exc:
            raise Http404 from exc
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(
                request,
                gettext("Race archived.") if race_id is not None else gettext("Season archived."),
            )
        return redirect("staff:access")
    season = get_object_or_404(visible_seasons(), pk=season_id)
    race = get_object_or_404(visible_races(season), pk=race_id) if race_id is not None else None
    return _render_tab(
        request,
        ACCESS,
        template="seasons/archive_confirm.html",
        season=season,
        race=race,
        blocked=archive_blocked(race or season),
        status=400 if request.method == "POST" else 200,
    )


@role_required(MODERATION.minimum)
@require_http_methods(["GET", "POST"])
@never_cache
def ban_player(
    request: HttpRequest,
    season_id: int | None = None,
    team_id: int | None = None,
    member_id: int | None = None,
) -> HttpResponse:
    member = None
    if member_id is not None:
        member = get_object_or_404(
            Membership.objects.select_related("season", "account", "user"),
            pk=member_id,
            season_id=season_id,
            team_id=team_id,
            team__season_id=season_id,
            season__archived_at=None,
        )
    status = 200
    token = request.POST.get("token", "") if member is None else ""
    retry = "retry" in request.POST and member is None
    confirming = request.method == "POST" and not retry and (member is not None or bool(token))
    form = BanForm(
        request.POST if confirming else None,
        initial=request.POST.dict() if not confirming else None,
        season=member.season if member else None,
    )
    search = BanTargetForm()
    found = None
    if retry:
        services.discard_ban_target(request.user, token)
    elif confirming:
        try:
            if form.is_valid():
                data = form.cleaned_data
                issue_ban(
                    actor=request.user,
                    member=member,
                    token=token,
                    season_id=None if data["scope"] == "global" else int(data["scope"]),
                    hours=data["duration"],
                    reason=data["reason"],
                    admin_comment=data["admin_comment"],
                )
                messages.success(request, gettext("Ban issued."))
                return redirect("staff:moderation")
            if not member:
                found = services.pending_ban_target(request.user, token)
        except ValidationError as exc:
            form.add_error(None, exc)
    elif request.method == "POST":
        search = BanTargetForm(request.POST)
        if search.is_valid():
            try:
                found, token = services.preview_ban_target(
                    request.user, search.cleaned_data["target"]
                )
            except ValidationError as exc:
                if isinstance(exc, services.SearchLimitExceeded):
                    status = 429
                search.add_error("target", exc)
    return _render_tab(
        request,
        MODERATION,
        template="core/ban_form.html" if is_htmx(request) else "core/ban.html",
        member=member,
        form=form,
        status=status,
        search=search,
        found=found,
        token=token,
        preview=services.preview_id(token) if found else None,
    )


@role_required(MODERATION.minimum)
@require_POST
def unban(request: HttpRequest, ban_id: int) -> HttpResponse:
    try:
        revoke_ban(actor=request.user, ban_id=ban_id)
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, gettext("Ban lifted."))
    return redirect("staff:moderation")


@role_required(MODERATION.minimum)
@require_POST
def review_request(request: HttpRequest, request_id: int) -> HttpResponse:
    try:
        decide_request(
            actor=request.user, request_id=request_id, decision=request.POST.get("decision", "")
        )
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, gettext("Roster decision saved."))
    season = request.POST.get("season", "")
    if season.isascii() and season.isdecimal():
        return redirect("season_detail", season)
    return redirect("staff:moderation")


app_name = "staff"
urlpatterns = [
    path(API_KEYS.route, api_keys, name=API_KEYS.name),
    path("api-keys/openapi.json", api_schema, name="api_schema"),
    path("api-keys/<int:key_id>/revoke/", api_key_revoke, name="api_key_revoke"),
    path("requests/<int:request_id>/", review_request, name="decide_request"),
    path("bans/new/", ban_player, name="ban"),
    path("bans/<int:season_id>/<int:team_id>/<int:member_id>/", ban_player, name="ban_member"),
    path("bans/<int:ban_id>/revoke/", unban, name="unban"),
    path("access/seasons/<int:season_id>/archive/", archive_confirmation, name="season_archive"),
    path(
        "access/seasons/<int:season_id>/races/<int:race_id>/archive/",
        archive_confirmation,
        name="race_archive",
    ),
    path("events/<int:season_id>/status/", event_status, name="season_status"),
    path("events/<int:season_id>/races/<int:race_id>/status/", event_status, name="race_status"),
    path("events/<int:season_id>/races/new/", race_settings, name="race_create"),
    path("events/<int:season_id>/races/<int:race_id>/edit/", race_settings, name="race_edit"),
    path(
        "events/<int:season_id>/races/<int:race_id>/result/<int:entry_id>/edit/",
        race_result,
        name="edit_result",
    ),
    path(
        "events/<int:season_id>/races/<int:race_id>/result/<int:entry_id>/delete/",
        remove_result,
        name="delete_result",
    ),
    path(
        "events/<int:season_id>/races/<int:race_id>/result/replays/<int:replay_id>/publish/",
        select_replay,
        name="select_replay",
    ),
    path(
        "events/<int:season_id>/races/<int:race_id>/result/replays/<int:replay_id>/<str:part>.csv",
        replay_csv,
        name="replay_csv",
    ),
    path("events/<int:season_id>/races/<int:race_id>/result/", race_result, name="race_result"),
    path("events/new/", season_settings, name="season_create"),
    path("events/<int:season_id>/edit/", season_settings, name="season_edit"),
    path("audit/", redirect_audit, name="audit"),
    path("access/search/", search_users, name="search_users"),
    path("access/users/<int:user_id>/skin/", player_skin, name="player_skin"),
    path("access/users/<int:user_id>/role/", change_role, name="change_role"),
] + [
    path(tab.route, role_required(tab.minimum)(overview), {"tab": tab}, name=tab.name)
    for tab in TABS
    if tab != API_KEYS
]
