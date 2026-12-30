"""Публичные данные для превью ссылок. Содержимое не зависит от сессии."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from django.templatetags.static import static
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.models import RulesVersion
from core.templatetags.event_time import MOSCOW, race_time
from core.time import now_ts
from scores.services import RaceResult, SeasonStandings
from seasons.models import Race, Season
from seasons.services import archived_races, visible_races, visible_seasons
from teams.models import TEAM_COLOR_HEX, Team
from teams.services import active_invites


@dataclass(frozen=True)
class Preview:
    title: str
    description: str
    image: str = ""
    color: str = "#83D72A"

    @property
    def image_url(self) -> str:
        return self.image or static("img/logos/site-logo-light.png")


def _date(timestamp: int, *, time: bool = True) -> str:
    local = datetime.fromtimestamp(timestamp, MOSCOW)
    if time:
        return f"{local:%d.%m.%Y · %H:%M} {_('MSK')}"
    return local.strftime("%d.%m.%Y")


def _text(*lines: str) -> str:
    return "\n".join(line for line in lines if line).replace("—", "-")


def _start(race: Race | None) -> str:
    if not race:
        return ""
    return _("Next race - %(race)s · %(start)s") % {
        "race": race.name,
        "start": _date(race.starts_at),
    }


def overview(*, season_count: int | None = None) -> Preview:
    running = visible_seasons().filter(status=Season.Status.RUNNING)
    race = (
        visible_races()
        .filter(
            season__in=running,
            starts_at__gt=now_ts(),
            status__in=(Race.Status.BUILDING, Race.Status.REGISTRATION),
        )
        .select_related("season")
        .first()
    )
    season = race.season if race else running.last()
    current = _("Current season - %s") % season.name if season else ""
    if season_count is not None:
        return Preview(
            _("Seasons | ElytraRace"),
            _text(
                _("Available seasons - %d. Choose a season to see the schedule, teams and results.")
                % season_count,
                f"{current} · {season.get_status_display()}" if season else "",
            ),
        )
    return Preview(
        "ElytraRace",
        _text(
            _("A site for organizing elytra races."), current, _start(race), _("Vibecode forever")
        ),
    )


def rules(version: RulesVersion | None) -> Preview:
    return Preview(
        _("Rules | ElytraRace"),
        _text(
            _("Racers' problems are no concern of the organizers."),
            _("Last update - %s") % _date(version.created_at, time=False) if version else "",
        ),
    )


def archive(season_count: int) -> Preview:
    return Preview(
        _("Archive | ElytraRace"),
        _text(
            _("Tracks, race results and standings from past seasons."),
            _("Seasons - %(seasons)d · Races - %(races)d")
            % {"seasons": season_count, "races": archived_races().count()},
        ),
    )


def _points(count: int) -> str:
    return ngettext("%d point", "%d points", count) % count


def _leaders(standings: SeasonStandings) -> str:
    return "\n".join(
        _("%(place)d. %(player)s - %(points)s")
        % {"place": row.place, "player": row.player, "points": _points(row.points)}
        for row, _teams in standings[:3]
    )


def season_card(
    season: Season,
    races: Iterable[Race],
    standings: SeasonStandings,
    *,
    team_count: int,
    places: tuple[int, int] | None = None,
) -> Preview:
    items = list(races)
    if places is None:
        return Preview(
            _("Archive · %s") % season.name,
            _text(
                season.get_status_display(),
                _("Teams - %(teams)d · Races - %(races)d")
                % {"teams": team_count, "races": len(items)},
                _leaders(standings),
            ),
        )
    remaining, total = places
    now = now_ts()
    upcoming = [
        r
        for r in items
        if r.starts_at > now and r.status in (Race.Status.BUILDING, Race.Status.REGISTRATION)
    ]
    finished = sum(r.status == Race.Status.FINISHED for r in items)
    return Preview(
        f"{season.name} · {season.get_status_display()}",
        _text(
            _start(upcoming[0] if upcoming and season.status != Season.Status.FINISHED else None),
            _("Teams - %(teams)d/%(limit)d · Free places - %(places)d/%(total)d")
            % {"teams": team_count, "limit": season.max_teams, "places": remaining, "total": total},
            _("Races completed - %(done)d · Scheduled - %(planned)d")
            % {"done": finished, "planned": len(upcoming)},
            _leaders(standings),
        ),
    )


def race_card(race: Race, results: list[RaceResult], *, archived: bool = False) -> Preview:
    image = ""
    if race.track_image and race.track_image.storage.exists(race.track_image.name):
        image = reverse("archive_track_image" if archived else "track_image", args=[race.pk])
    season = _("Season “%s”") % race.season.name
    if race.status == Race.Status.FINISHED:
        title = _("Results · %s") % race.name
        leaders = []
        for row in results[:3]:
            if row.place >= 999:
                continue
            minutes, seconds, ms = race_time(row.time_ticks + row.penalty_ticks).split(":")
            leaders.append(
                _("%(place)d. %(player)s - %(time)s · %(points)s")
                % {
                    "place": row.place,
                    "player": row.player,
                    "time": f"{minutes}:{seconds}.{ms}",
                    "points": _points(row.points),
                }
            )
        description = _text(
            f"{season} · {_date(race.starts_at, time=False)}",
            _("Participants - %d") % len(results),
            *leaders,
        )
    else:
        title = f"{race.name} · {race.get_status_display()}"
        description = _text(
            season,
            _("Start - %s") % _date(race.starts_at),
            _("Difficulty - %(difficulty)s · Laps - %(laps)d")
            % {"difficulty": race.get_difficulty_display(), "laps": race.laps},
        )
    return Preview(_("Archive · %s") % title if archived else title, description, image)


def invitation(season_id: int, team_id: int, code: str) -> Preview | None:
    if not code:
        return None
    team = (
        Team.objects.select_related("season")
        .filter(
            pk=team_id,
            season_id=season_id,
            season__archived_at=None,
            access_mode=Team.AccessMode.INVITE,
        )
        .first()
    )
    if not team:
        return None
    invite = active_invites(team).filter(code=code).first()
    if not invite:
        return None
    return Preview(
        _("Invitation to team “%s”") % team.name,
        _text(
            _("Season “%s”") % team.season.name,
            _("Team color - %s") % team.get_color_display().lower(),
            _("Members - %(count)d/%(limit)d")
            % {"count": team.memberships.count(), "limit": team.season.max_team_size},
            _("Valid until - %s") % _date(invite.expires_at),
        ),
        color=TEAM_COLOR_HEX[team.color],
    )
