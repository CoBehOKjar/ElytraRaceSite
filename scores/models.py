from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from accounts.models import MinecraftAccount
from core.models import ApiKey
from core.time import now_ts
from seasons.models import Race
from teams.models import GameRole, Team, TeamColor


class RaceRoster(models.Model):
    race = models.ForeignKey(Race, on_delete=models.CASCADE, related_name="roster")
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True)
    original_team_id = models.BigIntegerField(null=True)
    team_name = models.TextField()
    team_color = models.TextField(choices=TeamColor)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    account = models.ForeignKey(MinecraftAccount, on_delete=models.PROTECT, null=True)
    game_role = models.TextField(choices=GameRole)
    is_captain = models.BooleanField()
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        db_table = "race_roster"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["race", "account"],
                condition=models.Q(account__isnull=False),
                name="roster_race_account",
            ),
            models.CheckConstraint(
                condition=models.Q(game_role__in=GameRole.values), name="roster_role_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(team_color__in=TeamColor.values), name="roster_color_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(is_captain__in=[False, True]), name="roster_captain_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.team_name} #{self.pk}"


class ScoreSource(models.TextChoices):
    MANUAL = "manual", _("Manual")
    API = "api", _("API")


class ScoreEntry(models.Model):
    race = models.ForeignKey(Race, on_delete=models.CASCADE, related_name="scores")
    account = models.ForeignKey(MinecraftAccount, on_delete=models.PROTECT)
    roster = models.ForeignKey(RaceRoster, on_delete=models.SET_NULL, null=True)
    time_ticks = models.BigIntegerField()
    penalty_ticks = models.BigIntegerField(default=0)
    place = models.IntegerField()
    points = models.IntegerField()
    source = models.TextField(choices=ScoreSource)
    created_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True
    )
    created_by_key = models.ForeignKey(ApiKey, on_delete=models.SET_NULL, null=True)
    created_at = models.BigIntegerField(default=now_ts)
    updated_at = models.BigIntegerField(default=now_ts)

    class Meta:
        db_table = "score_entry"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["race", "account"], name="score_race_account"),
            models.UniqueConstraint(
                fields=["roster"], condition=models.Q(roster__isnull=False), name="score_roster"
            ),
            models.CheckConstraint(
                condition=models.Q(time_ticks__gte=0), name="score_time_nonnegative"
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=ScoreSource.values), name="score_source_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"score_entry #{self.pk}"


class RaceReplay(models.Model):
    race = models.ForeignKey(Race, on_delete=models.CASCADE, related_name="replays")
    published = models.BooleanField(default=False)
    positions = models.FileField()
    events = models.FileField()
    # Исторические пути до переноса карт в Race.replay_track.
    track = models.FileField(blank=True)
    created_at = models.BigIntegerField(default=now_ts)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        db_table = "race_replay"
        ordering = ("-pk",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["race"], condition=models.Q(published=True), name="one_published_replay"
            ),
            models.CheckConstraint(
                condition=models.Q(published__in=[False, True]), name="replay_published_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"Replay #{self.pk}"


class ReplayPlayer(models.Model):
    replay = models.ForeignKey(RaceReplay, on_delete=models.CASCADE, related_name="players")
    player_id = models.PositiveIntegerField()
    account = models.ForeignKey(
        MinecraftAccount, on_delete=models.PROTECT, related_name="replay_players"
    )

    class Meta:
        db_table = "replay_player"
        ordering = ("player_id",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["replay", "player_id"], name="unique_replay_player"),
            models.UniqueConstraint(fields=["replay", "account"], name="unique_replay_account"),
        ]

    def __str__(self) -> str:
        return f"{self.replay_id}/{self.player_id}"
