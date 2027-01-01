from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models.functions import Length, Lower
from django.db.models.lookups import LessThanOrEqual
from django.utils.translation import gettext_lazy as _

from accounts.models import MinecraftAccount
from core.time import now_ts
from seasons.models import Season

TEAM_NAME_MAX_LENGTH = 30


class TeamColor(models.TextChoices):
    """16 цветов красителей Minecraft (цвета блоков, не текста)."""

    WHITE = "white", _("White")
    ORANGE = "orange", _("Orange")
    MAGENTA = "magenta", _("Magenta")
    LIGHT_BLUE = "light_blue", _("Light blue")
    YELLOW = "yellow", _("Yellow")
    LIME = "lime", _("Lime")
    PINK = "pink", _("Pink")
    GRAY = "gray", _("Gray")
    LIGHT_GRAY = "light_gray", _("Light gray")
    CYAN = "cyan", _("Cyan")
    PURPLE = "purple", _("Purple")
    BLUE = "blue", _("Blue")
    BROWN = "brown", _("Brown")
    GREEN = "green", _("Green")
    RED = "red", _("Red")
    BLACK = "black", _("Black")


# Цвет кружка команды на сайте.
TEAM_COLOR_HEX: dict[str, str] = {
    TeamColor.WHITE: "#F9FFFE",
    TeamColor.ORANGE: "#F9801D",
    TeamColor.MAGENTA: "#C74EBD",
    TeamColor.LIGHT_BLUE: "#3AB3DA",
    TeamColor.YELLOW: "#FED83D",
    TeamColor.LIME: "#80C71F",
    TeamColor.PINK: "#F38BAA",
    TeamColor.GRAY: "#474F52",
    TeamColor.LIGHT_GRAY: "#9D9D97",
    TeamColor.CYAN: "#169C9C",
    TeamColor.PURPLE: "#8932B8",
    TeamColor.BLUE: "#3C44AA",
    TeamColor.BROWN: "#835432",
    TeamColor.GREEN: "#5E7C16",
    TeamColor.RED: "#B02E26",
    TeamColor.BLACK: "#1D1D21",
}


class GameRole(models.TextChoices):
    RACER = "racer", _("Racer")
    PIT_STOPPER = "pit_stopper", _("Pit stopper")


class AccessMode(models.TextChoices):
    OPEN = "open", _("Open")
    INVITE = "invite", _("By invitation")
    MANUAL = "manual", _("Manual adding")


class Team(models.Model):
    AccessMode = AccessMode

    season = models.ForeignKey(
        Season, verbose_name=_("season"), on_delete=models.CASCADE, related_name="teams"
    )
    name = models.CharField(_("name"), max_length=TEAM_NAME_MAX_LENGTH)
    color = models.CharField(_("color"), max_length=16, choices=TeamColor)
    access_mode = models.CharField(
        _("access mode"), max_length=16, choices=AccessMode, default=AccessMode.OPEN
    )
    created_at = models.BigIntegerField(_("created at"), default=now_ts)

    class Meta:
        verbose_name = _("team")
        verbose_name_plural = _("teams")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            # lower() в SQLite меняет регистр только у латиницы, см. docs/schema.md.
            models.UniqueConstraint("season", Lower("name"), name="team_season_name_ci_unique"),
            models.UniqueConstraint(fields=["season", "color"], name="team_season_color_unique"),
            models.CheckConstraint(
                condition=LessThanOrEqual(Length("name"), TEAM_NAME_MAX_LENGTH),
                name="team_name_max_length",
            ),
            models.CheckConstraint(
                condition=models.Q(color__in=TeamColor.values), name="team_color_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(access_mode__in=AccessMode.values),
                name="team_access_mode_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    """Участник команды. Один список на весь сезон."""

    # Дублирует сезон команды ради уникальных индексов «один игрок — одна команда в сезоне».
    season = models.ForeignKey(
        Season, verbose_name=_("season"), on_delete=models.CASCADE, related_name="memberships"
    )
    team = models.ForeignKey(
        Team, verbose_name=_("team"), on_delete=models.CASCADE, related_name="memberships"
    )
    # NULL: игрока добавил капитан вручную, на сайте он не зарегистрирован.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="memberships",
    )
    # NULL: аккаунт у игрока забрали, он должен привязать новый до rebind_deadline_at.
    account = models.ForeignKey(
        MinecraftAccount,
        verbose_name=_("Minecraft account"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="memberships",
    )
    game_role = models.CharField(_("game role"), max_length=16, choices=GameRole)
    is_captain = models.BooleanField(_("captain"), default=False)
    rebind_deadline_at = models.BigIntegerField(_("rebind deadline"), null=True, blank=True)
    joined_at = models.BigIntegerField(_("joined at"), default=now_ts)

    class Meta:
        verbose_name = _("membership")
        verbose_name_plural = _("memberships")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(user__isnull=False) | models.Q(account__isnull=False),
                name="membership_user_or_account",
            ),
            models.UniqueConstraint(
                fields=["season", "user"],
                condition=models.Q(user__isnull=False),
                name="membership_season_user_unique",
            ),
            models.UniqueConstraint(
                fields=["season", "account"],
                condition=models.Q(account__isnull=False),
                name="membership_season_account_unique",
            ),
            models.UniqueConstraint(
                fields=["team"],
                condition=models.Q(is_captain=True),
                name="membership_one_captain_per_team",
            ),
            models.CheckConstraint(
                condition=models.Q(game_role__in=GameRole.values),
                name="membership_game_role_valid",
            ),
        ]

    def __str__(self) -> str:
        who = self.user or self.account or "?"
        return f"{who} @ {self.team}"


class Ban(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    account = models.ForeignKey(MinecraftAccount, null=True, on_delete=models.CASCADE)
    season = models.ForeignKey(Season, null=True, on_delete=models.CASCADE)
    reason = models.TextField()
    admin_comment = models.TextField(blank=True)
    expires_at = models.BigIntegerField()
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="issued_bans"
    )
    created_at = models.BigIntegerField(default=now_ts)
    revoked_at = models.BigIntegerField(null=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="revoked_bans"
    )

    class Meta:
        db_table = "ban"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(user__isnull=False) | models.Q(account__isnull=False),
                name="ban_user_or_account",
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk}"


class Invite(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="invites")
    code = models.TextField(unique=True)
    expires_at = models.BigIntegerField()
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_invites",
    )
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(is_active__in=[False, True]), name="invite_active_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"Invite #{self.pk} (team_id={self.team_id})"


class RoleLimit(models.Model):
    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="role_limits")
    game_role = models.TextField(choices=GameRole)
    max_per_team = models.IntegerField()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["season", "game_role"], name="role_limit_season_role"),
            models.CheckConstraint(
                condition=models.Q(game_role__in=GameRole.values), name="role_limit_role_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.game_role} (season_id={self.season_id}, max={self.max_per_team})"


class ChangeRequest(models.Model):
    class Kind(models.TextChoices):
        JOIN = "join", _("Join request")
        LEAVE = "leave", _("Leave request")
        SWAP = "swap", _("Role swap")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")
        CANCELLED = "cancelled", _("Cancelled")

    race = models.ForeignKey(
        "seasons.Race", on_delete=models.CASCADE, related_name="change_requests"
    )
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="change_requests")
    kind = models.TextField(choices=Kind)
    game_role = models.TextField(choices=GameRole, null=True, blank=True)
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        related_name="roster_requests",
    )
    target_account = models.ForeignKey(
        MinecraftAccount, on_delete=models.PROTECT, null=True, related_name="roster_requests"
    )
    paired_request = models.OneToOneField(
        "self", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    status = models.TextField(choices=Status, default=Status.PENDING)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="requested_changes",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="decided_changes",
    )
    decided_at = models.BigIntegerField(null=True)
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        db_table = "change_request"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(target_user__isnull=False)
                | models.Q(target_account__isnull=False),
                name="change_request_has_target",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=["join", "swap"],
                    game_role__isnull=False,
                    game_role__in=GameRole.values,
                )
                | models.Q(kind="leave", game_role__isnull=True),
                name="change_request_kind_role",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "rejected", "cancelled"]),
                name="change_request_status_valid",
            ),
            models.UniqueConstraint(
                fields=["race", "target_user"],
                condition=models.Q(status="pending", target_user__isnull=False),
                name="change_request_pending_user",
            ),
            models.UniqueConstraint(
                fields=["race", "target_account"],
                condition=models.Q(status="pending", target_account__isnull=False),
                name="change_request_pending_account",
            ),
        ]

    def __str__(self) -> str:
        return f"ChangeRequest #{self.pk} ({self.kind}, race_id={self.race_id})"
