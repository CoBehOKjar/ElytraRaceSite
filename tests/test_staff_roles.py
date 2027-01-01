import json
from unittest.mock import patch

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import User
from accounts.services import change_user_role
from core.models import AuditLog
from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(client: Client) -> User:
    actor = make_user(role=User.Role.ADMIN)
    client.force_login(actor)
    return actor


def change_url(user: User) -> str:
    return reverse("staff:change_role", args=[user.pk])


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer"])
def test_only_admin_can_search_or_assign(client: Client, role: str | None) -> None:
    target = make_user(display_name="Pilot")
    if role:
        client.force_login(make_user(role=role))
    for url, data in [
        (reverse("staff:search_users"), {"query": "Pilot"}),
        (change_url(target), {"role": "admin"}),
    ]:
        response = client.post(url, data, headers={"HX-Request": "true"})
        assert response.status_code == (403 if role else 302)
        assert b"Pilot" not in response.content
    target.refresh_from_db()
    assert target.role == "player"
    assert not AuditLog.objects.exists()


def test_search_users(client: Client, admin: User) -> None:
    target = make_user(display_name="<Пилот>")
    duplicate = make_user(display_name="<Пилот>")
    hidden = make_user(display_name="<Пилот>", is_anonymized=True)
    make_account(user=target, nickname="SkyHunter")
    SocialAccount.objects.create(user=target, provider="discord", uid="12345")
    url = reverse("staff:search_users")
    assert url in client.get(reverse("staff:access")).content.decode()
    for query in ("  ИЛО ", "YhuN", "12345"):
        response = client.post(url, {"query": query})
        assert response.status_code == 200
        html = response.content.decode()
        assert "&lt;Пилот&gt;" in html and "<Пилот>" not in html
        assert "SkyHunter" in html and "12345" in html
        assert change_url(target) in html and change_url(hidden) not in html
        assert (change_url(duplicate) in html) == (query == "  ИЛО ")
    for query in ("1234", "   ", target.username):
        assert not client.post(url, {"query": query}).context["results"]


def test_search_limit(client: Client, admin: User) -> None:
    url = reverse("staff:search_users")
    for _ in range(10):
        assert client.post(url, {"query": "Sky"}).status_code == 200
    assert client.post(url, {"query": "Sky"}).status_code == 429


@pytest.mark.parametrize("role", User.Role.values)
def test_role_and_audit(client: Client, admin: User, role: str) -> None:
    old = "admin" if role != "admin" else "player"
    target = make_user(role=old)
    response = client.post(change_url(target), {"role": role}, follow=True)
    assert response.status_code == 200
    target.refresh_from_db()
    assert target.role == role
    assert f"назначена роль «{target.get_role_display()}»" in response.content.decode()
    log = AuditLog.objects.get()
    assert log.actor_user == admin
    assert (log.action, log.object_type, log.object_id) == ("role_change", "user", target.pk)
    assert log.before == {"role": old}
    assert log.after == {"role": role}


def test_self_demotion_requires_another_admin(client: Client, admin: User) -> None:
    make_user(role="admin", is_anonymized=True)
    url = change_url(admin)
    response = client.post(url, {"role": "helper"}, follow=True)
    assert "Сначала назначьте другого админа" in response.content.decode()
    admin.refresh_from_db()
    assert admin.role == "admin"
    assert not AuditLog.objects.exists()

    make_user(role="admin")
    assert client.post(url, {"role": "helper"}).url == reverse("home")
    assert client.get(reverse("staff:access")).status_code == 403
    assert AuditLog.objects.get().after == {"role": "helper"}
    with pytest.raises(PermissionDenied):
        change_user_role(actor=admin, user_id=admin.pk, role="admin")


def test_invalid_target_or_role(client: Client, admin: User) -> None:
    target = make_user()
    hidden = make_user(is_anonymized=True)
    for user, role in [(target, "unknown"), (target, "player"), (hidden, "admin")]:
        client.post(change_url(user), {"role": role})
        user.refresh_from_db()
        assert user.role == "player"
    assert not AuditLog.objects.exists()


def test_role_change_requires_post_and_csrf(admin: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)
    target = make_user()
    assert client.get(change_url(target)).status_code == 405
    assert client.post(change_url(target), {"role": "admin"}).status_code == 403
    assert not AuditLog.objects.exists()


def test_audit_failure_rolls_back_role(admin: User) -> None:
    target = make_user()
    with (
        patch("core.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        change_user_role(actor=admin, user_id=target.pk, role="admin")
    target.refresh_from_db()
    assert target.role == "player"


@pytest.mark.parametrize("role", User.Role.values)
def test_current_role_selected(client: Client, admin: User, role: str) -> None:
    player = make_user(display_name="Pilot", role=role)
    response = client.post(reverse("staff:search_users"), {"query": "Pilot"})
    html = response.content.decode()
    assert f"<td>№{player.pk}" in html
    assert f"<span>{player.get_role_display()}</span>" in html
    assert f'name="role" value="{role}" aria-pressed="true"' in html
    assert html.count('type="submit" name="role"') == 4
    assert html.count('aria-pressed="true"') == 1
    assert f"<small>{player.get_role_display()}</small>" not in html


@pytest.mark.parametrize("avatar", [True, False])
@pytest.mark.parametrize("linked", [True, False])
def test_role_images(client: Client, admin: User, avatar: bool, linked: bool) -> None:
    url = "https://cdn.discordapp.com/avatars/123/avatar.png"
    player = make_user(display_name="Pilot", avatar_url=url if avatar else None)
    if linked:
        make_account(user=player)
    skin = reverse("staff:player_skin", args=[player.pk])
    html = client.post(reverse("staff:search_users"), {"query": "Pilot"}).content.decode()
    identity = html.split("<tbody>")[1].split("</tbody>")[0]
    assert (url in identity) == avatar
    assert (skin in identity) == linked
    assert identity.count('class="role-identity"') == 1 + linked
    if avatar and linked:
        assert identity.index(url) < identity.index(skin)


def test_staff_skin_uses_target_and_requires_admin(client: Client, admin: User) -> None:
    make_account(user=admin)
    player = make_user()
    account = make_account(user=player)
    url = reverse("staff:player_skin", args=[player.pk])
    texture = "https://textures.minecraft.net/texture/" + "a" * 64
    with patch("accounts.mojang.skin_url", return_value=texture) as skin:
        assert client.get(url).url == texture
        hidden = make_user(is_anonymized=True)
        assert client.get(reverse("staff:player_skin", args=[hidden.pk])).status_code == 404
        client.force_login(make_user(role="organizer"))
        assert client.get(url).status_code == 403
        skin.assert_called_once_with(account.uuid)


def test_search_by_site_number(client: Client, admin: User) -> None:
    target = make_user(display_name="Pilot")
    other = make_user(display_name=f"Player{target.pk}")
    discord = make_user()
    SocialAccount.objects.create(user=discord, provider="discord", uid=str(target.pk))
    hidden = make_user(is_anonymized=True)
    url = reverse("staff:search_users")
    for query in (f"№{target.pk}", f" № {target.pk} "):
        assert client.post(url, {"query": query}).context["results"] == [target]
    matches = client.post(url, {"query": str(target.pk)}).context["results"]
    assert set(matches) == {target, other, discord}
    assert not client.post(url, {"query": f"№{hidden.pk}"}).context["results"]
    assert not client.post(url, {"query": "№" + "9" * 100}).context["results"]


def test_registered_users_list(client: Client, admin: User) -> None:
    target = make_user(
        display_name="<Ястреб>", role="helper", avatar_url="https://example.org/secret"
    )
    make_user(display_name="Орёл")
    make_user(display_name="HiddenPilot", is_anonymized=True)
    make_account(user=target, nickname="PrivateSkin")
    SocialAccount.objects.create(user=target, provider="discord", uid="9081726354")
    url = reverse("staff:access")
    response = client.get(url)
    assert "no-store" in response["Cache-Control"]
    listing = response.text.split('<div class="registered-users"', 1)[1].split("</table>", 1)[0]
    assert 'hx-history="false"' in listing
    assert listing.count('scope="col"') == 4
    assert listing.count('name="role"') == 12
    assert "UUID Minecraft" in response.text
    assert "Зарегистрированные пользователи (3)" in listing
    assert "Орёл" in listing and "&lt;Ястреб&gt;" in listing
    assert "Помощник" in listing and f"№{target.pk}" in listing
    assert target.avatar_url in listing and "PrivateSkin" in listing
    skin = reverse("staff:player_skin", args=[target.pk])
    assert skin in listing
    assert target.minecraft_account.uuid in listing and "9081726354" in listing
    for private in (target.username, "HiddenPilot"):
        assert private not in listing

    User.objects.filter(pk=admin.pk).update(role="organizer")
    denied = client.get(url, HTTP_HX_REQUEST="true")
    assert denied.status_code == 403 and "Ястреб" not in denied.text
    assert client.get(skin).status_code == 403
    client.logout()
    assert client.get(url).status_code == 302


def test_table_filters_discord_handle_and_uuid(client: Client, admin: User) -> None:
    player = make_user(display_name="Орёл")
    other = make_user(display_name="OtherPlayer")
    account = make_account(user=player, nickname="SkyHunter", uuid="abcdef01" * 4)
    SocialAccount.objects.create(
        user=player,
        provider="discord",
        uid="9081726354",
        extra_data={"username": "<sky.pilot>", "email": "secret@example.org"},
    )
    for query in ("SKY.PIL", "орёл", account.uuid.upper(), "abcdef01-abcd-ef01-abcd-ef01abcdef01"):
        response = client.post(reverse("staff:search_users"), {"query": query})
        assert response.context["registered_users"] == [player]
        table = response.text.split("<tbody>")[1].split("</tbody>")[0]
        assert change_url(other) not in table and "OtherPlayer" not in table
        assert "&lt;sky.pilot&gt;" in table and "Орёл" not in table
        assert "secret@example.org" not in response.text
        assert table.count('title="Копировать"') == 4
    empty = client.post(reverse("staff:search_users"), {"query": "no-match"})
    assert change_url(player) not in empty.text and empty.context["registered_users"] == []
    reset = client.post(reverse("staff:search_users"), {"query": " "})
    assert change_url(player) in reset.text and change_url(other) in reset.text


def test_role_selection_updates_only_selected_user(client: Client, admin: User) -> None:
    target = make_user()
    response = client.post(change_url(target), {"role": "helper"}, HTTP_HX_REQUEST="true")
    target.refresh_from_db()
    assert target.role == "helper"
    assert json.loads(response["HX-Trigger"])["eventStatuses"]["statuses"] == {
        f"role-{target.pk}": ["helper", target.get_role_display()]
    }
    assert "no-store" in response["Cache-Control"]
    assert AuditLog.objects.get().after == {"role": "helper"}
    denied = client.post(change_url(admin), {"role": "player"}, HTTP_HX_REQUEST="true")
    assert "HX-Trigger" not in denied and "Сначала назначьте другого админа" in denied.text
    make_user(role="admin")
    assert client.post(change_url(admin), {"role": "player"}, HTTP_HX_REQUEST="true")[
        "HX-Redirect"
    ] == reverse("home")
