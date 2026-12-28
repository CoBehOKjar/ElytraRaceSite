import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, connections
from django.http import HttpResponse
from django.test import Client

from accounts.models import MinecraftAccount
from core.models import ApiKey, AuditLog, IdempotencyKey
from core.services import create_api_key
from core.time import now_ts
from scores.models import ScoreEntry
from scores.services import store_result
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

UUID = "1234567890abcdef1234567890abcdef"


def issue(*, write: bool = True) -> tuple[ApiKey, Client]:
    call_command("createcachetable", verbosity=0)
    key, secret = create_api_key(
        actor=make_user(role="organizer"), name="Bot", can_read=not write, can_write_scores=write
    )
    return key, Client(enforce_csrf_checks=True, HTTP_AUTHORIZATION=f"Bearer {secret}")


@pytest.fixture
def race() -> Race:
    return setup_race()


def setup_race() -> Race:
    season = make_season()
    season.points_rules.create(place=1, points=25)
    make_membership(make_team(season), account=make_account(uuid=UUID))
    return make_race(season, starts_at=now_ts() - 60, status="running")


def test_write_requires_score_permission(client: Client, race: Race) -> None:
    _, reader = issue(write=False)
    assert submit(client, race).status_code == 401
    assert submit(reader, race).status_code == 403
    assert not ScoreEntry.objects.exists()
    assert not IdempotencyKey.objects.exists()


def test_replacement_retains_manual_penalty_and_audits_changes(race: Race) -> None:
    key, writer = issue()
    race.status = "finished"
    race.finished_at = now_ts()
    race.save()
    original = store_result(
        race=race,
        actor=make_user(role="organizer"),
        account=MinecraftAccount.objects.get(uuid=UUID),
        time_ticks=80,
        penalty_ticks=7,
    )
    race.status = "running"
    race.finished_at = None
    race.save()
    response = submit(writer, race, ticks=10)
    assert response.json()["penalty_ticks"] == 7
    assert race.scores.get().pk == original.pk
    log = AuditLog.objects.get(actor_api_key=key, action="score_change")
    assert log.before["time_ticks"] == 80
    assert log.after["time_ticks"] == 10
    assert log.after["penalty_ticks"] == 7


def submit(
    client: Client, race: Race, *, ticks: int = 0, uuid: str = UUID, key: str = "first"
) -> HttpResponse:
    return client.post(
        f"/api/v1/races/{race.pk}/results",
        {"uuid": uuid, "time_ticks": ticks},
        content_type="application/json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def test_concurrent_retries_write_once(tmp_path: Path) -> None:
    # Журнал нельзя очищать через flush, поэтому реальные коммиты делаем в отдельной БД.
    subprocess.run(  # noqa: S603
        [
            sys.executable,
            "manage.py",
            "shell",
            "-c",
            "from tests.test_api_write import concurrent_retries; concurrent_retries()",
        ],
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.test_settings",
            "DATA_DIR": str(tmp_path),
            "DJANGO_ALLOWED_HOSTS": "testserver",
        },
        check=True,
        timeout=40,
    )


def concurrent_retries() -> None:
    call_command("migrate", interactive=False, verbosity=0)
    race = setup_race()
    key, writer = issue()
    start = Barrier(2, timeout=10)
    unknown = "a" * 32

    def lookup(uuid: str) -> None:
        assert not connection.in_atomic_block
        start.wait()

    def send() -> HttpResponse:
        try:
            return submit(Client(**writer.defaults), race, uuid=unknown)
        finally:
            connections.close_all()

    with patch("accounts.mojang.by_uuid", side_effect=lookup), ThreadPoolExecutor(2) as pool:
        first, second = [pool.submit(send) for _ in range(2)]
        one, two = first.result(), second.result()
    assert one.status_code == two.status_code == 200
    assert one.content == two.content
    assert race.scores.count() == 1
    assert IdempotencyKey.objects.count() == 1
    assert AuditLog.objects.filter(actor_api_key=key).count() == 1


def test_replay_conflict_and_replacement(race: Race) -> None:
    actor, client = issue()
    first = submit(client, race)
    assert first.status_code == 200
    assert first.json() == {
        "uuid": UUID,
        "time_ticks": 0,
        "penalty_ticks": 0,
        "place": 1,
        "points": 25,
    }
    saved = IdempotencyKey.objects.get()
    assert UUID not in saved.response_body
    assert UUID not in saved.request_hash
    assert submit(client, race, ticks=2).status_code == 409
    assert submit(client, race, uuid="b" * 32).status_code == 409
    future = make_race(race.season, starts_at=now_ts() + 600)
    assert submit(client, future).status_code == 409
    assert submit(client, race, key="second", ticks=10).status_code == 200
    race.status = "finished"
    race.save()
    with patch("api.services.lookup_result_profile") as lookup:
        replay = client.post(
            f"/api/v1/races/{race.pk}/results",
            '{"time_ticks":0,"uuid":"12345678-90AB-CDEF-1234-567890ABCDEF"}',
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY="first",
        )
        assert replay.status_code == 200 and replay.content == first.content
        lookup.assert_not_called()
    assert race.scores.get().time_ticks == 10
    assert AuditLog.objects.filter(actor_api_key=actor).count() == 2
    assert IdempotencyKey.objects.count() == 2
    assert submit(client, future).status_code == 409
    _, other = issue()
    assert submit(other, future).status_code == 200


def test_only_current_or_next_visible_race(race: Race) -> None:
    _, client = issue()
    future = make_race(race.season, starts_at=now_ts() + 600)
    later = make_race(race.season, starts_at=now_ts() + 700)
    hidden = make_race(race.season, archived_at=1)
    with patch("accounts.mojang.by_uuid") as lookup:
        assert submit(client, hidden).status_code == 404
        assert submit(client, make_race(make_season(archived_at=1))).status_code == 404
        assert submit(client, future).status_code == 409
        race.status = "finished"
        race.save()
        assert submit(client, race).status_code == 409
        assert submit(client, later).status_code == 409
        lookup.assert_not_called()
    assert not IdempotencyKey.objects.exists()
    assert submit(client, future).status_code == 200


def test_invalid_requests_do_not_consume_key(race: Race) -> None:
    _, client = issue()
    url = f"/api/v1/races/{race.pk}/results"
    valid = {"uuid": UUID, "time_ticks": 1}
    for body in [
        {},
        [],
        {"uuid": UUID},
        {"time_ticks": 1},
        {**valid, "uuid": "bad"},
        {**valid, "uuid": 10**31},
        *({**valid, "time_ticks": t} for t in [-1, True, 1.0, "1", None, 2**63]),
        *({**valid, field: 1} for field in ["place", "points", "penalty_ticks"]),
    ]:
        response = client.post(url, body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="a")
        assert response.status_code == 400
    assert client.post(url, valid, content_type="application/json").status_code == 400
    assert submit(client, race, key="  ").status_code == 400
    assert not IdempotencyKey.objects.exists()
    assert not race.scores.exists()
    assert submit(client, race, key="a").status_code == 200


def test_failed_response_storage_rolls_back_score_and_audit(race: Race) -> None:
    actor, client = issue()
    with (
        patch.object(IdempotencyKey.objects, "create", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        submit(client, race)
    assert not race.scores.exists() and not race.roster.exists()
    assert not AuditLog.objects.filter(actor_api_key=actor).exists()
    assert submit(client, race).status_code == 200
