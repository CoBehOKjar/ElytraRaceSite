from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from core.models import AuditLog
from seasons.models import Race, Season
from tests.factories import make_season, make_user

pytestmark = pytest.mark.django_db
DATA = {"name": "Alpine", "starts_at": "2027-01-02T13:15", "laps": 5}


@pytest.fixture
def season(client: Client, settings, tmp_path: Path) -> Season:
    settings.MEDIA_ROOT = tmp_path
    client.force_login(make_user(role="organizer"))
    return make_season()


def upload(fmt: str = "PNG") -> SimpleUploadedFile:
    stream = BytesIO()
    Image.new("RGB", (2000, 1000), "teal").save(stream, fmt)
    return SimpleUploadedFile(f"track.{fmt.lower()}", stream.getvalue())


def create(client: Client, season: Season, fmt: str = "PNG") -> Race:
    url = reverse("staff:race_create", args=[season.pk])
    page = client.get(url)
    assert 'enctype="multipart/form-data"' in page.text and not page.context["form"].is_bound
    assert client.post(url, {**DATA, "track_image": upload(fmt)}).status_code == 302
    return Race.objects.get()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_track_public_pages(client: Client, season: Season, fmt: str) -> None:
    race = create(client, season, fmt)
    assert AuditLog.objects.get().after["track_image"] == race.track_image.name
    client.logout()
    url = reverse("track_image", args=[race.pk])
    for page in [
        reverse("season_detail", args=[season.pk]),
        reverse("race_detail", args=[season.pk, race.pk]),
    ]:
        html = client.get(page).text
        assert f'src="{url}"' in html
        assert html.index('class="track-image"') < html.index('class="race-details"')
    response = client.get(url)
    assert response["Content-Type"] == "image/webp"
    with Image.open(BytesIO(b"".join(response.streaming_content))) as result:
        assert result.format == "WEBP" and result.size == (1920, 960)
    Race.objects.update(archived_at=1)
    assert client.get(url).status_code == 404
    Race.objects.update(archived_at=None)
    Season.objects.update(archived_at=1)
    assert client.get(url).status_code == 404


def test_replace_and_remove_track(
    client: Client, season: Season, django_capture_on_commit_callbacks
) -> None:
    race = create(client, season)
    url = reverse("staff:race_edit", args=[season.pk, race.pk])
    old = Path(race.track_image.path)
    assert "Удалить изображение трассы" in client.get(url).text
    assert client.post(url, DATA).status_code == 302
    assert AuditLog.objects.count() == 1 and old.exists()
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url, {**DATA, "track_image": upload()}).status_code == 302
        assert old.exists()
    race.refresh_from_db()
    new = Path(race.track_image.path)
    assert new.exists() and not old.exists()
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url, {**DATA, "remove_image": "on"}).status_code == 302
    assert not new.exists() and not Race.objects.get().track_image
    assert AuditLog.objects.latest("pk").after["track_image"] == ""
    assert client.get(reverse("track_image", args=[race.pk])).status_code == 404
    assert 'class="track-image"' not in client.get(reverse("season_detail", args=[season.pk])).text


def test_invalid_track(client: Client, season: Season) -> None:
    race = create(client, season)
    url = reverse("staff:race_edit", args=[season.pk, race.pk])
    large = BytesIO()
    Image.new("1", (6000, 4001)).save(large, "PNG")
    for file in [
        SimpleUploadedFile("bad.png", b"<svg/>", content_type="image/png"),
        SimpleUploadedFile("large.png", large.getvalue()),
        upload("GIF"),
        SimpleUploadedFile("big.jpg", b"x" * (10 * 1024 * 1024 + 1)),
    ]:
        response = client.post(url, {**DATA, "track_image": file})
        assert "track_image" in response.context["form"].errors
    assert Race.objects.get().track_image == race.track_image
    assert AuditLog.objects.count() == 1


def test_rollback_track(client: Client, season: Season, tmp_path: Path) -> None:
    race = create(client, season)
    url = reverse("staff:race_edit", args=[season.pk, race.pk])
    with (
        patch("seasons.services.record_audit", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(url, {**DATA, "track_image": upload()})
    assert list(tmp_path.rglob("*.webp")) == [Path(race.track_image.path)]
    assert Race.objects.get().track_image == race.track_image


@pytest.fixture
def public_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "seasons.track_download.socket.getaddrinfo",
        lambda host, *args, **kwargs: [
            (
                None,
                None,
                None,
                None,
                ("93.184.216.34" if host == "images.example.org" else "127.0.0.1", 0),
            )
        ],
    )


@pytest.mark.usefixtures("public_host")
def test_image_link_and_redirect(client: Client, season: Season) -> None:
    page = reverse("staff:race_create", args=[season.pk])
    assert 'name="track_url"' in client.get(page).text
    link = "https://images.example.org/photo?id=42"
    with patch(
        "httpx.HTTPTransport.handle_request",
        side_effect=[
            httpx.Response(302, headers={"Location": "/photo.png"}),
            httpx.Response(200, stream=httpx.ByteStream(upload().read())),
        ],
    ) as send:
        assert client.post(page, {**DATA, "track_url": link}).status_code == 302
    assert send.call_count == 2
    request = send.call_args.args[0]
    assert str(request.url) == "https://93.184.216.34/photo.png"
    assert request.headers["host"] == "images.example.org"
    assert request.extensions["sni_hostname"] == "images.example.org"
    race = Race.objects.get()
    assert Path(race.track_image.path).exists()
    assert link not in str(AuditLog.objects.get().after)


@pytest.mark.usefixtures("public_host")
@pytest.mark.parametrize(
    "link",
    [
        "https://localhost/a.jpg",
        "http://127.0.0.1/a.png",
        "ftp://images.example.org/a",
        "https://images.example.org:8080/a",
        "https://user:pass@images.example.org/a",
    ],
)
def test_disallowed_track_link(client: Client, season: Season, link: str) -> None:
    with patch("httpx.HTTPTransport.handle_request") as send:
        response = client.post(
            reverse("staff:race_create", args=[season.pk]), {**DATA, "track_url": link}
        )
    assert "track_url" in response.context["form"].errors
    send.assert_not_called()
    assert not Race.objects.exists()


@pytest.mark.usefixtures("public_host")
@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(302, headers={"Location": "http://localhost/photo.png"}),
        httpx.Response(404),
        httpx.ReadTimeout("timeout"),
        httpx.Response(200, stream=httpx.ByteStream(b"not an image")),
        httpx.Response(200, stream=httpx.ByteStream(b"x" * 1025)),
    ],
)
def test_failed_download_preserves_track(
    client: Client, season: Season, reply: httpx.Response | Exception
) -> None:
    race = create(client, season)
    url = reverse("staff:race_edit", args=[season.pk, race.pk])
    with (
        patch("httpx.HTTPTransport.handle_request", side_effect=[reply]) as send,
        patch("seasons.track_download.MAX_IMAGE_BYTES", 1024),
    ):
        response = client.post(url, {**DATA, "track_url": "https://images.example.org/a"})
    assert response.context["form"].errors
    assert send.call_count == 1
    assert Race.objects.get().track_image == race.track_image
    assert AuditLog.objects.count() == 1


def test_conflicting_track_inputs(client: Client, season: Season) -> None:
    url = reverse("staff:race_create", args=[season.pk])
    with patch("seasons.services.download_track_image") as download:
        for extra in [{"track_image": upload()}, {"remove_image": "on"}]:
            response = client.post(
                url, {**DATA, **extra, "track_url": "https://images.example.org/a"}
            )
            assert response.context["form"].errors
        download.assert_not_called()
    assert not Race.objects.exists()
