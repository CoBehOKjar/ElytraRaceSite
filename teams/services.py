from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from accounts.models import MinecraftAccount, User
from core.models import AuditLog
from core.time import now_ts
from seasons.models import Season
from seasons.services import registration_closed_reason
from teams.models import TEAM_NAME_MAX_LENGTH, Ban, GameRole, Membership, Team, TeamColor


def has_active_ban(season: Season, user: User, account: MinecraftAccount) -> bool:
    return Ban.objects.filter(
        Q(season=None) | Q(season=season),
        Q(user=user) | Q(account=account),
        revoked_at=None,
        expires_at__gt=now_ts(),
    ).exists()


def eligible_account(season: Season, user: User) -> MinecraftAccount:
    if reason := registration_closed_reason(season, user):
        raise ValidationError(reason)
    account = MinecraftAccount.objects.filter(user=user, uuid__isnull=False).first()
    if not account:
        raise ValidationError(_("Link a Minecraft account in your profile first."))
    if has_active_ban(season, user, account):
        raise ValidationError(_("You are banned from participating in this season."))
    if season.require_verification and not account.verified:
        raise ValidationError(_("This season requires Microsoft verification."))
    if season.memberships.filter(Q(user=user) | Q(account=account)).exists():
        raise ValidationError(_("You already belong to a team in this season."))
    if season.teams.count() >= season.max_teams:
        raise ValidationError(_("The season has reached its team limit."))
    return account


@transaction.atomic
def create_team(*, season_id: int, user: User, name: str, color: str, game_role: str) -> Team:
    season = Season.objects.get(pk=season_id)
    user = User.objects.get(pk=user.pk)
    account = eligible_account(season, user)
    name = name.strip()
    if not name or len(name) > TEAM_NAME_MAX_LENGTH:
        raise ValidationError(_("Enter a team name of up to 30 characters."))
    if color not in TeamColor.values or game_role not in GameRole.values:
        raise ValidationError(_("Choose a valid team color and game role."))
    for existing, taken in season.teams.values_list("name", "color"):
        if existing.casefold() == name.casefold():
            raise ValidationError(_("This team name is already taken."))
        if taken == color:
            raise ValidationError(_("This team color is already taken."))
    team = Team.objects.create(season=season, name=name, color=color)
    Membership.objects.create(
        season=season, team=team, user=user, account=account, game_role=game_role, is_captain=True
    )
    if user.role != User.Role.PLAYER:
        AuditLog.objects.create(
            actor_user=user,
            action="create",
            object_type="team",
            object_id=team.pk,
            after={"season_id": season.pk, "name": name, "color": color, "game_role": game_role},
        )
    return team
