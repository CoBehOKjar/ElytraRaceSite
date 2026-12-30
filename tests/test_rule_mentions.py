import base64
import json
import re
from unittest.mock import patch

import httpx
import pytest
from allauth.socialaccount.models import SocialAccount
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, User
from core.models import RulesVersion
from core.templatetags.rules_markup import rules_markdown
from tests.factories import make_user

pytestmark = pytest.mark.django_db

UUID = "069a79f444e94726a5befca90e38aaf5"
DASHED = "069A79F4-44E9-4726-A5BE-FCA90E38AAF5"
AVATAR = "https://cdn.discordapp.com/avatars/123/abc.png?size=128"
SKIN = "https://textures.minecraft.net/texture/" + "a" * 64
LOOKUP = re.compile(r'hx-get="(/rules/minecraft/[^"]+)"')


def test_discord_profile_in_all_views(client: Client) -> None:
    player = make_user(display_name='<Pilot & "Sky">', avatar_url=AVATAR, username="service_user")
    account = SocialAccount.objects.create(
        user=player,
        provider="discord",
        uid="3456789",
        extra_data={
            "username": "007",
            "email": "secret@example.org",
            "global_name": "PrivateField",
        },
    )
    marker = f"@{{{player.pk}}}"
    body = f"**{marker}** #NightOwl"
    client.force_login(make_user(role="organizer"))
    preview = client.post(reverse("rules_edit"), {"body": body, "preview": "", "base_version": "0"})
    version = RulesVersion.objects.create(body=body)
    client.logout()
    for response in (preview, client.get(reverse("rules")), client.get(reverse("rules_history"))):
        assert "no-store" in response["Cache-Control"]
        assert 'data-discord="007"' in response.text
        assert AVATAR in response.text and "&lt;Pilot &amp; &quot;Sky&quot;&gt;" in response.text
        assert "@&lt;Pilot" not in response.text
        assert LOOKUP.search(response.text)
        for hidden in ["secret@example.org", "service_user", "PrivateField", "3456789"]:
            assert hidden not in response.text
    account.extra_data = {"username": "new.name_1"}
    account.save()
    assert 'data-discord="new.name_1"' in client.get(reverse("rules")).text
    User.objects.filter(pk=player.pk).update(is_anonymized=True)
    for route in ["rules", "rules_history"]:
        page = client.get(reverse(route)).text
        assert "Анонимный игрок" in page
        assert "new.name_1" not in page and AVATAR not in page and "data-discord" not in page
    assert RulesVersion.objects.get(pk=version.pk).body == body


def test_invalid_profile_fields_and_literals() -> None:
    player = make_user(
        display_name="<svg onload=alert(1)>",
        avatar_url='https://cdn.discordapp.com/avatars/123/x.png" onerror="x',
    )
    SocialAccount.objects.create(
        user=player,
        provider="discord",
        uid="123",
        extra_data={"username": 'bad" autofocus onfocus="x'},
    )
    marker = f"@{{{player.pk}}}"
    html = rules_markdown(f"{marker} <script>alert(1)</script> [{marker}](https://example.org)")
    assert "&lt;svg" in html and "&lt;script&gt;" in html
    assert "<svg" not in html and "<script>" not in html
    assert "data-discord" not in html and "onerror" not in html and "autofocus" not in html
    assert f">{marker}</a>" in html


def test_minecraft_markup() -> None:
    text = rf"""# Title
#One #two_2 **#{UUID}** ||#{DASHED}||
`#code` \#literal abc#Notch https://a.org/#Notch [#Link](https://example.test)
#Ник #abcdefghijklmnopq #bad-name #{UUID}0 #{UUID[:-1]} #{DASHED}x
"""
    links = LOOKUP.findall(rules_markdown(text))
    assert len(links) == 4 and links[2] == links[3]


@pytest.mark.parametrize("value", ["Notch", UUID, DASHED])
def test_mojang_mention_without_registration(client: Client, value: str) -> None:
    with patch("accounts.mojang._public_profile") as fetch:
        (url,) = LOOKUP.findall(rules_markdown("#" + value))
        fetch.assert_not_called()
        assert client.get(url.replace("/minecraft/", "/minecraft/x")).status_code == 204
        assert client.post(url).status_code == 405
        fetch.assert_not_called()
        textures = {"textures": {"SKIN": {"url": SKIN}}}
        fetch.return_value = {
            "id": UUID,
            "name": "Notch",
            "properties": [
                {
                    "name": "textures",
                    "value": base64.b64encode(json.dumps(textures).encode()).decode(),
                }
            ],
        }
        for _ in range(2):
            response = client.get(url)
            assert response.status_code == 200
            assert 'class="mc-head mc-head--small"' in response.text and "Notch" in response.text
            assert SKIN in response.text and UUID not in response.text
        assert fetch.call_count == (2 if value == "Notch" else 1)
    assert not MinecraftAccount.objects.exists()


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(404),
        httpx.Response(302, headers={"Location": "http://127.0.0.1/"}),
        httpx.Response(200, content=b" " * 65537),
        httpx.Response(200, json={"id": UUID, "name": "<img src=x>"}),
        httpx.Response(200, json={"id": UUID, "name": "Other"}),
    ],
)
def test_unresolved_minecraft_stays_literal(client: Client, failure: httpx.Response) -> None:
    (url,) = LOOKUP.findall(rules_markdown("#Notch"))
    with (
        patch(
            "core.http.socket.getaddrinfo",
            return_value=[(None, None, None, None, ("93.184.216.34", 0))],
        ),
        patch("httpx.HTTPTransport.handle_request", return_value=failure) as send,
    ):
        for _ in range(2):
            assert client.get(url).status_code == 204
        assert send.call_count == 1


def test_history_preserves_inline_code_and_whitespace(client: Client) -> None:
    player = make_user(display_name="Echo")
    marker = f"@{{{player.pk}}}"
    RulesVersion.objects.create(body=f"Before {marker} after `#Example` `{marker}` \\#Text #Notch.")
    html = client.get(reverse("rules_history")).text
    assert "Before <bdi" in html and f"</bdi> after `#Example` `{marker}`" in html
    assert html.count('hx-trigger="intersect once"') == 1
    assert "#Notch</span>." in html


@pytest.mark.parametrize("username", [None, 42, False, ["Secret"], {"secret": "value"}])
def test_non_string_discord_username_is_not_copied(username: object) -> None:
    player = make_user(display_name="Pilot")
    SocialAccount.objects.create(
        user=player, provider="discord", uid="555", extra_data={"username": username}
    )
    assert "data-discord" not in rules_markdown(f"@{{{player.pk}}}")
