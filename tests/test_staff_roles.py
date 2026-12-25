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
