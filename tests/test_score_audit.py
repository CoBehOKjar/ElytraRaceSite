import pytest
from django.test import Client
from django.urls import reverse

from core.models import ApiKey, AuditLog
from core.time import now_ts
from scores.services import store_result_by_uuid
from seasons.models import Race
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_manual_history_from_result_form_to_moderation(client: Client) -> None:
    organizer = make_user(role="organizer", display_name="Referee")
    client.force_login(organizer)
    season = make_season()
    season.points_rules.create(place=1, points=25)
    race = make_race(season, status=Race.Status.FINISHED)
    account = make_account(nickname="Pilot")
    make_membership(make_team(season), account=account)
    url = reverse("staff:race_result", args=[season.pk, race.pk])
    for change in (
        {"time_ticks": "1:02:051"},
        {"time_ticks": "59s"},
        {"penalty_ticks": "250ms"},
        {"time_ticks": "58s"},
        {"penalty_ticks": "0s"},
    ):
        assert client.post(url, {"account": account.pk, **change}).status_code == 302

    result = race.scores.get()
    history = list(AuditLog.objects.order_by("pk"))
    assert len(history) == 5
    previous = None
    for log, (time, penalty) in zip(
        history, [(1242, 0), (1180, 0), (1180, 5), (1160, 5), (1160, 0)], strict=True
    ):
        assert log.actor_user == organizer and log.actor_api_key is None
        assert log.object_type == "score_entry" and log.object_id == result.pk
        assert log.action == "score_change"
        assert log.before == previous
        assert log.after == {
            "account_id": account.pk,
            "race_id": race.pk,
            "roster_id": result.roster_id,
            "time_ticks": time,
            "penalty_ticks": penalty,
            "place": 1,
            "points": 25,
            "source": "manual",
        }
        previous = log.after

    client.force_login(make_user(role="helper"))
    response = client.get(
        reverse("staff:moderation"),
        {
            "action": "score_change",
            "object_type": "score_entry",
            "object_id": result.pk,
            "actor": organizer.pk,
        },
    )
    assert list(response.context["page"]) == history[::-1]
    assert response.text.count("Изменение счёта") >= 5
    assert f"Результат | №{result.pk}" in response.text
    assert "Referee" in response.text
    assert "<bdi>Pilot</bdi>" in response.text
    assert "<pre>—</pre>" in response.text
    assert "Время гонки · 01:02:100" in response.text
    assert "Штраф · 00:00:250" in response.text
    assert "Место · 1" in response.text and "Очки · 25" in response.text
    assert "Источник результата · Вручную" in response.text
    assert f"Гонка №{race.pk}" in response.text
    assert "time_ticks" not in response.text and "penalty_ticks" not in response.text


def test_penalty_records_both_affected_players(client: Client) -> None:
    organizer = make_user(role="organizer")
    client.force_login(organizer)
    race = make_race(make_season(), status=Race.Status.FINISHED)
    race.season.points_rules.create(place=1, points=10)
    team = make_team(race.season)
    first, second = make_account(), make_account()
    for player in (first, second):
        make_membership(team, account=player)
    url = reverse("staff:race_result", args=[race.season_id, race.pk])
    for player, time in ((first, "20s"), (second, "21s")):
        assert client.post(url, {"account": player.pk, "time_ticks": time}).status_code == 302

    referee = make_user(role="admin")
    client.force_login(referee)
    assert client.post(url, {"account": first.pk, "penalty_ticks": "2s"}).status_code == 302
    response = client.get(reverse("staff:moderation"), {"actor": referee.pk})
    logs = {row.after["account_id"]: row for row in response.context["page"]}
    assert set(logs) == {first.pk, second.pk}
    assert (logs[first.pk].before["points"], logs[first.pk].after["points"]) == (10, 0)
    assert (logs[second.pk].before["place"], logs[second.pk].after["place"]) == (2, 1)
    assert logs[second.pk].after["points"] == 10
    assert logs[second.pk].after["penalty_ticks"] == 0


def test_api_author_filter_and_current_player_name(client: Client) -> None:
    client.force_login(make_user(role="helper"))
    race = make_race(make_season(), status=Race.Status.RUNNING, starts_at=now_ts())
    account = make_account(nickname="OldNickname")
    key = ApiKey.objects.create(
        name="<Server>",
        prefix="private-prefix",
        key_hash="private-hash",
        can_read=False,
        can_write_scores=True,
    )
    entry = store_result_by_uuid(race=race, uuid=account.uuid, actor=key, time_ticks=40)
    store_result_by_uuid(race=race, uuid=account.uuid, actor=key, time_ticks=30)
    key.revoked_at = now_ts()
    key.save()
    account.nickname = "NewNickname"
    account.save()
    url = reverse("staff:moderation")
    assert "Автор неизвестен" not in client.get(url).text
    unknown = AuditLog.objects.create(action="create", object_type="season")
    response = client.get(url, {"actor": f"key:{key.pk}", "action": "score_change"})
    newest, initial = response.context["page"]
    assert newest.object_id == initial.object_id == entry.pk
    assert newest.actor_api_key == initial.actor_api_key == key
    assert initial.before is None and newest.before == initial.after
    assert newest.after["time_ticks"] == 30
    assert "Источник результата · Через API" in response.text
    assert "Место · 999+" in response.text and "Очки · 0" in response.text
    assert "Время гонки · 00:02:000" in response.text
    assert "Время гонки · 00:01:500" in response.text
    assert response.text.count(f"API-ключ \u2068&lt;Server&gt;\u2069 | №{key.pk}") == 3
    assert "<Server>" not in response.text
    assert key.prefix not in response.text and key.key_hash not in response.text
    assert "NewNickname" in response.text and "OldNickname" not in response.text
    assert list(client.get(url, {"actor": "unknown"}).context["page"]) == [unknown]
    account.uuid = account.nickname = None
    account.save()
    html = client.get(url).text
    assert "NewNickname" not in html and "Анонимный игрок" in html
