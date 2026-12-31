import base64
import json
from io import BytesIO

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from core.models import AuditLog
from scores.replay.track import prepare_track
from tests.factories import make_account, make_race, make_season, make_user


def example() -> str:
    png = BytesIO()
    Image.new("RGB", (200, 100)).save(png, "PNG")
    encoded = base64.b64encode(png.getvalue()).decode()
    return f"""<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     xmlns:xlink="http://www.w3.org/1999/xlink"
     width="165mm" height="207mm" viewBox="0 0 165 207">
     <defs><filter id="f"><feColorMatrix
       values="1 0 0 0 0 0 1 0 0 0 0 0 1 0 0 0 0 0 1 0"/></filter></defs>
     <image width="100" height="50" x="10" y="5" xlink:href="data:image/png;base64,{encoded}"
       style="filter:url(#f)" />
     <g transform="translate(10 5)">
       <path d="M1 1L4 5" style="stroke:#ffffff;fill:none"/>
       <g id="anchor" inkscape:label="-8451 50034" transform="matrix(2,0,0,1,-1,0)">
         <rect x="10" y="-25" width="1" height="10" transform="scale(1,-1)"/>
         <rect x="11" y="-25" width="1" height="10" transform="scale(1,-1)"/>
       </g>
     </g>
    </svg>"""


def svg(text: str) -> SimpleUploadedFile:
    return SimpleUploadedFile("map.svg", text.encode(), "image/svg+xml")


def test_only_map_geometry_is_preserved() -> None:
    text = (
        example()
        .replace("</svg>", "<script>hidden</script></svg>")
        .replace("<rect ", '<rect onclick="hidden" style="fill:url(https://hidden)" ')
    )
    result = json.load(prepare_track(svg(text)))
    assert result["width"] == 200 and result["height"] == 100
    assert -8451 - result["left"] == 42
    assert 50034 - result["top"] == 40
    output = base64.b64decode(result["image"].split(",")[1])
    assert b"hidden" not in output and b"script" not in output and b"onclick" not in output
    assert b"feColorMatrix" in output and b"<path" in output and output.count(b"<rect") == 2


@pytest.mark.parametrize(
    ("old", "bad"),
    [
        ('id="anchor"', 'id="other"'),
        ("-8451 50034", "missing"),
        ("data:image/png;base64,", "https://example.org/"),
        ("<svg", '<!DOCTYPE svg [<!ENTITY x "test">]><svg'),
        ("scale(1,-1)", "scale(0,0,0)"),
        ('width="100"', 'width="0"'),
        ('x="10" y="-25"', 'x="800" y="-25"'),
        ("</svg>", ""),
    ],
)
def test_bad_map(old: str, bad: str) -> None:
    with pytest.raises(ValidationError):
        prepare_track(svg(example().replace(old, bad)))


@pytest.mark.django_db
@pytest.mark.parametrize("map_first", [True, False])
def test_map_shared_by_race(client: Client, settings, tmp_path, map_first: bool) -> None:
    settings.MEDIA_ROOT = tmp_path
    client.force_login(make_user(role="organizer"))
    race = make_race(make_season())
    make_account(nickname="Pilot")
    url = reverse("staff:race_result", args=[race.season_id, race.pk])

    def submit() -> int:
        return client.post(
            url,
            {
                "upload_replay": "1",
                "recordings": SimpleUploadedFile("a.txt", b"1|-8451|10|50034|Pilot|0"),
            },
        ).status_code

    def send_map(text: str) -> int:
        return client.post(url, {"upload_track": "1", "track": svg(text)}).status_code

    guest = Client()

    def public_data(pk: int) -> dict:
        response = guest.get(reverse("replay_data", args=[race.pk, pk]))
        return json.loads(b"".join(response.streaming_content))

    if map_first:
        assert send_map(example()) == 302
        assert not race.replays.exists()
    assert submit() == 302
    replay = race.replays.get()
    if not map_first:
        assert "track" not in public_data(replay.pk)
        assert send_map(example()) == 302
    assert send_map("<svg/>") == 200
    assert race.replays.get().published
    original = public_data(replay.pk)
    assert original["track"]["width"] == 200
    assert submit() == 302
    second = race.replays.get(published=True)
    assert second.pk != replay.pk
    assert public_data(second.pk)["track"] == original["track"]
    assert send_map(example().replace("-8451", "-8441")) == 302
    assert AuditLog.objects.filter(action="replay_track_upload", object_id=race.pk).count() == 2
    assert race.replays.count() == 2
    updated = public_data(second.pk)
    assert updated["track"]["left"] == original["track"]["left"] + 10
    assert updated["positions"] == original["positions"]
    data = reverse("replay_data", args=[race.pk, replay.pk])
    assert guest.get(data).status_code == 404
    assert (
        client.post(
            reverse("staff:select_replay", args=[race.season_id, race.pk, replay.pk])
        ).status_code
        == 302
    )
    assert public_data(replay.pk)["track"] == updated["track"]
    race.refresh_from_db()
    race.archived_at = 100
    race.save()
    assert json.loads(b"".join(guest.get(data).streaming_content))["track"]["height"] == 100
    assert send_map(example()) == 404


@pytest.mark.django_db
def test_map_upload_requires_organizer_and_matching_season(
    client: Client, settings, tmp_path
) -> None:
    settings.MEDIA_ROOT = tmp_path
    race = make_race(make_season())
    url = reverse("staff:race_result", args=[race.season_id, race.pk])
    client.force_login(make_user(role="helper"))
    assert client.post(url, {"upload_track": "1", "track": svg(example())}).status_code == 403
    client.force_login(make_user(role="admin"))
    wrong = reverse("staff:race_result", args=[make_season().pk, race.pk])
    assert client.post(wrong, {"upload_track": "1", "track": svg(example())}).status_code == 404
    assert client.post(url, {"upload_track": "1"}).context["track_errors"]
    race.refresh_from_db()
    assert not race.replay_track
