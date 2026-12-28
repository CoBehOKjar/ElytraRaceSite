import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.http import HttpRequest
from django.test import RequestFactory

from accounts import microsoft
from accounts.models import User
from accounts.mojang import Profile

CALLBACK = "https://race.example/profile/minecraft/microsoft/callback/"
UUID = "069a79f444e94726a5befca90e38aaf5"


@pytest.fixture
def player(settings) -> HttpRequest:
    settings.MICROSOFT_CLIENT_ID = "test-client"
    settings.MICROSOFT_CLIENT_SECRET = "test-secret"
    request = RequestFactory().get("/")
    request.session = SessionStore()
    request.user = User(pk=7)
    return request


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> tuple[list[httpx.Request], list[httpx.Response]]:
    sent: list[httpx.Request] = []
    replies = [
        httpx.Response(200, json={"access_token": "ms-token"}),
        httpx.Response(200, json={"Token": "xbox-token"}),
        httpx.Response(
            200, json={"Token": "xsts-token", "DisplayClaims": {"xui": [{"uhs": "42"}]}}
        ),
        httpx.Response(200, json={"access_token": "mc-token"}),
        httpx.Response(200, json={"id": UUID.upper(), "name": "Sky_Racer"}),
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return replies[len(sent) - 1]

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)
    )
    return sent, replies


def begin(player: HttpRequest) -> dict[str, str]:
    url = urlsplit(microsoft.authorization_url(player, CALLBACK))
    assert url.netloc == "login.microsoftonline.com"
    assert url.path == "/consumers/oauth2/v2.0/authorize"
    return {key: values[0] for key, values in parse_qs(url.query).items()}


def test_profile_exchange(player: HttpRequest, api, caplog) -> None:
    sent, _ = api
    query = begin(player)
    assert query["client_id"] == "test-client" and query["response_type"] == "code"
    assert query["scope"] == "XboxLive.signin" and query["redirect_uri"] == CALLBACK
    assert query["prompt"] == "select_account"
    assert "client_secret" not in query and "code_verifier" not in query
    assert query["code_challenge_method"] == "S256"
    profile = microsoft.profile_from_code(player, state=query["state"], code="test-code")
    assert profile == Profile(UUID, "Sky_Racer")
    assert not list(player.session.keys())
    assert [str(r.url) for r in sent] == [
        "https://login.microsoftonline.com/consumers/oauth2/v2.0/token",
        "https://user.auth.xboxlive.com/user/authenticate",
        "https://xsts.auth.xboxlive.com/xsts/authorize",
        "https://api.minecraftservices.com/authentication/login_with_xbox",
        "https://api.minecraftservices.com/minecraft/profile",
    ]
    assert [r.method for r in sent] == ["POST", "POST", "POST", "POST", "GET"]
    form = parse_qs(sent[0].content.decode())
    assert form["code"] == ["test-code"] and form["redirect_uri"] == [CALLBACK]
    assert form["grant_type"] == ["authorization_code"] and form["client_id"] == ["test-client"]
    assert form["client_secret"] == ["test-secret"]
    verifier = form["code_verifier"][0]
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode()).digest()
    assert query["code_challenge"] == base64.urlsafe_b64encode(digest).decode().rstrip("=")
    assert json.loads(sent[1].content)["Properties"]["RpsTicket"] == "d=ms-token"
    assert json.loads(sent[2].content)["Properties"]["UserTokens"] == ["xbox-token"]
    assert json.loads(sent[3].content) == {"identityToken": "XBL3.0 x=42;xsts-token"}
    assert all("authorization" not in request.headers for request in sent[:-1])
    assert sent[-1].headers["authorization"] == "Bearer mc-token"
    for value in (
        verifier,
        "test-code",
        "test-secret",
        "ms-token",
        "xbox-token",
        "xsts-token",
        "mc-token",
    ):
        assert value not in caplog.text
    with pytest.raises(ValidationError) as error:
        microsoft.profile_from_code(player, state=query["state"], code="test-code")
    assert error.value.code == "invalid_state"
    assert len(sent) == 5


@pytest.mark.parametrize(
    ("step", "response", "code", "text"),
    [
        (0, httpx.Response(400, json={"error": "invalid_grant"}), "invalid_code", "устарел"),
        (
            0,
            httpx.Response(401, json={"error": "invalid_client"}),
            "invalid_client",
            "организаторам",
        ),
        (2, httpx.Response(401, json={"XErr": 2148916235}), "xbox_region", "стране"),
        (2, httpx.Response(401, json={"XErr": "2148916233"}), "no_xbox", "профиль Xbox"),
        (2, httpx.Response(401, json={"XErr": 2148916238}), "xbox_family", "семьи"),
        (
            3,
            httpx.Response(403, json={"errorMessage": "Invalid app registration, see secret-data"}),
            "app_registration",
            "Mojang",
        ),
        (4, httpx.Response(404, json={"error": "NOT_FOUND"}), "no_java", "Java Edition"),
        (4, httpx.Response(204), "no_java", "Java Edition"),
        (0, httpx.Response(502, text="secret-data"), "unavailable", "недоступно"),
        (1, httpx.Response(200, json={}), "unavailable", "недоступно"),
        (2, httpx.Response(200, json={"DisplayClaims": {"xui": []}}), "unavailable", "недоступно"),
        (3, httpx.Response(429, json={}), "unavailable", "недоступно"),
        (4, httpx.Response(200, json={"id": "bad", "name": "Alex"}), "unavailable", "недоступно"),
        (4, httpx.Response(200, json={"id": UUID, "name": "<b>"}), "unavailable", "недоступно"),
    ],
)
def test_safe_error(
    player: HttpRequest, api, step: int, response: httpx.Response, code: str, text: str
) -> None:
    sent, replies = api
    replies[step] = response
    state = begin(player)["state"]
    with pytest.raises(ValidationError) as error:
        microsoft.profile_from_code(player, code="secret-data", state=state)
    assert error.value.code == code and text in error.value.message
    assert "secret-data" not in str(error.value)
    assert not list(player.session.keys())
    assert len(sent) == step + 1


def test_invalid_state_never_reaches_microsoft(
    player: HttpRequest, api, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, _ = api
    first = begin(player)
    current = begin(player)
    assert first["code_challenge"] != current["code_challenge"]
    for state in ("", "чужой", first["state"]):
        with pytest.raises(ValidationError):
            microsoft.profile_from_code(player, code="abc", state=state)
    player.user = User(pk=8)
    with pytest.raises(ValidationError):
        microsoft.profile_from_code(player, code="abc", state=current["state"])
    player.user = User(pk=7)
    monkeypatch.setattr(microsoft, "now_ts", lambda: 10**11)
    with pytest.raises(ValidationError):
        microsoft.profile_from_code(player, code="abc", state=current["state"])
    assert not sent


@pytest.mark.parametrize("key", ["MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"])
def test_cancelled_and_unconfigured(player: HttpRequest, api, settings, key: str) -> None:
    state = begin(player)["state"]
    with pytest.raises(ValidationError, match="отменён"):
        microsoft.profile_from_code(player, code="", state=state)
    setattr(settings, key, None)
    with pytest.raises(ValidationError, match="не настроен"):
        begin(player)
    assert not api[0]


def test_timeout(player: HttpRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise httpx.ReadTimeout("sensitive-data")

    monkeypatch.setattr(httpx.Client, "post", timeout)
    state = begin(player)["state"]
    with pytest.raises(ValidationError) as error:
        microsoft.profile_from_code(player, state=state, code="test-code")
    assert error.value.code == "unavailable"
    assert "sensitive-data" not in str(error.value)
    assert not list(player.session.keys())
