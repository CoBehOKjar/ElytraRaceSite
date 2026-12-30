import re

import pytest
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from scores.services import delete_result, store_result
from seasons.models import Race
from teams.models import GameRole
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def poll_url(response: HttpResponse) -> str:
    match = re.search(r'hx-get="([^"]+\?(?:results|teams)_version=[a-f0-9]+)"', response.text)
    assert match and 'hx-trigger="every 10s" hx-swap="outerHTML"' in response.text
    return match[1]


def poll(client: Client, url: str, *, changed: bool) -> HttpResponse:
    response = client.get(url, HTTP_HX_REQUEST="true")
    assert "no-store" in response["Cache-Control"]
    if changed:
        assert response.status_code == 200 and poll_url(response) != url
        assert "<header" not in response.text and "race-card" not in response.text
    else:
        assert response.status_code == 204 and not response.content
    return response


def test_results_polling(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scores.services.now_ts", lambda: 1800000000)
    race = make_race(make_season(), status=Race.Status.FINISHED)
    actor = make_user(role="organizer")
    account = make_account(nickname="Pilot")
    make_membership(make_team(race.season), account=account)
    page = reverse("race_detail", args=[race.season_id, race.pk])
    empty = poll_url(client.get(page))
    poll(client, empty, changed=False)
    store_result(race=race, account=account, actor=actor, time_ticks=20)
    first = poll(client, empty, changed=True)
    assert (
        '00:01<span class="milliseconds">:000</span>' in first.text
        and "result-actions" not in first.text
    )
    url = poll_url(first)
    store_result(race=race, account=account, actor=actor, time_ticks=20)
    poll(client, url, changed=False)
    entry = store_result(race=race, account=account, actor=actor, time_ticks=25, penalty_ticks=1)
    update = poll(client, url, changed=True)
    assert (
        '00:01<span class="milliseconds">:250</span>' in update.text
        and '00:00<span class="milliseconds">:050</span>' in update.text
    )
    account.nickname = "Renamed"
    account.save()
    renamed = poll(client, poll_url(update), changed=True)
    assert "Renamed" in renamed.text
    client.force_login(actor)
    staff = poll(client, poll_url(renamed), changed=True)
    assert 'class="result-actions"' in staff.text
    poll(client, poll_url(staff), changed=False)
    delete_result(race_id=race.pk, season_id=race.season_id, entry_id=entry.pk, actor=actor)
    assert "Результатов пока нет" in poll(client, poll_url(staff), changed=True).text
    race.archived_at = 1
    race.save()
    assert client.get(empty, HTTP_HX_REQUEST="true").status_code == 404


def test_teams_polling(client: Client) -> None:
    season = make_season()
    make_race(season)
    page = reverse("season_detail", args=[season.pk])
    empty = poll_url(client.get(page))
    make_team(make_season())
    poll(client, empty, changed=False)
    team = make_team(season, name="Blue")
    member = make_membership(team, account=make_account(nickname="Pilot"))
    guest = poll(client, empty, changed=True)
    assert "Blue" in guest.text and "Pilot" in guest.text and "member-actions" not in guest.text
    assert "race-previews" not in guest.text
    member.game_role = GameRole.PIT_STOPPER
    member.save()
    changed = poll(client, poll_url(guest), changed=True)
    assert member.get_game_role_display() in changed.text
    client.force_login(make_user(role="helper"))
    staff = poll(client, poll_url(changed), changed=True)
    assert "member-actions" in staff.text and "csrfmiddlewaretoken" in staff.text
    poll(client, poll_url(staff), changed=False)
    other = make_team(season)
    two = poll(client, poll_url(staff), changed=True)
    assert "move-dialog" in two.text and "move-player" in two.text
    team.name = "<Red>"
    team.save()
    other.delete()
    one = poll(client, poll_url(two), changed=True)
    assert "&lt;Red&gt;" in one.text and "move-dialog" not in one.text
    client.logout()
    assert "member-actions" not in poll(client, poll_url(one), changed=True).text
    season.archived_at = 1
    season.save()
    assert client.get(empty, HTTP_HX_REQUEST="true").status_code == 404
