import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from accounts.mojang import Profile
from accounts.services import anonymize_player
from core.models import AuditLog
from scores.models import RaceReplay
from scores.replay import telemetry
from scores.replay.services import import_replay
from seasons.models import Race
from tests.factories import make_account, make_race, make_season, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def race(settings: Any, tmp_path: Path, client: Client) -> Race:
    settings.MEDIA_ROOT = tmp_path
    call_command("createcachetable", verbosity=0)
    client.force_login(make_user(role="organizer"))
    make_account(nickname="Pilot")
    return make_race(make_season())


def upload(client: Client, race: Race, *chunks: str) -> Any:
    files = [SimpleUploadedFile(f"{i}.txt", text.encode()) for i, text in enumerate(chunks)]
    return client.post(
        reverse("staff:race_result", args=[race.season_id, race.pk]),
        {"upload_replay": "1", "recordings": files},
    )


def data_url(replay: RaceReplay) -> str:
    return reverse("replay_data", args=[replay.race_id, replay.pk])


def download(replay: RaceReplay, part: str) -> str:
    return reverse(
        "staff:replay_csv", args=[replay.race.season_id, replay.race_id, replay.pk, part]
    )


def test_merge(client: Client, race: Race) -> None:
    def lookup(actor: Any, nick: str) -> Profile:
        if nick == "Unknown":
            raise ValidationError("missing")
        assert nick == "New"
        return Profile("a" * 32, nick)

    with patch("scores.replay.services.lookup_minecraft", side_effect=lookup):
        response = upload(
            client,
            race,
            "2|0|1|0|Empty|10\n1|1|2|3|Unknown|9\n1 |0|2|-1|Pilot|12\n2|1|0|0|Pilot|12",
            "1|5|6|7|New|10\n1|10|4|1|pilot|12\n2|0|1|1|pilot|12",
            "1|20|1|-4|Pilot|12",
        )
    assert response.status_code == 302
    page = client.get(response.url).content.decode()
    assert "Empty, Unknown" in page
    replay = race.replays.get(published=True)
    for part, expected in (
        ("positions", b"5|6|7|1|10\n12.5|2|-2|0|12\n"),
        ("events", b"1|1|1|0|12\n"),
    ):
        result = client.get(download(replay, part))
        assert b"".join(result.streaming_content) == expected
    assert client.get(download(replay, "mapping")).content.endswith(b"a" * 32 + b"|1\n")
    raw = b"".join(Client().get(data_url(replay)).streaming_content)
    assert b"a" * 32 not in raw
    payload = json.loads(raw)
    assert payload["positions"] == [[5, 6, 7, 1, 10], [12.5, 2, -2, 0, 12]]
    assert payload["events"] == [[1, 1, 1, 0, 12]]
    assert [p["name"] for p in payload["players"]] == ["Pilot", "New"]


def test_versions(client: Client, race: Race) -> None:
    upload(client, race, "1|1|2|3|Pilot|1")
    first = race.replays.get()
    upload(client, race, "1|4|5|6|Pilot|2")
    second = race.replays.get(published=True)
    assert second != first
    guest = Client()
    assert guest.get(data_url(first)).status_code == 404
    assert json.loads(b"".join(guest.get(data_url(second)).streaming_content))["events"] == []
    url = reverse("staff:select_replay", args=[race.season_id, race.pk, first.pk])
    assert client.get(url).status_code == 405
    client.force_login(make_user(role="helper"))
    assert client.post(url).status_code == 403
    assert upload(client, race, "1|1|1|1|Pilot|1").status_code == 403
    for part in ("events", "positions", "mapping"):
        assert client.get(download(first, part)).status_code == 403
        assert guest.get(download(first, part)).status_code == 302
    client.force_login(make_user(role="admin"))
    other = make_race(race.season)
    assert (
        client.post(
            reverse("staff:select_replay", args=[race.season_id, other.pk, first.pk])
        ).status_code
        == 404
    )
    assert client.post(url).status_code == 302
    assert guest.get(data_url(second)).status_code == 404
    assert AuditLog.objects.filter(action="replay_upload").count() == 2
    assert AuditLog.objects.get(action="replay_publish").after["replay_id"] == first.pk
    for route in ["race_detail", "archive_race"]:
        if route == "archive_race":
            race.archived_at = 123
            race.save()
        page = guest.get(reverse(route, args=[race.season_id, race.pk]))
        assert data_url(first).encode() in page.content
        assert guest.get(data_url(first)).status_code == 200


def test_anonymous(client: Client, race: Race) -> None:
    user = make_user()
    account = make_account(nickname="Hidden", user=user)
    upload(client, race, "1|1|2|3|Hidden|1")
    replay = race.replays.get()
    assert client.get(download(replay, "mapping")).content == f"{account.uuid}|0\n".encode()
    anonymize_player(user)
    assert client.get(download(replay, "mapping")).content == b"|0\n"
    body = b"".join(Client().get(data_url(replay)).streaming_content)
    assert b"Hidden" not in body and not json.loads(body)["players"][0]["head"]


@pytest.mark.parametrize(
    "text", ["", "1|NaN|2|3|Pilot|1", "2|1|1|1|Pilot|1", "2|3|0|1|Pilot|2", "1|4|5|6|Pilot|-1"]
)
def test_failed_upload(client: Client, race: Race, text: str) -> None:
    upload(client, race, "1|0|0|0|Pilot|0")
    assert upload(client, race, text).context["replay_errors"]
    assert race.replays.get().published


def test_rollback(race: Race, tmp_path: Path) -> None:
    actor = make_user(role="admin")
    with (
        patch("scores.replay.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        import_replay(
            actor=actor, race=race, files=[SimpleUploadedFile("a.txt", b"1|0|0|0|Pilot|0")]
        )
    assert not race.replays.exists()
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_replay_size_limit() -> None:
    a = SimpleUploadedFile("a.txt", b"1|0|0|0|Pilot|0")
    b = SimpleUploadedFile("b.txt", b"1|1|1|1|Pilot|1")
    a.size = 100 * 1024 * 1024 - b.size
    with telemetry.parse_recording([a, b]) as data:
        assert data.names == ["Pilot"]
    a.size += 1
    with pytest.raises(ValidationError, match="100"), telemetry.parse_recording([a, b]):
        pass


def test_replay_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert telemetry.MAX_ROWS == 1_500_000
    monkeypatch.setattr(telemetry, "MAX_ROWS", 2)
    a = SimpleUploadedFile("a.txt", b"1|0|0|0|Pilot|0\n\n")
    b = SimpleUploadedFile("b.txt", b"1|1|1|1|Pilot|1")
    with telemetry.parse_recording([a, b]) as data:
        assert data.names == ["Pilot"]
    with pytest.raises(ValidationError, match="2"), telemetry.parse_recording([a, b, b]):
        pass


def test_replay_player_limit() -> None:
    rows = "".join(f"1|0|0|0|Pilot{i}|1\n" for i in range(100))
    a = SimpleUploadedFile("a.txt", rows.encode())
    b = SimpleUploadedFile("b.txt", b"1|0|0|0|pilot99|2")
    with telemetry.parse_recording([a, b]) as data:
        assert len(data.names) == 100
    c = SimpleUploadedFile("c.txt", b"1|0|0|0|Pilot100|3")
    with pytest.raises(ValidationError, match="100"), telemetry.parse_recording([a, b, c]):
        pass


def merged_events(*chunks: str) -> list[str]:
    files = [SimpleUploadedFile(f"{i}.txt", chunk.encode()) for i, chunk in enumerate(chunks)]
    with telemetry.parse_recording(files) as data:
        data.write_csv(data.names)
        return data.events.read().decode().splitlines()


def test_replay_drift_boundaries() -> None:
    first = "1|0|0|0|Pilot|0\n2|1|0|0|Pilot|50\n2|0|1|0|Pilot|150"
    second = "2|1|0|0|pilot|60\n2|0|1|0|pilot|161"
    events = merged_events(first, second)
    assert sum(int(row.split("|")[0]) for row in events) == 1
    assert sum(int(row.split("|")[1]) for row in events) == 2


def test_replay_keeps_local_repeats_and_distinct_events() -> None:
    first = "1|0|0|0|Pilot|0\n2|1|0|0|Pilot|52\n2|1|0|0|Pilot|50"
    second = "1|0|0|0|Other|0\n2|1|0|0|Other|51\n2|0|1|0|Pilot|53"
    assert merged_events(first, second) == [
        "1|0|0|0|50",
        "1|0|0|1|51",
        "1|0|0|0|52",
        "0|1|0|0|53",
    ]


def test_replay_drift_per_flag(client: Client, race: Race) -> None:
    make_account(nickname="Other")
    upload(
        client,
        race,
        "1|1|2|3|Pilot|1075\n2|1|0|1|Pilot|1075\n1|4|5|6|Other|1183\n2|0|0|1|Other|1183",
        "2|0|0|1|Pilot|1073\n2|0|0|1|Other|1181",
    )
    replay = race.replays.get()
    payload = json.loads(b"".join(Client().get(data_url(replay)).streaming_content))
    assert payload["events"] == [[0, 0, 1, 0, 1073], [1, 0, 0, 0, 1075], [0, 0, 1, 1, 1181]]
    assert payload["positions"] == [[1, 2, 3, 0, 1075], [4, 5, 6, 1, 1183]]


def test_replay_drift_window_does_not_slide() -> None:
    assert merged_events(
        "1|0|0|0|Pilot|0\n2|0|1|0|Pilot|100",
        "2|0|1|0|Pilot|109",
        "2|0|1|0|Pilot|110\n2|0|1|0|Pilot|118",
    ) == ["0|1|0|0|100", "0|1|0|0|118"]


def test_replay_drift_one_match_per_file() -> None:
    assert merged_events(
        "1|0|0|0|Pilot|0\n2|1|0|0|Pilot|100",
        "2|1|0|0|Pilot|101\n2|1|0|0|Pilot|102",
    ) == ["1|0|0|0|100", "1|0|0|0|102"]


def test_replay_drift_repeated_pairs() -> None:
    assert merged_events(
        "1|0|0|0|Pilot|0\n2|1|0|0|Pilot|100\n2|1|0|0|Pilot|105",
        "2|1|0|0|Pilot|106\n2|1|0|0|Pilot|112",
    ) == ["1|0|0|0|100", "1|0|0|0|105"]
