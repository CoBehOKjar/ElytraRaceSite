import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connections
from django.test import Client
from django.urls import reverse
from django_q.brokers import get_broker
from django_q.models import OrmQ

from accounts.models import Notification
from core.models import AuditLog
from seasons.models import Race
from seasons.services import auto_start_race, change_event_status
from tests.factories import make_race, make_season, make_user

pytestmark = pytest.mark.django_db


def test_auto_start_forms_and_queue(client: Client) -> None:
    client.force_login(make_user(role="organizer", timezone="Asia/Tokyo"))
    season = make_season(status="running")
    create = reverse("staff:race_create", args=[season.pk])
    data = {"name": "Sprint", "starts_at": "2027-07-01T14:30:15", "laps": 4}
    assert 'name="auto_start"' in client.get(create).text
    for invalid in ("1969-12-30T23:59", "9999-12-31T23:59"):
        response = client.post(
            create, {**data, "zone": "America/New_York", "starts_at": invalid, "auto_start": "on"}
        )
        assert "starts_at" in response.context["form"].errors
    assert not OrmQ.objects.exists()
    assert client.post(create, {**data, "auto_start": "on"}).status_code == 302
    race = Race.objects.get()
    edit = reverse("staff:race_edit", args=[season.pk, race.pk])
    assert race.auto_start and 'id="id_auto_start" checked' in client.get(edit).text
    task = OrmQ.objects.get()
    assert task.func() == "seasons.services.auto_start_race"
    assert task.task["args"] == (race.pk, race.starts_at)
    assert task.lock == datetime(2027, 7, 1, 5, 30, 15, tzinfo=UTC)
    with patch("django_q.brokers.orm.timezone.now", return_value=task.lock):
        assert get_broker().queue_size() == 1
    later = {**data, "starts_at": "2027-07-02T14:30:15", "auto_start": "on"}
    assert client.post(edit, later).status_code == 302
    assert client.post(edit, later).status_code == 302
    assert OrmQ.objects.count() == 2
    with patch("seasons.services.now_ts", return_value=race.starts_at + 86400):
        assert not auto_start_race(*task.task["args"])
        assert client.post(edit, data).status_code == 302
        race.refresh_from_db()
        assert not race.auto_start
        assert not auto_start_race(*task.task["args"])
    assert not AuditLog.objects.filter(action="status_change").exists()


@pytest.mark.parametrize("status", ["building", "registration"])
def test_start_once_at_scheduled_second(client: Client, status: str) -> None:
    race = make_race(make_season(status="running"), status=status, auto_start=True, starts_at=100)
    with patch("seasons.services.now_ts", return_value=99):
        assert not auto_start_race(race.pk, 100)
    with patch("seasons.services.now_ts", return_value=100):
        assert auto_start_race(race.pk, 100)
        assert not auto_start_race(race.pk, 100)
    race.refresh_from_db()
    assert race.status == "running" and not race.auto_start
    log = AuditLog.objects.get()
    assert log.action == "status_change" and log.actor_user_id is None
    assert log.before["status"] == status and log.before["auto_start"]
    assert log.after["status"] == "running" and not log.after["auto_start"]
    assert not Notification.objects.exists()
    client.force_login(make_user(role="admin"))
    assert "Автостарт" in client.get(reverse("staff:moderation")).text


@pytest.mark.parametrize(
    ("season_data", "race_data"),
    [
        ({"status": "soon"}, {}),
        ({"status": "finished"}, {}),
        ({"archived_at": 1}, {}),
        ({}, {"archived_at": 1}),
        ({}, {"status": "running"}),
        ({}, {"status": "finished"}),
        ({}, {"auto_start": False}),
        ({}, {"starts_at": 200}),
    ],
)
def test_skip_changed_race(season_data: dict, race_data: dict) -> None:
    season = make_season(**{"status": "running", **season_data})
    race = make_race(season, **{"starts_at": 100, "auto_start": True, **race_data})
    assert not auto_start_race(race.pk, 100)
    assert not AuditLog.objects.exists()


def test_missed_start_when_season_opens() -> None:
    season = make_season()
    old = make_race(season, starts_at=100, auto_start=True)
    current = make_race(season, starts_at=200, auto_start=True)
    make_race(season, starts_at=400, auto_start=True)
    with patch("seasons.services.now_ts", return_value=300):
        assert not auto_start_race(current.pk, 200)
        change_event_status(
            actor=make_user(role="organizer"), season_id=season.pk, status="running"
        )
        assert not auto_start_race(old.pk, 100)
        assert OrmQ.objects.get().task["args"] == (current.pk, 200)
        assert auto_start_race(current.pk, 200)


def test_failed_audit_rolls_back_start() -> None:
    race = make_race(make_season(status="running"), starts_at=100, auto_start=True)
    with (
        patch("seasons.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        auto_start_race(race.pk, 100)
    race.refresh_from_db()
    assert race.auto_start and race.status == "building"


def test_concurrent_auto_start(tmp_path: Path) -> None:
    # Отдельная база сохраняет защиту журнала от удаления при очистке тестов.
    subprocess.run(  # noqa: S603
        [
            sys.executable,
            "manage.py",
            "shell",
            "-c",
            "from tests.test_auto_start import concurrent_start; concurrent_start()",
        ],
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.test_settings",
            "DATA_DIR": str(tmp_path),
        },
        check=True,
        timeout=40,
    )


def concurrent_start() -> None:
    call_command("migrate", interactive=False, verbosity=0)
    race = make_race(make_season(status="running"), starts_at=100, auto_start=True)
    barrier = Barrier(2, timeout=10)

    def start(_: int) -> bool:
        try:
            barrier.wait()
            return auto_start_race(race.pk, 100)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(start, range(2))) == [False, True]
    assert AuditLog.objects.count() == 1
    assert not Notification.objects.exists()
