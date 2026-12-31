from unittest.mock import Mock, patch

import httpx
import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError

from accounts.models import MinecraftAccount
from core.models import ApiKey, AuditLog
from core.time import now_ts
from scores.services import store_result_by_uuid
from seasons.models import Race
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

UUID = "1234567890abcdef1234567890abcdef"
DASHED = "12345678-90AB-CDEF-1234-567890ABCDEF"


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "core.http.socket.getaddrinfo",
        lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))],
    )


@pytest.fixture
def race() -> Race:
    return make_race(make_season(), starts_at=now_ts(), status=Race.Status.RUNNING)


@pytest.fixture
def key() -> ApiKey:
    return ApiKey.objects.create(
        name="Server", prefix="prefix", key_hash="hash", can_read=False, can_write_scores=True
    )


@patch("httpx.HTTPTransport.handle_request")
def test_first_outsider_and_replacement(get: Mock, race: Race, key: ApiKey) -> None:
    get.return_value = httpx.Response(200, json={"id": UUID, "name": "GuestPilot"})
    team = make_team(race.season)
    racer = make_account()
    make_membership(team, account=racer)
    race.season.points_rules.create(place=1000, points=99)
    first = store_result_by_uuid(race=race, uuid=DASHED, actor=key, time_ticks=5)
    account = first.account
    assert account.uuid == UUID and account.nickname == "GuestPilot"
    assert account.user_id is None and not account.verified
    assert account.nickname_synced_at is not None
    assert first.roster_id is None and (first.place, first.points) == (1000, 0)
    assert race.roster.get().account == racer
    assert not account.memberships.exists()
    make_membership(team, account=account)
    inside = store_result_by_uuid(race=race, uuid=racer.uuid, actor=key, time_ticks=100)
    assert inside.roster.account == racer and inside.place == 1
    updated = store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=2)
    assert updated.pk == first.pk and updated.time_ticks == 2
    assert updated.place == 1000 and updated.points == 0 and updated.roster_id is None
    assert race.scores.count() == 2
    assert AuditLog.objects.filter(actor_api_key=key, object_id=first.pk).count() == 2
    get.assert_called_once()
    request = get.call_args.args[0]
    assert (
        request.headers["host"] == request.extensions["sni_hostname"] == "sessionserver.mojang.com"
    )
    assert str(request.url) == f"https://93.184.216.34/session/minecraft/profile/{UUID}"
    assert request.extensions["timeout"]["read"] == 5.0


@patch("accounts.mojang.by_uuid")
def test_existing_owner_and_verification_survive(lookup: Mock, race: Race, key: ApiKey) -> None:
    owner = make_user()
    account = make_account(uuid=UUID, user=owner, verified=True, verified_at=123)
    entry = store_result_by_uuid(race=race, uuid=DASHED, actor=key, time_ticks=0)
    account.refresh_from_db()
    assert entry.account == account and entry.roster_id is None
    assert account.user == owner and account.verified and account.verified_at == 123
    lookup.assert_not_called()


@patch("httpx.HTTPTransport.handle_request")
def test_failed_audit_rolls_back_new_account(get: Mock, race: Race, key: ApiKey) -> None:
    get.return_value = httpx.Response(200, json={"id": UUID, "name": "GuestPilot"})
    make_membership(make_team(race.season), account=make_account())
    with (
        patch.object(AuditLog.objects, "create", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=12)
    assert not MinecraftAccount.objects.filter(uuid=UUID).exists()
    assert not race.scores.exists() and not race.roster.exists()


@patch("httpx.HTTPTransport.handle_request")
def test_rejected_input_does_not_contact_mojang(get: Mock, race: Race, key: ApiKey) -> None:
    for invalid in ("", "not-a-uuid", UUID + "1", "-" + UUID):
        with pytest.raises(ValidationError):
            store_result_by_uuid(race=race, uuid=invalid, actor=key, time_ticks=12)
    with pytest.raises(ValidationError):
        store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=-1)
    other = make_race(race.season, starts_at=now_ts() + 600)
    with pytest.raises(PermissionDenied):
        store_result_by_uuid(race=other, uuid=UUID, actor=key, time_ticks=1)
    ApiKey.objects.filter(pk=key.pk).update(revoked_at=now_ts())
    with pytest.raises(PermissionDenied):
        store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=1)
    get.assert_not_called()
    assert not MinecraftAccount.objects.exists()
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize(
    "failure", [httpx.Response(404), httpx.Response(503), httpx.ReadTimeout("timeout")]
)
def test_lookup_retries_on_next_result(
    failure: httpx.Response | httpx.ReadTimeout, race: Race, key: ApiKey
) -> None:
    success = httpx.Response(200, json={"id": UUID, "name": "NewPilot"})
    with patch("httpx.HTTPTransport.handle_request", side_effect=[failure, success]) as get:
        first = store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=20)
        assert first.account.uuid == UUID and first.account.user_id is None
        assert first.account.nickname is None and first.account.nickname_synced_at is None
        assert (first.place, first.points) == (1000, 0)
        second = store_result_by_uuid(race=race, uuid=DASHED, actor=key, time_ticks=10)
        assert get.call_count == 2
    assert second.pk == first.pk and second.account_id == first.account_id
    assert second.account.nickname == "NewPilot" and second.account.nickname_synced_at is not None
    assert second.time_ticks == 10 and race.scores.count() == 1
    assert MinecraftAccount.objects.count() == 1


def test_key_revoked_during_lookup(race: Race, key: ApiKey) -> None:
    def revoke(uuid: str) -> None:
        ApiKey.objects.filter(pk=key.pk).update(revoked_at=now_ts())

    with patch("accounts.mojang.by_uuid", side_effect=revoke), pytest.raises(PermissionDenied):
        store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=10)
    assert not MinecraftAccount.objects.exists()
    assert not race.scores.exists()


def test_account_linked_while_mojang_responds(race: Race, key: ApiKey) -> None:
    owner = make_user()

    def link_account(request: httpx.Request) -> httpx.Response:
        make_account(uuid=UUID, user=owner, nickname="CurrentName")
        return httpx.Response(200, json={"id": UUID, "name": "OlderName"})

    with patch("httpx.HTTPTransport.handle_request", side_effect=link_account):
        entry = store_result_by_uuid(race=race, uuid=UUID, actor=key, time_ticks=10)
    assert entry.account.user == owner
    assert entry.account.nickname == "CurrentName"
    assert MinecraftAccount.objects.count() == 1
