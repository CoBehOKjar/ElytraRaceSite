"""Проверки на стыке ролей, публичных страниц, импорта и фоновых задач."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client
from django.urls import reverse
from django_q.models import OrmQ

from accounts import mojang
from accounts.models import Notification, User
from accounts.services import anonymize_player, notify_team_event, send_race_reminders
from core.models import AuditLog
from scores.replay.services import import_replay
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_session_after_role_change_and_logout(client: Client) -> None:
    actor = make_user(role="admin")
    marker = "StageSixPrivatePilot"
    make_user(display_name=marker)
    client.force_login(actor)
    session = client.session.session_key
    access = reverse("staff:access")
    keys = reverse("staff:api_keys")
    season = make_season()
    detail = reverse("season_detail", args=[season.pk])
    control = f'popovertarget="status-season-{season.pk}"'
    listing = client.get(access)
    assert marker in listing.text
    for response in (listing, client.get(keys)):
        assert "no-store" in response["Cache-Control"]
    assert control in client.get(detail).text

    for role in ("organizer", "player"):
        User.objects.filter(pk=actor.pk).update(role=role)
        for url in (access, keys):
            denied = client.get(url)
            assert denied.status_code == 403 and marker not in denied.text
        assert (control in client.get(detail).text) == (role == "organizer")
        assert client.session.session_key == session
    client.logout()
    assert client.get(access).status_code == 302
    client.force_login(make_user())
    assert client.get(access).status_code == 403
    assert control not in client.get(detail).text


def test_replay_access_changes_and_anonymization(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path
    race = make_race(make_season())
    actor = make_user(role="organizer")
    pilot = make_user()
    account = make_account(nickname="SixPilot", user=pilot)
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    args = [race.season_id, race.pk]
    url = reverse("staff:race_result", args=args)
    assert "no-store" in client.get(url)["Cache-Control"]
    for field in ("upload_replay", "upload_track"):
        assert client.post(url, {field: "1"}).status_code == 403
    assert not race.replays.exists()
    for tick in (10, 20):
        recording = SimpleUploadedFile("race.txt", f"1|0|0|0|SixPilot|{tick}".encode())
        import_replay(actor=actor, race=race, files=[recording])
    current, old = race.replays.all()
    switch = reverse("staff:select_replay", args=[*args, old.pk])
    assert client.post(switch).status_code == 403
    mapping = reverse("staff:replay_csv", args=[*args, old.pk, "mapping"])
    response = client.get(mapping)
    assert response.text == f"{account.uuid}|0\n" and "no-store" in response["Cache-Control"]
    User.objects.filter(pk=actor.pk).update(role="helper")
    assert client.get(mapping).status_code == 403
    assert (
        client.post(switch, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value).status_code == 403
    )
    assert race.replays.get(published=True) == current
    assert not AuditLog.objects.filter(action="replay_publish").exists()
    client.logout()
    assert client.get(mapping).status_code == 302
    data = reverse("replay_data", args=[race.pk, current.pk])
    public = client.get(data)
    assert "no-store" in public["Cache-Control"]
    raw = b"".join(public.streaming_content)
    assert account.uuid.encode() not in raw
    head = json.loads(raw)["players"][0]["head"]
    assert head
    with patch("accounts.mojang.skin_url", return_value=None) as skin:
        client.get(head)
        skin.assert_called_once_with(account.uuid)
        anonymize_player(pilot)
        assert client.get(head).status_code == 204
        skin.assert_called_once()
    after = b"".join(client.get(data).streaming_content)
    assert b"SixPilot" not in after and not json.loads(after)["players"][0]["head"]
    client.force_login(make_user(role="admin"))
    assert client.get(mapping).text == "|0\n"


@pytest.mark.parametrize("reason", ["deadline", "size", "redirect", "boundary"])
def test_mention_response_limits(reason: str) -> None:
    name = "SixLimit"
    body = json.dumps({"id": "b" * 32, "name": name}).encode()
    response = httpx.Response(200, content=body)
    if reason == "boundary":
        response = httpx.Response(200, content=body.rjust(65536))
    elif reason == "size":
        response = httpx.Response(200, content=b" " * 65536 + body)
    elif reason == "redirect":
        response = httpx.Response(302, headers={"Location": "https://example.org/"})
    with (
        patch(
            "core.http.socket.getaddrinfo",
            return_value=[(None, None, None, None, ("93.184.216.34", 0))],
        ),
        patch("accounts.mojang.monotonic", side_effect=[0, 6 if reason == "deadline" else 1]),
        patch("httpx.HTTPTransport.handle_request", return_value=response) as send,
    ):
        expected = mojang.Profile("b" * 32, name) if reason == "boundary" else None
        assert mojang.mention_profile(name) == expected
        assert mojang.mention_profile(name) == expected
        send.assert_called_once()
        request = send.call_args.args[0]
        assert request.headers["host"] == "api.minecraftservices.com"
        assert request.extensions["timeout"]["read"] == 5


def test_replay_validation_message_is_escaped_and_private(client: Client) -> None:
    race = make_race(make_season())
    url = reverse("staff:race_result", args=[race.season_id, race.pk])
    client.force_login(make_user(role="organizer"))
    label = "final <Pilot> & Crew.txt"
    response = client.post(
        url,
        {
            "upload_replay": "1",
            "recordings": SimpleUploadedFile(label, b"invalid"),
        },
    )
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert label not in response.text and "final &lt;Pilot&gt; &amp; Crew.txt" in response.text
    assert not race.replays.exists()
    client.logout()
    assert "Crew.txt" not in client.get(reverse("race_detail", args=[race.season_id, race.pk])).text


@pytest.mark.django_db(transaction=True)
def test_parallel_reminders_and_team_notifications() -> None:
    season = make_season(status="running")
    race = make_race(season, starts_at=1800000000)
    player = make_user(notify_channel="dm")
    make_membership(make_team(season), user=player)
    start = Barrier(2, timeout=10)

    def worker(_: int) -> int:
        try:
            start.wait()
            count = send_race_reminders()
            notify_team_event(player, "team:stage-six", "team_added", {"team_name": "Sky"})
            return count
        finally:
            connections.close_all()

    with (
        patch("accounts.services.now_ts", return_value=race.starts_at - 60),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        assert sorted(pool.map(worker, range(2))) == [0, 1]
    events = dict(Notification.objects.values_list("kind", "pk"))
    assert set(events) == {"race_reminder", "team_added"}
    assert Notification.objects.count() == OrmQ.objects.count() == 2
    assert {job.task["args"][0] for job in OrmQ.objects.all()} == set(events.values())
