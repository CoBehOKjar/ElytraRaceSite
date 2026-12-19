import base64
import json
from unittest.mock import patch

import httpx
import pytest
from django.test import Client
from django.urls import reverse

from accounts import mojang
from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db

UUID = "a" * 32
SKIN = "https://textures.minecraft.net/texture/" + "b" * 64


def skin_response(url: str) -> httpx.Response:
    raw = json.dumps({"textures": {"SKIN": {"url": url}}}).encode()
    prop = {"name": "textures", "value": base64.b64encode(raw).decode()}
    return httpx.Response(
        200,
        json={"id": UUID, "properties": [prop]},
        request=httpx.Request("GET", "https://example.org"),
    )


def test_skin_on_linked_profile(client: Client) -> None:
    player = make_user()
    make_account(user=player, uuid=UUID, nickname="SkyPilot")
    client.force_login(player)
    html = client.get(reverse("profile")).content.decode().split("<main")[1]
    assert html.index('class="mc-head"') < html.index("SkyPilot")
    url = reverse("minecraft_skin")
    assert url in html and UUID not in html
    with patch(
        "accounts.mojang.httpx.get", return_value=skin_response(SKIN.replace("https:", "http:"))
    ) as get:
        assert client.get(url).url == SKIN
        assert client.get(url).url == SKIN
        get.assert_called_once_with(
            f"https://sessionserver.mojang.com/session/minecraft/profile/{UUID}", timeout=5.0
        )


def test_skin_preview_is_private_and_not_a_link_token(client: Client) -> None:
    player = make_user()
    client.force_login(player)
    with patch("accounts.mojang.by_nickname", return_value=mojang.Profile(UUID, "SkyPilot")):
        result = client.post(reverse("search_minecraft"), {"nickname": "SkyPilot"})
    preview = result.context["preview"]
    url = f"{reverse('minecraft_skin')}?preview={preview}"
    html = result.content.decode()
    assert url in html and html.index(url) < html.index("SkyPilot")
    assert result.context["token"] not in url
    client.post(reverse("link_minecraft"), {"token": preview})
    player.refresh_from_db()
    assert not hasattr(player, "minecraft_account")
    with patch("accounts.mojang.skin_url", return_value=SKIN) as skin:
        assert client.get(url).url == SKIN
        client.force_login(make_user())
        assert client.get(url).status_code == 204
        assert client.get(reverse("minecraft_skin")).status_code == 204
        skin.assert_called_once_with(UUID)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("offline"),
        skin_response("https://textures.minecraft.net.example.org/texture/" + "a" * 64),
        httpx.Response(
            200, json={"id": UUID, "properties": []}, request=httpx.Request("GET", SKIN)
        ),
        httpx.Response(503, request=httpx.Request("GET", SKIN)),
    ],
)
def test_missing_skin_keeps_placeholder(client: Client, failure: object) -> None:
    player = make_user()
    make_account(user=player, uuid=UUID)
    client.force_login(player)
    with patch("accounts.mojang.httpx.get", side_effect=[failure]) as get:
        for _ in range(2):
            assert client.get(reverse("minecraft_skin")).status_code == 204
        assert get.call_count == 1
