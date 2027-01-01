from hashlib import sha256

from django.db.models import Prefetch
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from accounts.models import UserRole
from core import previews
from core.htmx import is_htmx
from core.services import has_role
from core.time import now_ts
from scores.exports import race_csv, season_csv
from scores.services import race_results, results_version, season_standings
from seasons.htmx import with_statuses
from seasons.models import Race, Season
from seasons.services import (
    archived_races,
    archived_seasons,
    initial_race_preview,
    registration_closed_reason,
    season_capacity,
    season_teams,
    visible_races,
    visible_seasons,
)
from teams.forms import TeamAccessForm
from teams.services import pending_requests, request_race, role_swap_candidates


@require_safe
@never_cache
def archive(request: HttpRequest) -> HttpResponse:
    seasons = archived_seasons()
    separate = archived_races().filter(season__archived_at=None).select_related("season")
    return render(
        request,
        "seasons/archive.html",
        {
            "seasons": seasons,
            "link_preview": previews.archive(len(seasons)),
            "races": separate.order_by("-archived_at", "-pk"),
        },
    )


@require_safe
@never_cache
def archive_season(request: HttpRequest, season_id: int) -> HttpResponse:
    season = get_object_or_404(archived_seasons(), pk=season_id)
    races = archived_races().filter(season=season)
    standings = season_standings(season)
    return render(
        request,
        "seasons/archive_detail.html",
        {
            "archived": True,
            "season": season,
            "races": races,
            "standings": standings,
            "link_preview": previews.season_card(
                season, races, standings, team_count=season.teams.count()
            ),
        },
    )


@require_safe
@never_cache
def archive_race(request: HttpRequest, season_id: int, race_id: int) -> HttpResponse:
    race = get_object_or_404(
        archived_races().select_related("season"), pk=race_id, season_id=season_id
    )
    results = race_results(race)
    return render(
        request,
        "seasons/archive_detail.html",
        {
            "archived": True,
            "season": race.season,
            "race": race,
            "results": results,
            "link_preview": previews.race_card(race, results, archived=True),
            "replay": race.replays.filter(published=True).first(),
        },
    )


@require_safe
@never_cache
def season_list(request: HttpRequest) -> HttpResponse:
    seasons = visible_seasons()
    return render(
        request,
        "seasons/list.html",
        {
            "seasons": seasons,
            "can_manage": has_role(request.user, UserRole.ORGANIZER),
            "link_preview": previews.overview(season_count=len(seasons)),
        },
    )


@require_safe
@never_cache
def season_detail(request: HttpRequest, season_id: int) -> HttpResponse:
    poll_standings = is_htmx(request) and "standings_version" in request.GET
    poll_teams = is_htmx(request) and "teams_version" in request.GET
    seasons = visible_seasons()
    if not poll_standings:
        seasons = seasons.prefetch_related(Prefetch("races", queryset=visible_races()))
    season = get_object_or_404(seasons, pk=season_id)
    context = {"season": season}
    if not poll_teams:
        standings = season_standings(season)
        version = results_version(standings)
        context.update(standings=standings, standings_version=version)
        if poll_standings:
            if request.GET["standings_version"] == version:
                return HttpResponse(status=204, content_type="text/plain")
            return render(request, "scores/season_results.html", context)

    now = now_ts()
    can_manage = has_role(request.user, UserRole.ORGANIZER)
    races = season.races.all()
    can_moderate = has_role(request.user, UserRole.HELPER)
    initial = initial_race_preview(season, at=now)
    if can_manage and (selected := request.GET.get("race")):
        initial = next((race for race in races if str(race.pk) == selected), initial)
    member = None
    access_form = None
    racers, reserves = [], []
    active_race = None
    if request.user.is_authenticated:
        member = (
            season.memberships.select_related("team", "season", "user")
            .filter(user=request.user)
            .first()
        )
        if member and member.is_captain:
            active_race = request_race(member, at=now)
            racers, reserves = role_swap_candidates(member, active_race, at=now)
            if season.status == Season.Status.RUNNING:
                access_form = TeamAccessForm(initial={"access_mode": member.team.access_mode})
    teams = season_teams(season)
    remaining_teams, remaining_places, total_places = season_capacity(season, teams)
    context.update(
        {
            "teams": teams,
            "remaining_teams": remaining_teams,
            "remaining_places": remaining_places,
            "can_moderate": can_moderate,
            "queue": pending_requests().filter(race__season=season) if can_moderate else None,
            "roster_time": now,
            "request_race": active_race,
            "my_team_id": member.team_id if member else None,
            "access_form": access_form,
            "racers": racers,
            "reserves": reserves,
            "is_captain": member and member.is_captain,
            "closed_reason": registration_closed_reason(season, request.user, at=now),
        }
    )
    # Маска CSRF меняется при каждом запросе и не должна влиять на версию карточек.
    token = get_token(request)
    cards = render_to_string("seasons/team_cards.html", {**context, "csrf_token": token}, request)
    version = sha256(cards.replace(token, "").encode()).hexdigest()
    context.update(team_cards=cards, teams_version=version)
    if poll_teams:
        if request.GET["teams_version"] == version:
            response = HttpResponse(status=204, content_type="text/plain")
        else:
            response = render(request, "seasons/team_list.html", context)
        return with_statuses(response, season, *races)
    context.update(
        races=races,
        initial_race=initial,
        link_preview=previews.season_card(
            season, races, standings, team_count=len(teams), places=(remaining_places, total_places)
        ),
        season_statuses=Season.Status.choices if can_manage else None,
        race_statuses=Race.Status.choices if can_manage else None,
    )
    return render(request, "seasons/detail.html", context)


@require_safe
@never_cache
def race_detail(request: HttpRequest, season_id: int, race_id: int) -> HttpResponse:
    season = get_object_or_404(visible_seasons(), pk=season_id)
    races = visible_races(season)
    race = get_object_or_404(races, pk=race_id)
    can_manage = has_role(request.user, UserRole.ORGANIZER)
    results = race_results(race)
    version = results_version(results, can_manage=can_manage)
    polling = is_htmx(request) and "results_version" in request.GET
    if polling and request.GET["results_version"] == version:
        return with_statuses(HttpResponse(status=204, content_type="text/plain"), race)
    response = render(
        request,
        "scores/race_results.html" if polling else "seasons/race.html",
        {
            "season": season,
            "races": races,
            "race": race,
            "results": results,
            "results_version": version,
            "replay": None if polling else race.replays.filter(published=True).first(),
            "link_preview": None if polling else previews.race_card(race, results),
            "race_statuses": Race.Status.choices if can_manage else None,
        },
    )
    return with_statuses(response, race) if polling else response


@require_safe
@never_cache
def season_results_csv(
    request: HttpRequest, season_id: int, *, archived: bool = False
) -> HttpResponse:
    season = get_object_or_404(archived_seasons() if archived else visible_seasons(), pk=season_id)
    return season_csv(season)


@require_safe
@never_cache
def race_results_csv(
    request: HttpRequest, season_id: int, race_id: int, *, archived: bool = False
) -> HttpResponse:
    races = archived_races() if archived else visible_races().filter(season__archived_at=None)
    race = get_object_or_404(races, pk=race_id, season_id=season_id)
    return race_csv(race)


@require_safe
def track_image(request: HttpRequest, race_id: int, *, archived: bool = False) -> FileResponse:
    races = archived_races() if archived else visible_races().filter(season__archived_at=None)
    race = get_object_or_404(races, pk=race_id)
    if not race.track_image:
        raise Http404
    try:
        stream = race.track_image.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response = FileResponse(stream, content_type="image/webp")
    response["Cache-Control"] = "no-cache"
    return response
