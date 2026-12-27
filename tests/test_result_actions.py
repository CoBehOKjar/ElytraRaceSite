import pytest
from django.test import Client
from django.urls import reverse

from core.models import AuditLog
from scores.models import ScoreEntry
from scores.services import result_accounts, store_result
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


def action_url(entry: ScoreEntry, action: str) -> str:
    return reverse(f"staff:{action}_result", args=[entry.race.season_id, entry.race_id, entry.pk])


def test_edit_is_bound_to_the_selected_row(client: Client) -> None:
    actor = make_user(role="organizer")
    race = make_race(make_season(), status=Race.Status.FINISHED)
    team = make_team(race.season)
    player, other = make_account(), make_account()
    for account in (player, other):
        make_membership(team, account=account)
    entry = store_result(race=race, actor=actor, account=player, time_ticks=1242, penalty_ticks=5)
    page = reverse("race_detail", args=[race.season_id, race.pk])
    edit = action_url(entry, "edit")
    delete = action_url(entry, "delete")
    assert edit not in client.get(page).text
    client.force_login(make_user(role="helper"))
    assert delete not in client.get(page).text
    assert client.get(edit).status_code == client.post(edit).status_code == 403
    assert client.post(delete).status_code == 403
    client.force_login(actor)
    html = client.get(page).text
    assert html.index("Штраф") < html.index('class="result-actions"')
    assert edit in html and delete in html and "Удалить результат игрока" in html
    assert "Редактировать" in html and "Подтвердить удаление" in html
    form = client.get(edit)
    assert 'value="01:02:100"' in form.text and 'value="00:00:250"' in form.text
    assert form.context["form"].fields["account"].disabled
    response = client.post(edit, {"account": other.pk, "time_ticks": "50s", "penalty_ticks": "1s"})
    assert response.url == page
    saved = race.scores.get()
    assert saved.account == player and (saved.time_ticks, saved.penalty_ticks) == (1000, 20)
    assert client.get(delete).status_code == 405
    assert client.post(delete).url == page
    assert client.post(edit, {"time_ticks": "1s"}).status_code == 404
    assert client.post(delete).status_code == 404
    assert not race.scores.exists()
    assert list(result_accounts(race).order_by("pk")) == [player, other]
    assert (
        store_result(race=race, actor=actor, account=player, time_ticks=22).roster_id
        == entry.roster_id
    )


def test_pit_stopper_delete_only_and_standings(client: Client) -> None:
    actor = make_user(role="admin")
    client.force_login(actor)
    race = make_race(make_season())
    race.season.points_rules.create(place=1, points=25)
    team = make_team(race.season)
    pit = make_account(nickname="PitCrew")
    racer = make_account()
    make_membership(team, account=pit, game_role=GameRole.PIT_STOPPER)
    make_membership(team, account=racer)
    entry = store_result(race=race, actor=actor, account=pit, time_ticks=1)
    second = store_result(race=race, actor=actor, account=racer, time_ticks=3)
    assert second.place == 2
    edit = action_url(entry, "edit")
    delete = action_url(entry, "delete")
    html = client.get(reverse("race_detail", args=[race.season_id, race.pk])).text
    assert edit not in html and delete in html
    assert (
        client.get(edit).status_code == client.post(edit, {"time_ticks": "2s"}).status_code == 404
    )
    assert client.post(delete).status_code == 302
    second.refresh_from_db()
    assert (second.place, second.points) == (1, 25)
    log = AuditLog.objects.get(object_type="score_entry", object_id=entry.pk, after__isnull=True)
    assert log.before["account_id"] == pit.pk and log.actor_user == actor
    assert AuditLog.objects.latest("pk").after["place"] == 1
    assert "<bdi>PitCrew</bdi>" in client.get(reverse("staff:moderation")).text


def test_empty_snapshot_survives_deleting_last_outside_result(client: Client) -> None:
    actor = make_user(role="organizer")
    client.force_login(actor)
    race = make_race(make_season())
    entry = store_result(race=race, actor=actor, account=make_account(), time_ticks=10)
    assert client.get(action_url(entry, "edit")).status_code == 200
    assert client.post(action_url(entry, "delete")).status_code == 302
    late = make_account()
    make_membership(make_team(race.season), account=late)
    assert not result_accounts(race).exists()
    assert store_result(race=race, actor=actor, account=late, time_ticks=5).roster_id is None
