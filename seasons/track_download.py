"""Загрузка снимка по публичной ссылке без доступа к внутренним адресам."""

from time import monotonic

import httpx
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.translation import gettext as _

from core.http import public_target

MAX_IMAGE_BYTES = 10 * 1024 * 1024


def download_track_image(link: str) -> SimpleUploadedFile:
    deadline = monotonic() + 10
    try:
        url = httpx.URL(link)
        for _attempt in range(4):
            target = public_target(url)
            host = url.raw_host.decode("ascii")
            headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
            if monotonic() >= deadline:
                raise TimeoutError
            # Новый клиент для каждого перехода исключает перенос cookie и повторное
            # использование TLS-соединения с другим доменом на том же IP.
            with (
                httpx.Client(trust_env=False, timeout=4) as client,
                client.stream(
                    "GET",
                    target,
                    headers=headers,
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                if response.has_redirect_location:
                    url = url.join(response.headers["location"])
                    continue
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError
                data = bytearray()
                for chunk in response.iter_raw():
                    if monotonic() >= deadline:
                        raise TimeoutError
                    if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                        raise ValidationError({"track_url": _("The image must be at most 10 MB.")})
                    data.extend(chunk)
                return SimpleUploadedFile("track", bytes(data))
    except httpx.HTTPError, httpx.InvalidURL, ValueError, OSError:
        pass
    raise ValidationError(
        {"track_url": _("Could not download the image. Use a public HTTP or HTTPS link.")}
    )
