from collections.abc import Callable, Iterator
from unittest.mock import Mock, patch

import httpx
import pytest
from django.core.cache import cache

from accounts.mojang import LookupFailure, Profile, by_nickname, by_uuid

pytestmark = pytest.mark.django_db

UUID = "069a79f444e94726a5befca90e38aaf5"
DASHED = "069A79F4-44E9-4726-A5BE-FCA90E38AAF5"
PROFILE = Profile(UUID, "Notch")


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "core.http.socket.getaddrinfo",
        lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))],
    )


@pytest.fixture
def get() -> Iterator[Mock]:
    with patch("httpx.HTTPTransport.handle_request") as request:
        request.return_value = httpx.Response(200, json={"id": UUID, "name": "Notch"})
        yield request


def test_name_lookup_preserves_case_and_uses_shared_cache(get: Mock) -> None:
    assert by_nickname(" notch ") == PROFILE
    get.assert_called_once()
    request = get.call_args.args[0]
    assert (
        request.headers["host"] == request.extensions["sni_hostname"] == "api.minecraftservices.com"
    )
    assert str(request.url) == "https://93.184.216.34/minecraft/profile/lookup/name/notch"
    assert request.extensions["timeout"]["read"] == 5.0
    assert cache.get("mojang:name:notch") == PROFILE
    assert by_nickname("NOTCH") == PROFILE
    assert get.call_count == 1


def test_uuid_lookup_normalizes_input_and_refreshes_after_expiry(get: Mock) -> None:
    get.return_value = httpx.Response(200, json={"id": UUID, "name": "Notch", "properties": []})
    assert by_uuid(DASHED) == PROFILE
    get.assert_called_once()
    request = get.call_args.args[0]
    assert (
        request.headers["host"] == request.extensions["sni_hostname"] == "sessionserver.mojang.com"
    )
    assert str(request.url) == f"https://93.184.216.34/session/minecraft/profile/{UUID}"
    assert request.extensions["timeout"]["read"] == 5.0
    assert by_uuid(UUID) == PROFILE
    assert get.call_count == 1
    cache.touch(f"mojang:uuid:{UUID}", timeout=0)
    get.return_value = httpx.Response(200, json={"id": UUID, "name": "NewName"})
    assert by_uuid(UUID) == Profile(UUID, "NewName")


@pytest.mark.parametrize("value", ["", "../notch", "Not ch", "a" * 17, "Игрок", "foo?x=1"])
def test_invalid_input_never_reaches_mojang(get: Mock, value: str) -> None:
    assert by_nickname(value) == LookupFailure.INVALID
    assert by_uuid(value) == LookupFailure.INVALID
    get.assert_not_called()


@pytest.mark.parametrize("status", [204, 404])
def test_missing_profile(get: Mock, status: int) -> None:
    get.return_value = httpx.Response(status)
    assert by_nickname("Unknown") == LookupFailure.NOT_FOUND
    assert by_uuid(UUID) == LookupFailure.NOT_FOUND


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("offline"),
        httpx.ReadTimeout("timeout"),
        httpx.Response(429),
        httpx.Response(503),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"id": None, "name": "Notch"}),
        httpx.Response(200, json={"id": "bad", "name": "Notch"}),
        httpx.Response(200, json={"id": UUID, "name": 12}),
        httpx.Response(200, json={"id": UUID, "name": "OtherName"}),
    ],
)
def test_failure_does_not_raise_or_poison_cache(get: Mock, failure: object) -> None:
    get.side_effect = [failure, get.return_value]
    assert by_nickname("Notch") == LookupFailure.UNAVAILABLE
    assert by_nickname("Notch") == PROFILE


def test_wrong_uuid_rejected(get: Mock) -> None:
    assert by_uuid("a" * 32) == LookupFailure.UNAVAILABLE


def test_http_client_does_not_log_profile_urls() -> None:
    import logging

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.DEBUG)


@pytest.mark.parametrize("lookup,value", [(by_nickname, "Notch"), (by_uuid, UUID)])
@pytest.mark.parametrize("failure", ["redirect", "size", "timeout", "dns", "encoding", "status"])
def test_profile_limits(
    get: Mock, lookup: Callable[[str], Profile | LookupFailure], value: str, failure: str
) -> None:
    body = get.return_value.content
    if failure == "dns":
        with patch(
            "core.http.socket.getaddrinfo", return_value=[(None, None, None, None, ("fe80::1", 0))]
        ):
            assert lookup(value) == LookupFailure.UNAVAILABLE
            get.assert_not_called()
    else:
        response = {
            "redirect": httpx.Response(302, headers={"Location": "https://example.org/"}),
            "size": httpx.Response(200, content=body.rjust(65537)),
            "timeout": httpx.Response(200, content=body),
            "encoding": httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")
            ),
            "status": httpx.Response(206, content=body),
        }[failure]
        get.return_value = response
        with patch("accounts.mojang.monotonic", side_effect=[0, 5 if failure == "timeout" else 1]):
            assert lookup(value) == LookupFailure.UNAVAILABLE
        get.assert_called_once()
    get.reset_mock()
    get.return_value = httpx.Response(200, content=body.rjust(65536))
    assert lookup(value) == PROFILE
    assert lookup(value) == PROFILE
    get.assert_called_once()
