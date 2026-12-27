import csv
from codecs import BOM_UTF8
from collections.abc import Iterable

from django.http import HttpResponse
from django.utils.translation import gettext as _

from core.templatetags.event_time import race_time
from scores.services import race_results, season_standings
from seasons.models import Race, Season


def _player_cell(label: str) -> str:
    # Табличный редактор не должен выполнять формулы из пользовательских данных.
    if label.lstrip().startswith(("=", "+", "-", "@")) or label.startswith(("\t", "\r", "\n")):
        return "'" + label
    return label


def _csv_response(
    filename: str, headers: list[str], rows: Iterable[tuple[str | int, ...]]
) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write(BOM_UTF8)
    writer = csv.writer(response, delimiter=";")
    writer.writerow(headers)
    writer.writerows(rows)
    return response


def race_csv(race: Race) -> HttpResponse:
    rows = []
    for result in race_results(race):
        label = result.player
        if result.team_name is not None:
            label += f" ({result.team_name}, {result.team_color})"
        rows.append(
            (
                result.place if result.team_color else "999+",
                _player_cell(label),
                result.points,
                race_time(result.time_ticks),
                race_time(result.penalty_ticks),
            )
        )
    return _csv_response(
        f"race-{race.pk}-results.csv",
        [_("Place"), _("Player"), _("Points"), _("Time"), _("Time penalty")],
        rows,
    )


def season_csv(season: Season) -> HttpResponse:
    rows = []
    for result, teams in season_standings(season):
        label = result.player + "".join(f" ({team.name}, {team.color})" for team in teams)
        rows.append(
            (result.place, _player_cell(label), race_time(result.best_time_ticks), result.points)
        )
    return _csv_response(
        f"season-{season.pk}-results.csv",
        [_("Place"), _("Player"), _("Best time"), _("Total points")],
        rows,
    )
