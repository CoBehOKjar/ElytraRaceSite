import json
from unittest.mock import patch

import httpx
import pytest
from django.test import override_settings

from accounts.discord import DeliveryResult, send_direct_message

pytestmark = pytest.mark.django_db

CHANNEL = httpx.Response(200, json={"id": "456"})
MESSAGE = httpx.Response(200, json={"id": "789"})


@pytest.fixture
def requests_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[httpx.Request], list[httpx.Response | httpx.HTTPError]]:
    sent: list[httpx.Request] = []
    replies: list[httpx.Response | httpx.HTTPError] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        reply = replies.pop(0)
        if isinstance(reply, httpx.HTTPError):
            raise reply
        return reply

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)
    )
    monkeypatch.setattr("django.conf.settings.DISCORD_BOT_TOKEN", "test-bot")
    return sent, replies


def test_send_dm(requests_sent, caplog) -> None:
    sent, replies = requests_sent
    replies.extend([CHANNEL, MESSAGE])
    text = "Team @everyone"
    assert send_direct_message("123", text) == DeliveryResult.SENT
    assert [str(req.url) for req in sent] == [
        "https://discord.com/api/v10/users/@me/channels",
        "https://discord.com/api/v10/channels/456/messages",
    ]
    assert all(
        req.method == "POST" and req.headers["authorization"] == "Bot test-bot" for req in sent
    )
    assert json.loads(sent[0].content) == {"recipient_id": "123"}
    assert json.loads(sent[1].content) == {
        "embeds": [{"description": text, "color": 0x3AA6C8}],
        "allowed_mentions": {"parse": []},
    }
    assert "test-bot" not in caplog.text


@pytest.mark.parametrize("open_channel", [True, False])
def test_closed_dms(requests_sent, open_channel: bool) -> None:
    sent, replies = requests_sent
    if open_channel:
        replies.append(CHANNEL)
    replies.append(httpx.Response(403, json={"code": 50007}))
    assert send_direct_message("123", "test") == DeliveryResult.UNDELIVERABLE
    assert len(sent) == 1 + open_channel


@pytest.mark.parametrize(
    "error",
    [
        httpx.Response(401, json={"code": 0}),
        httpx.Response(403, json={"code": 50013}),
        httpx.Response(503, text="unavailable"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"id": "../invalid"}),
        httpx.ReadTimeout("timeout"),
    ],
)
def test_failure_without_duplicate_request(requests_sent, error) -> None:
    sent, replies = requests_sent
    replies.extend([CHANNEL, error])
    assert send_direct_message("123", "test") == DeliveryResult.FAILED
    assert len(sent) == 2


def test_rate_limit_retries_only_the_rejected_operation(requests_sent) -> None:
    sent, replies = requests_sent
    replies.extend([CHANNEL, httpx.Response(429, json={"retry_after": 0.25}), MESSAGE])
    with patch("accounts.discord.time.sleep") as sleep:
        assert send_direct_message("123", "test") == DeliveryResult.SENT
    sleep.assert_called_once_with(0.25)
    assert len(sent) == 3 and sent[1].url == sent[2].url


def test_long_limit_pauses_following_requests(requests_sent) -> None:
    sent, replies = requests_sent
    replies.append(httpx.Response(429, headers={"Retry-After": "65"}))
    with patch("accounts.discord.time.sleep") as sleep:
        assert send_direct_message("123", "test") == DeliveryResult.RATE_LIMITED
        assert send_direct_message("123", "test") == DeliveryResult.RATE_LIMITED
    sleep.assert_not_called()
    assert len(sent) == 1


def test_repeated_limit_stops_after_one_retry(requests_sent) -> None:
    sent, replies = requests_sent
    replies.extend([httpx.Response(429, json={"retry_after": 0}), httpx.Response(429, text="")])
    assert send_direct_message("123", "test") == DeliveryResult.RATE_LIMITED
    assert len(sent) == 2


@override_settings(DISCORD_BOT_TOKEN=None)
def test_missing_token() -> None:
    assert send_direct_message("123", "test") == DeliveryResult.FAILED


@pytest.mark.parametrize("global_limit", [False, True])
def test_channel_limit_scope(requests_sent, global_limit: bool) -> None:
    sent, replies = requests_sent
    headers = {"X-RateLimit-Global": "true"} if global_limit else {}
    replies.extend(
        [
            CHANNEL,
            httpx.Response(429, headers=headers, json={"retry_after": 30}),
            httpx.Response(200, json={"id": "999"}),
            MESSAGE,
        ]
    )
    assert send_direct_message("123", "test") == DeliveryResult.RATE_LIMITED
    result = send_direct_message("321", "test")
    if global_limit:
        assert result == DeliveryResult.RATE_LIMITED and len(sent) == 2
    else:
        assert result == DeliveryResult.SENT and len(sent) == 4
