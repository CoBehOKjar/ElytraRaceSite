import base64
import json
import re
from unittest.mock import patch

import httpx
import pytest
from django.test import Client
from django.urls import reverse

from accounts import mojang
from accounts.services import anonymize_player
from scores.services import store_result
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

UUID = "a" * 32
SKIN = "https://textures.minecraft.net/texture/" + "b" * 64
HEAD = re.compile(r"url\('(/minecraft/heads/[^']+)'\)")


@pytest.fixture(autouse=True)
def public_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "core.http.socket.getaddrinfo",
        lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))],
    )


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
        "httpx.HTTPTransport.handle_request",
        return_value=skin_response(SKIN.replace("https:", "http:")),
    ) as get:
        assert client.get(url).url == SKIN
        assert client.get(url).url == SKIN
        get.assert_called_once()
        request = get.call_args.args[0]
        assert str(request.url) == f"https://93.184.216.34/session/minecraft/profile/{UUID}"
        assert (
            request.headers["host"]
            == request.extensions["sni_hostname"]
            == "sessionserver.mojang.com"
        )
        assert request.extensions["timeout"]["read"] == 5.0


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
        httpx.Response(302, headers={"Location": "https://other.example/"}),
        httpx.Response(200, content=b" " * 65537 + skin_response(SKIN).content),
        httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")),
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
    with patch("httpx.HTTPTransport.handle_request", side_effect=[failure]) as get:
        for _ in range(2):
            assert client.get(reverse("minecraft_skin")).status_code == 204
        assert get.call_count == 1


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fe80::1"])
def test_skin_rejects_nonpublic_addresses(ip: str) -> None:
    with (
        patch("core.http.socket.getaddrinfo", return_value=[(None, None, None, None, (ip, 0))]),
        patch("httpx.HTTPTransport.handle_request") as send,
    ):
        assert mojang.skin_url(UUID) is None
        send.assert_not_called()


def test_roster_and_results_share_heads_without_exposing_uuid(client: Client) -> None:
    season = make_season()
    season.points_rules.create(place=1, points=25)
    race = make_race(season)
    team = make_team(season)
    pilot = make_account(nickname="Pilot")
    reserve = make_account(nickname="Reserve")
    make_membership(team, account=pilot)
    make_membership(team, account=reserve, game_role="pit_stopper")
    make_membership(team, user=make_user())
    actor = make_user(role="organizer")
    store_result(race=race, account=pilot, actor=actor, time_ticks=20)
    outside = make_account(nickname="GuestPilot")
    store_result(race=race, account=outside, actor=actor, time_ticks=30)
    season_url = reverse("season_detail", args=[season.pk])
    race_url = reverse("race_detail", args=[season.pk, race.pk])
    with patch("accounts.mojang.skin_url", return_value=SKIN) as skin:
        page = client.get(season_url)
        for url, key, expected in [
            (season_url, "teams_version", [pilot, reserve]),
            (season_url, "standings_version", [pilot, outside]),
            (race_url, "results_version", [pilot, outside]),
        ]:
            fragment = client.get(url, {key: "old"}, HTTP_HX_REQUEST="true")
            heads = HEAD.findall(fragment.text)
            assert len(heads) == 2
            assert all(head in page.text for head in heads)
            if key == "teams_version":
                assert fragment.text.count('class="mc-head mc-head--small"') == 3
            assert (
                client.get(url, {key: fragment.context[key]}, HTTP_HX_REQUEST="true").status_code
                == 204
            )
            skin.assert_not_called()
            for head, account in zip(heads, expected, strict=True):
                assert account.uuid not in page.text and account.uuid not in fragment.text
                assert client.get(head).url == SKIN
                skin.assert_called_once_with(account.uuid)
                skin.reset_mock()
        assert client.get(heads[0].replace("/heads/", "/heads/x")).status_code == 204
        assert client.post(heads[0]).status_code == 405
        season.archived_at = 100
        season.save()
        assert client.get(heads[0]).status_code == 204
        skin.assert_not_called()


def test_staff_heads_require_role_and_stop_after_anonymization(client: Client) -> None:
    actor = make_user(role="helper")
    player = make_user()
    pilot = make_account(user=player, nickname="Pilot")
    race = make_race(make_season())
    store_result(race=race, account=pilot, actor=make_user(role="organizer"), time_ticks=20)
    url = reverse("race_detail", args=[race.season_id, race.pk])
    audit = reverse("staff:moderation")
    (public_head,) = HEAD.findall(client.get(url).text)
    client.force_login(actor)
    (staff_head,) = HEAD.findall(client.get(audit).text)
    assert public_head != staff_head
    with patch("accounts.mojang.skin_url", return_value=SKIN) as skin:
        response = client.get(staff_head)
        assert response.url == SKIN and "no-store" in response["Cache-Control"]
        skin.assert_called_once_with(pilot.uuid)
        skin.reset_mock()
        assert Client().get(staff_head).status_code == 204
        client.force_login(player)
        assert client.get(staff_head).status_code == 204
        client.force_login(actor)
        anonymize_player(player)
        for head in (staff_head, public_head):
            assert client.get(head).status_code == 204
        for path in (url, audit, reverse("season_detail", args=[race.season_id])):
            html = client.get(path).text
            assert "Анонимный игрок" in html and "Pilot" not in html
            assert not HEAD.findall(html)
        skin.assert_not_called()
