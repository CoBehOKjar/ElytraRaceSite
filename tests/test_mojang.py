from collections.abc import Iterator
from unittest.mock import Mock, patch

import httpx
import pytest
from django.core.cache import cache

from accounts.mojang import LookupFailure, Profile, by_nickname, by_uuid

pytestmark = pytest.mark.django_db

UUID = "069a79f444e94726a5befca90e38aaf5"
DASHED = "069A79F4-44E9-4726-A5BE-FCA90E38AAF5"
PROFILE = Profile(UUID, "Notch")


@pytest.fixture
def get() -> Iterator[Mock]:
    with patch("accounts.mojang.httpx.get") as request:
        request.return_value = httpx.Response(200, json={"id": UUID, "name": "Notch"})
        yield request


def test_name_lookup_preserves_case_and_uses_shared_cache(get: Mock) -> None:
    assert by_nickname(" notch ") == PROFILE
    get.assert_called_once_with(
        "https://api.minecraftservices.com/minecraft/profile/lookup/name/notch", timeout=5.0
    )
    assert cache.get("mojang:name:notch") == PROFILE
    assert by_nickname("NOTCH") == PROFILE
    assert get.call_count == 1


def test_uuid_lookup_normalizes_input_and_refreshes_after_expiry(get: Mock) -> None:
    get.return_value = httpx.Response(200, json={"id": UUID, "name": "Notch", "properties": []})
    assert by_uuid(DASHED) == PROFILE
    get.assert_called_once_with(
        f"https://sessionserver.mojang.com/session/minecraft/profile/{UUID}", timeout=5.0
    )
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
