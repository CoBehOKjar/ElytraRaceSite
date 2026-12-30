import json

import pytest
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from seasons.services import auto_start_race
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", [None, "organizer"])
def test_poll_after_auto_start(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    season = make_season(status="running")
    race = make_race(season, starts_at=100, auto_start=True)
    make_race(season, starts_at=200, archived_at=1)
    detail = reverse("race_detail", args=[season.pk, race.pk])
    overview = reverse("season_detail", args=[season.pk])
    version = client.get(detail).context["results_version"]
    assert auto_start_race(race.pk, race.starts_at)
    race_status = {f"status-race-{race.pk}": ["running", "Идёт"]}
    season_status = {f"status-season-{season.pk}": ["running", "Идёт"], **race_status}
    for path, key, current, expected in (
        (detail, "results_version", version, race_status),
        (overview, "teams_version", client.get(overview).context["teams_version"], season_status),
    ):
        for value, code in (("old", 200), (current, 204)):
            response = client.get(path, {key: value}, HTTP_HX_REQUEST="true")
            assert response.status_code == code
            assert json.loads(response["HX-Trigger"])["eventStatuses"]["statuses"] == expected


@pytest.mark.parametrize("kind", ["season", "race"])
def test_status_save_without_navigation(client: Client, kind: str) -> None:
    client.force_login(make_user(role="organizer"))
    season = make_season()
    race = make_race(season)
    event = season if kind == "season" else race
    args = [season.pk] if kind == "season" else [season.pk, race.pk]
    url = reverse(f"staff:{kind}_status", args=args)
    response = client.post(url, {"status": "running", "source": kind}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200 and 'hx-swap-oob="true"' in response.text
    assert json.loads(response["HX-Trigger"])["eventStatuses"]["statuses"] == {
        f"status-{kind}-{event.pk}": ["running", "Идёт"]
    }
    error = client.post(url, {"status": "bad", "source": kind}, HTTP_HX_REQUEST="true")
    assert "HX-Trigger" not in error and 'role="alert"' in error.text
    assert AuditLog.objects.count() == 1
