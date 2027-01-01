from typing import ClassVar

from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.time import now_ts

# Команд в сезоне не больше, чем цветов Minecraft.
MAX_TEAMS_LIMIT = 16


class SeasonStatus(models.TextChoices):
    SOON = "soon", pgettext_lazy("season status", "Soon")
    RUNNING = "running", pgettext_lazy("season status", "Running")
    FINISHED = "finished", pgettext_lazy("season status", "Finished")


class SwapMode(models.TextChoices):
    ALLOWED = "allowed", _("Allowed")
    APPROVAL = "approval", _("By request")
    FORBIDDEN = "forbidden", _("Forbidden")


class Season(models.Model):
    SwapMode = SwapMode
    Status = SeasonStatus

    name = models.CharField(_("name"), max_length=100)
    status = models.CharField(_("status"), max_length=16, choices=Status, default=Status.SOON)
    max_teams = models.PositiveSmallIntegerField(_("max teams"))
    max_team_size = models.PositiveSmallIntegerField(_("max team size"))
    swap_mode = models.CharField(
        _("Racer substitution during a race"),
        max_length=12,
        choices=SwapMode,
        default=SwapMode.ALLOWED,
    )
    require_verification = models.BooleanField(_("Microsoft verification required"), default=False)
    created_at = models.BigIntegerField(_("created at"), default=now_ts)
    archived_at = models.BigIntegerField(_("archived at"), null=True, blank=True)

    class Meta:
        verbose_name = _("season")
        verbose_name_plural = _("seasons")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(swap_mode__in=SwapMode.values), name="season_swap_mode_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=SeasonStatus.values), name="season_status_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(max_teams__gte=1, max_teams__lte=MAX_TEAMS_LIMIT),
                name="season_max_teams_range",
            ),
            models.CheckConstraint(
                condition=models.Q(max_team_size__gte=1), name="season_max_team_size_positive"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class RaceStatus(models.TextChoices):
    BUILDING = "building", pgettext_lazy("race status", "Building")
    REGISTRATION = "registration", pgettext_lazy("race status", "Registration")
    RUNNING = "running", pgettext_lazy("race status", "Running")
    FINISHED = "finished", pgettext_lazy("race status", "Finished")


class RaceDifficulty(models.TextChoices):
    EASY = "easy", _("Easy")
    MEDIUM = "medium", _("Medium")
    HARDCORE = "hardcore", _("Hardcore")


class Race(models.Model):
    Status = RaceStatus
    Difficulty = RaceDifficulty

    season = models.ForeignKey(
        Season, verbose_name=_("season"), on_delete=models.CASCADE, related_name="races"
    )
    name = models.CharField(_("name"), max_length=100)
    difficulty = models.CharField(
        _("Race difficulty"), max_length=8, choices=Difficulty, default=Difficulty.MEDIUM
    )
    starts_at = models.BigIntegerField(_("starts at"))
    auto_start = models.BooleanField(_("Automatic start"), default=False)
    laps = models.PositiveSmallIntegerField(_("laps"))
    replay_track = models.FileField(blank=True, editable=False)
    track_image = models.ImageField(
        _("track image"), upload_to="tracks/", blank=True, editable=False
    )
    status = models.CharField(_("status"), max_length=16, choices=Status, default=Status.BUILDING)
    finished_at = models.BigIntegerField(_("finished at"), null=True, blank=True)
    created_at = models.BigIntegerField(_("created at"), default=now_ts)
    archived_at = models.BigIntegerField(_("archived at"), null=True, blank=True)

    class Meta:
        verbose_name = _("race")
        verbose_name_plural = _("races")
        indexes: ClassVar[list[models.Index]] = [
            # По нему ищется ближайшая по дате гонка сезона.
            models.Index(fields=["season", "starts_at"], name="race_season_starts_at_idx"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(difficulty__in=RaceDifficulty.values),
                name="race_difficulty_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=RaceStatus.values), name="race_status_valid"
            ),
            models.CheckConstraint(condition=models.Q(laps__gte=1), name="race_laps_positive"),
        ]

    def __str__(self) -> str:
        return self.name


class PointsRule(models.Model):
    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name="points_rules")
    place = models.IntegerField(_("Place"))
    points = models.IntegerField(_("Points"))

    class Meta:
        db_table = "points_rule"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["season", "place"], name="points_rule_season_place"),
            models.CheckConstraint(
                condition=models.Q(place__gte=1), name="points_rule_place_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(points__gte=0), name="points_rule_points_nonnegative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.season_id} | {self.place} → {self.points}"
