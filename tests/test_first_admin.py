from io import StringIO

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.models import User
from tests.factories import make_user

pytestmark = pytest.mark.django_db

DISCORD_ID = "80351110224678912"


def test_first_admin_selected_by_discord_id() -> None:
    other = make_user(username=DISCORD_ID, display_name="Pilot")
    player = make_user(display_name="Pilot")
    SocialAccount.objects.create(user=player, provider="discord", uid=DISCORD_ID)
    output = StringIO()
    call_command("set_first_admin", DISCORD_ID, stdout=output)

    player.refresh_from_db()
    other.refresh_from_db()
    assert player.role == User.Role.ADMIN
    assert player.is_staff
    assert not player.has_usable_password()
    assert other.role == User.Role.PLAYER
    assert f"№{player.pk}" in output.getvalue()


@pytest.mark.parametrize("discord_id", [DISCORD_ID, "999"])
def test_cannot_repeat_or_assign_another_admin(discord_id: str) -> None:
    admin = make_user(role=User.Role.ADMIN)
    player = make_user()
    SocialAccount.objects.create(user=admin, provider="discord", uid=DISCORD_ID)
    SocialAccount.objects.create(user=player, provider="discord", uid="999")

    with pytest.raises(CommandError, match="уже есть"):
        call_command("set_first_admin", discord_id)
    assert User.objects.get(role=User.Role.ADMIN) == admin


@pytest.mark.parametrize("discord_id", ["", "Pilot", "123", DISCORD_ID])
def test_invalid_or_unknown_discord_id_does_not_grant_access(discord_id: str) -> None:
    player = make_user()
    SocialAccount.objects.create(user=player, provider="other", uid=DISCORD_ID)
    with pytest.raises(CommandError):
        call_command("set_first_admin", discord_id)
    assert User.objects.count() == 1
    assert not User.objects.filter(role=User.Role.ADMIN).exists()


def test_anonymized_player_cannot_be_promoted() -> None:
    player = make_user(is_anonymized=True)
    SocialAccount.objects.create(user=player, provider="discord", uid=DISCORD_ID)
    with pytest.raises(CommandError):
        call_command("set_first_admin", DISCORD_ID)
    player.refresh_from_db()
    assert player.role == User.Role.PLAYER
