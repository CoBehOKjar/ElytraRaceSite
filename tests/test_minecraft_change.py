from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import MinecraftAccount, Notification
from accounts.mojang import LookupFailure, Profile
from core.time import now_ts
from seasons.models import Race
from teams.models import Ban, Membership
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db

NEW = Profile("f" * 32, "NextPilot")


@pytest.fixture
def seat(client: Client, request: pytest.FixtureRequest) -> Membership:
    user = make_user()
    client.force_login(user)
    account = make_account(user=user, nickname="FirstPilot", verified=True, verified_at=123)
    season = make_season(require_verification=getattr(request, "param", False), status="running")
    make_race(season, starts_at=now_ts() + 36 * 3600, status="registration")
    return make_membership(
        make_team(season), account=account, user=user, is_captain=True, game_role="pit_stopper"
    )


def search(client: Client, seat: Membership) -> str:
    with patch("accounts.mojang.by_nickname", return_value=NEW):
        response = client.post(
            reverse("search_minecraft"), {"nickname": NEW.nickname, "replace": seat.account_id}
        )
    assert NEW.nickname in response.text
    return response.context["token"]


def test_replace_preserves_seat(client: Client, seat: Membership) -> None:
    old = seat.account
    before = seat.team_id, seat.joined_at, seat.game_role, seat.is_captain
    token = search(client, seat)
    old.refresh_from_db()
    assert old.user == seat.user and old.verified
    client.post(reverse("link_minecraft"), {"token": token})
    seat.refresh_from_db()
    assert before == (seat.team_id, seat.joined_at, seat.game_role, seat.is_captain)
    assert seat.account.uuid == NEW.uuid and seat.account.user == seat.user
    assert not seat.account.verified and seat.rebind_deadline_at is None
    assert not Notification.objects.exists()


def test_close_between_search_and_save(client: Client, seat: Membership) -> None:
    token = search(client, seat)
    seat.season.races.update(status=Race.Status.RUNNING)
    response = client.post(reverse("link_minecraft"), {"token": token}, follow=True)
    assert "Запись закрыта" in response.text
    seat.refresh_from_db()
    assert seat.account.verified and seat.account.user == seat.user
    assert not MinecraftAccount.objects.filter(uuid=NEW.uuid).exists()


def test_unlink_starts_deadline(client: Client, seat: Membership) -> None:
    old = seat.account
    before = now_ts()
    response = client.post(reverse("unlink_minecraft"), {"account_id": old.pk})
    assert response.url == reverse("profile")
    old.refresh_from_db()
    seat.refresh_from_db()
    assert old.user is None and seat.account is None
    assert before + 86400 <= seat.rebind_deadline_at <= now_ts() + 86400
    assert seat.user.notifications.get().kind == "rebind_required"


def test_unlink_immediately_before_start(client: Client, seat: Membership) -> None:
    seat.season.races.update(starts_at=now_ts() + 3600)
    client.post(reverse("unlink_minecraft"), {"account_id": seat.account_id})
    assert not Membership.objects.filter(pk=seat.pk).exists()


def test_unlink_requires_owner_and_csrf(client: Client, seat: Membership) -> None:
    url = reverse("unlink_minecraft")
    strict = Client(enforce_csrf_checks=True)
    assert strict.get(url).status_code == 302
    strict.force_login(seat.user)
    assert strict.get(url).status_code == 405
    assert strict.post(url, {"account_id": seat.account_id}).status_code == 403
    client.force_login(make_user())
    client.post(url, {"account_id": seat.account_id})
    seat.refresh_from_db()
    assert seat.account.user == seat.user


def test_banned_replacement_rolls_back(client: Client, seat: Membership) -> None:
    token = search(client, seat)
    account = make_account(uuid=NEW.uuid)
    Ban.objects.create(
        account=account, season=seat.season, expires_at=now_ts() + 1000, reason="test"
    )
    client.post(reverse("link_minecraft"), {"token": token})
    seat.refresh_from_db()
    account.refresh_from_db()
    assert seat.account.verified and seat.account.user == seat.user and account.user is None


def test_stale_search_cannot_replace_new_link(client: Client, seat: Membership) -> None:
    token = search(client, seat)
    other = Profile("b" * 32, "OtherPilot")
    with patch("accounts.mojang.by_nickname", return_value=other):
        second = client.post(
            reverse("search_minecraft"), {"nickname": other.nickname, "replace": seat.account_id}
        )
    client.post(reverse("link_minecraft"), {"token": second.context["token"]})
    client.post(reverse("link_minecraft"), {"token": token})
    seat.refresh_from_db()
    assert seat.account.uuid == other.uuid and seat.account.user == seat.user


def test_invalid_search_preserves_verified_account(client: Client, seat: Membership) -> None:
    with patch("accounts.mojang.by_nickname", return_value=LookupFailure.NOT_FOUND):
        result = client.post(
            reverse("search_minecraft"), {"nickname": "NotFound", "replace": seat.account_id}
        )
    assert "не найден" in result.text
    seat.refresh_from_db()
    assert seat.account.verified and seat.account.user == seat.user


def test_occupied_change_requires_microsoft(
    client: Client, seat: Membership, settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_minecraft_verification import CALLBACK, mock_profile, start

    settings.MICROSOFT_CLIENT_ID = "test"
    settings.MICROSOFT_CLIENT_SECRET = "test"
    owner = make_user()
    target = make_account(user=owner, uuid=NEW.uuid, nickname=NEW.nickname)
    token = search(client, seat)
    client.post(reverse("link_minecraft"), {"token": token})
    assert MinecraftAccount.objects.get(user=seat.user) == seat.account
    state = start(client, token)
    mock_profile(monkeypatch, NEW.uuid, NEW.nickname)
    client.get(CALLBACK, {"code": "abc", "state": state})
    seat.refresh_from_db()
    assert seat.account == target and seat.account.verified and seat.account.user == seat.user
    assert owner.notifications.get().kind == "minecraft_account_transferred"


def test_unaffiliated_user_can_change_and_unlink_without_seasons(client: Client) -> None:
    player = make_user()
    old = make_account(user=player, verified=True, verified_at=123)
    client.force_login(player)
    page = client.get(reverse("profile"))
    assert "Сменить аккаунт" in page.text and "Отвязать" in page.text
    with patch("accounts.mojang.by_nickname", return_value=NEW):
        token = client.post(
            reverse("search_minecraft"), {"nickname": NEW.nickname, "replace": old.pk}
        ).context["token"]
    client.post(reverse("link_minecraft"), {"token": token})
    new = MinecraftAccount.objects.get(user=player)
    assert new.uuid == NEW.uuid and not new.verified
    old.refresh_from_db()
    assert old.user is None and not old.verified and old.verified_at is None
    client.post(reverse("unlink_minecraft"), {"account_id": new.pk})
    assert not MinecraftAccount.objects.filter(user=player).exists()
    assert not Notification.objects.exists()


def test_all_active_seasons_must_be_open(client: Client, seat: Membership) -> None:
    second = make_season(status="running")
    race = make_race(second, status="running", starts_at=now_ts() - 60)
    other = make_membership(make_team(second), user=seat.user, account=seat.account)
    assert "Сменить аккаунт" not in client.get(reverse("profile")).text
    client.post(reverse("unlink_minecraft"), {"account_id": seat.account_id})
    assert seat.user.memberships.filter(account=seat.account).count() == 2
    race.status = "registration"
    race.save()
    token = search(client, seat)
    client.post(reverse("link_minecraft"), {"token": token})
    seat.refresh_from_db()
    other.refresh_from_db()
    assert seat.account.uuid == NEW.uuid and seat.account == other.account


@pytest.mark.parametrize(
    "history", [{"status": "finished"}, {"status": "running", "archived_at": 123}]
)
def test_past_rosters_unchanged(client: Client, seat: Membership, history: dict) -> None:
    old = seat.account
    historical = make_membership(make_team(make_season(**history)), user=seat.user, account=old)
    client.post(reverse("link_minecraft"), {"token": search(client, seat)})
    historical.refresh_from_db()
    seat.refresh_from_db()
    assert historical.account == old and seat.account.uuid == NEW.uuid


@pytest.mark.parametrize("outcome", ["success", "closed", "cancel", "wrong"])
@pytest.mark.parametrize("seat", [True], indirect=True)
def test_required_verification_before_swap(
    client: Client, seat: Membership, settings, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    from tests.test_minecraft_verification import CALLBACK, mock_profile, start

    settings.MICROSOFT_CLIENT_ID = "test"
    settings.MICROSOFT_CLIENT_SECRET = "test"
    token = search(client, seat)
    client.post(reverse("link_minecraft"), {"token": token})
    assert seat.user.minecraft_account == seat.account
    state = start(client, token)
    if outcome == "closed":
        seat.season.races.update(status="running")
    mock_profile(monkeypatch, "c" * 32 if outcome == "wrong" else NEW.uuid, NEW.nickname)
    client.get(
        CALLBACK,
        {"state": state, "code": "abc"}
        if outcome != "cancel"
        else {"state": state, "error": "denied"},
    )
    seat.refresh_from_db()
    assert seat.account.user == seat.user and seat.account.verified
    if outcome == "success":
        assert seat.account.uuid == NEW.uuid
    else:
        assert seat.account.nickname == "FirstPilot"


@pytest.mark.parametrize("seat", [True], indirect=True)
def test_unlink_does_not_bypass_required_verification(client: Client, seat: Membership) -> None:
    old = seat.account
    client.post(reverse("unlink_minecraft"), {"account_id": old.pk})
    old.refresh_from_db()
    assert old.user is None and old.verified_at is None and not old.verified
    with patch("accounts.mojang.by_nickname", return_value=NEW):
        page = client.post(reverse("search_minecraft"), {"nickname": NEW.nickname})
    assert "Войти через Microsoft" in page.text
    client.post(reverse("link_minecraft"), {"token": page.context["token"]})
    seat.refresh_from_db()
    assert seat.account is None and seat.rebind_deadline_at is not None
    assert not MinecraftAccount.objects.filter(user=seat.user).exists()


def test_same_uuid_cannot_reset_verification(client: Client, seat: Membership) -> None:
    with patch("accounts.mojang.by_nickname", return_value=Profile(seat.account.uuid, "Renamed")):
        result = client.post(
            reverse("search_minecraft"), {"nickname": "Renamed", "replace": seat.account_id}
        )
    assert "Выберите другой" in result.text
    assert not result.context.get("token")
    seat.refresh_from_db()
    assert seat.account.verified
