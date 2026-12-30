import pytest
from django.test import Client
from django.urls import reverse

from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db


def test_guest_redirected_to_login(client: Client) -> None:
    url = reverse("profile")
    assert client.get(url).url == f"{reverse('account_login')}?next={url}"
    assert f'href="{url}"' not in client.get(reverse("home")).content.decode()


def test_profile_shows_only_current_player(client: Client) -> None:
    avatar = "https://cdn.discordapp.com/avatars/123/abc.png"
    player = make_user(display_name="Pilot <Alex>", avatar_url=avatar)
    account = make_account(user=player, nickname="SkyRacer")
    other = make_user(display_name="OtherPlayer")
    make_account(user=other, nickname="OtherNick")
    client.force_login(player)
    url = reverse("profile")
    assert f'href="{url}"' in client.get(reverse("home")).content.decode()
    response = client.get(url, {"user_id": other.pk})
    assert response.status_code == 200
    html = response.content.decode().split("<main")[1]
    assert "Pilot &lt;Alex&gt;" in html
    assert f'src="{avatar}"' in html
    assert "SkyRacer" in html
    assert account.uuid not in html
    assert "OtherNick" not in html and "OtherPlayer" not in html
    assert 'class="verified"' not in html


def test_profile_without_minecraft_account(client: Client) -> None:
    client.force_login(make_user(display_name="Pilot"))
    html = client.get(reverse("profile")).content.decode()
    assert "Аккаунт Minecraft ещё не привязан." in html
    assert 'src="None"' not in html


def test_verified_account_has_accessible_checkmark(client: Client) -> None:
    player = make_user()
    make_account(user=player, nickname="SkyRacer", verified=True)
    client.force_login(player)
    html = client.get(reverse("profile")).content.decode()
    assert 'aria-label="Подтверждён через Microsoft" title="Подтверждён через Microsoft"' in html
    assert html.index('class="verified"') < html.index("SkyRacer")
    assert reverse("verify_minecraft") not in html


def test_profile_preserves_full_names_and_offers_verification(client: Client) -> None:
    player = make_user(display_name='Pilot "A" <Captain>')
    make_account(user=player, nickname="SkyPilot_1234567")
    client.force_login(player)
    html = client.get(reverse("profile")).content.decode().split("<main")[1]
    assert 'title="Pilot &quot;A&quot; &lt;Captain&gt;"' in html
    assert 'title="SkyPilot_1234567"' in html
    assert html.index("SkyPilot_1234567") < html.index(reverse("verify_minecraft"))
    assert "img/logos/microsoft-logo.svg" in html and "Подтвердить владение" in html
    assert html.index("SkyPilot_1234567") < html.index("Сменить аккаунт") < html.index("Отвязать")


def test_header_actions_and_separate_avatar(client: Client) -> None:
    avatar = "https://cdn.discordapp.com/avatars/123/abc.png"
    client.force_login(make_user(avatar_url=avatar))
    header = client.get(reverse("home")).text.split("</header>")[0]
    assert 'class="notification-link btn btn--ghost"' in header
    menus = header.split('<div class="user-menu">')[1:]
    assert len(menus) == 2
    for menu in menus:
        assert menu.index(f'src="{avatar}"') < menu.index('<a class="profile-link btn btn--ghost"')
        assert '<button class="btn btn--ghost" type="submit">' in menu


def test_profile_names_open_escaped_full_text(client: Client) -> None:
    player = make_user(display_name='Пилот <Сокол> "Первый"')
    make_account(user=player, nickname="SkyPilot_1234567", verified=True)
    client.force_login(player)
    html = client.get(reverse("profile")).text
    for target, name in (
        ("discord-full-name", "Пилот &lt;Сокол&gt; &quot;Первый&quot;"),
        ("minecraft-full-name", "SkyPilot_1234567"),
    ):
        assert f'popovertarget="{target}" title="{name}"' in html
        assert html.count(f'id="{target}"') == 1
        assert f'id="{target}" class="profile-name-popup" popover><bdi>{name}</bdi>' in html
    assert "<Сокол>" not in html
