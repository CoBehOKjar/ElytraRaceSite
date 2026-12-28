from hashlib import sha256
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import ApiKey, AuditLog
from core.services import authenticate_api_key, create_api_key, revoke_api_key
from tests.factories import make_user

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["organizer", "admin"])
@pytest.mark.parametrize(("read", "write"), [(True, False), (False, True), (True, True)])
def test_issue_once_and_revoke_another_users_key(
    client: Client, role: str, read: bool, write: bool
) -> None:
    actor = make_user(role=role)
    client.force_login(actor)
    url = reverse("staff:api_keys")
    assert url in client.get(reverse("staff:events")).text
    response = client.post(url, {"name": " <Bot> ", "can_read": read, "can_write_scores": write})
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert 'hx-history="false"' in response.text
    secret = response.context["secret"]
    key = ApiKey.objects.get()
    assert response.text.count(secret) == 1
    assert key.created_by == actor and key.name == "<Bot>"
    assert (key.can_read, key.can_write_scores) == (read, write)
    assert secret.startswith(key.prefix) and 0 < len(key.prefix) < len(secret)
    assert key.key_hash == sha256(secret.encode()).hexdigest()
    assert key.last_used_at is None and key.revoked_at is None
    assert secret not in str(ApiKey.objects.values().get())
    assert secret not in str(dict(client.session))

    client.force_login(make_user(role="organizer"))
    listing = client.get(url)
    assert key.prefix in listing.text and "&lt;Bot&gt;" in listing.text
    assert "no-store" in listing["Cache-Control"]
    revoke = reverse("staff:api_key_revoke", args=[key.pk])
    assert revoke in listing.text
    confirm = client.get(revoke)
    assert "Подтвердить отзыв" in confirm.text
    assert client.post(revoke, {}).status_code == 200
    assert authenticate_api_key(secret) == key
    assert client.post(revoke, {"confirm": "yes"}).url == url
    key.refresh_from_db()
    assert key.revoked_at is not None
    assert authenticate_api_key(secret) is None
    assert client.post(revoke, {"confirm": "yes"}).url == url
    revoked = client.get(url)
    assert revoke not in revoked.text and "Отозван" in revoked.text
    created, removed = AuditLog.objects.order_by("pk")
    assert created.actor_user == actor and created.action == "create"
    assert removed.actor_user != actor and removed.action == "revoke_api_key"
    assert created.object_id == removed.object_id == key.pk
    assert created.after == removed.before
    assert removed.after == {**created.after, "revoked_at": key.revoked_at}

    client.force_login(make_user(role="helper"))
    audit = client.get(reverse("staff:moderation"), {"object_type": "api_key"})
    assert list(audit.context["page"]) == [removed, created]
    assert "Отзыв API-ключа" in audit.text and "&lt;Bot&gt;" in audit.text
    for page in [listing, confirm, revoked, audit]:
        assert secret not in page.text and key.key_hash not in page.text
    logs = str(list(AuditLog.objects.values()))
    assert secret not in logs and key.key_hash not in logs


def test_usage_timestamp_only_for_valid_active_key(monkeypatch: pytest.MonkeyPatch) -> None:
    actor = make_user(role="organizer")
    key, secret = create_api_key(actor=actor, name="Read", can_read=True, can_write_scores=False)
    wrong = secret[:-1] + ("a" if secret[-1] != "a" else "b")
    for value in ("", key.prefix, key.key_hash, wrong, secret + " ", "er_" + "a" * 43):
        assert authenticate_api_key(value) is None
    key.refresh_from_db()
    assert key.last_used_at is None
    for at in (1800000001, 1800000002):
        monkeypatch.setattr("core.services.now_ts", lambda at=at: at)
        assert authenticate_api_key(secret).last_used_at == at
        key.refresh_from_db()
        assert key.last_used_at == at
    monkeypatch.setattr("core.services.now_ts", lambda: 1800000003)
    revoke_api_key(actor=actor, key_id=key.pk)
    assert authenticate_api_key(secret) is None
    key.refresh_from_db()
    assert key.last_used_at == 1800000002


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_keys_require_organizer(client: Client, role: str | None) -> None:
    key, _ = create_api_key(
        actor=make_user(role="admin"), name="Test", can_read=True, can_write_scores=True
    )
    if role:
        client.force_login(make_user(role=role))
    for url in (reverse("staff:api_keys"), reverse("staff:api_key_revoke", args=[key.pk])):
        assert client.get(url).status_code == (403 if role else 302)
        assert client.post(
            url, {"name": "Extra", "can_read": "on", "confirm": "yes"}
        ).status_code == (403 if role else 302)
    assert ApiKey.objects.get().revoked_at is None


def test_key_validation_csrf_and_role_recheck(client: Client) -> None:
    actor = make_user(role="organizer")
    url = reverse("staff:api_keys")
    client.force_login(actor)
    assert "Выберите хотя бы одно право" in client.post(url, {"name": "Test"}).text
    assert client.post(url, {"name": " ", "can_read": "on"}).context["form"].has_error("name")
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(actor)
    assert secure.post(url, {"name": "Test", "can_read": "on"}).status_code == 403
    assert not ApiKey.objects.exists() and not AuditLog.objects.exists()
    key, _ = create_api_key(actor=actor, name="Test", can_read=True, can_write_scores=False)
    revoke = reverse("staff:api_key_revoke", args=[key.pk])
    assert secure.post(revoke, {"confirm": "yes"}).status_code == 403
    User.objects.filter(pk=actor.pk).update(role="helper")
    with pytest.raises(PermissionDenied):
        revoke_api_key(actor=actor, key_id=key.pk)
    with pytest.raises(PermissionDenied):
        create_api_key(actor=actor, name="Test", can_read=True, can_write_scores=True)
    assert ApiKey.objects.get().revoked_at is None


def test_key_changes_rollback_with_audit() -> None:
    actor = make_user(role="organizer")
    with (
        patch("core.services.record_audit", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        create_api_key(actor=actor, name="Test", can_read=True, can_write_scores=False)
    assert not ApiKey.objects.exists()
    key, secret = create_api_key(actor=actor, name="Test", can_read=True, can_write_scores=False)
    with (
        patch("core.services.record_audit", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        revoke_api_key(actor=actor, key_id=key.pk)
    assert authenticate_api_key(secret) == key
