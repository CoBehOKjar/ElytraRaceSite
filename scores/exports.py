import csv
from codecs import BOM_UTF8

from django.http import HttpResponse
from django.utils.translation import gettext as _

from core.templatetags.event_time import race_time
from scores.services import RaceResult, race_results
from seasons.models import Race


def _player_cell(result: RaceResult) -> str:
    label = result.player
    if result.team_name is not None:
        label = f"{label} ({result.team_name}, {result.team_color})"
    # Табличный редактор не должен выполнять формулы из пользовательских данных.
    if label.lstrip().startswith(("=", "+", "-", "@")) or label.startswith(("\t", "\r", "\n")):
        return "'" + label
    return label


def race_csv(race: Race) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="race-{race.pk}-results.csv"'
    response.write(BOM_UTF8)
    writer = csv.writer(response, delimiter=";")
    writer.writerow([_("Place"), _("Player"), _("Points"), _("Time"), _("Time penalty")])
    for result in race_results(race):
        writer.writerow(
            [
                result.place if result.team_color else "999+",
                _player_cell(result),
                result.points,
                race_time(result.time_ticks),
                race_time(result.penalty_ticks),
            ]
        )
    return response
