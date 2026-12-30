from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.time import now_ts


class UserManager(BaseUserManager["User"]):
    def create_user(self, username: str, password: str | None = None, **extra: Any) -> User:
        user = self.model(username=username, **extra)
        if password:
            user.set_password(password)
        else:
            # Вход только через Discord: пароль Django не используется.
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, username: str, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("role", User.Role.ADMIN)
        return self.create_user(username, password, **extra)


class UserRole(models.TextChoices):
    PLAYER = "player", _("Player")
    HELPER = "helper", _("Helper")
    ORGANIZER = "organizer", _("Organizer")
    ADMIN = "admin", _("Admin")


class NotifyChannel(models.TextChoices):
    DM = "dm", _("Direct messages")
    CHANNEL = "channel", _("Private channel")
    SITE = "site", _("Site")


class User(AbstractBaseUser):
    """Игрок или сотрудник сайта. Discord ID лежит в socialaccount библиотеки allauth."""

    Role = UserRole

    NotifyChannel = NotifyChannel

    username = models.CharField(_("username"), max_length=150, unique=True)
    display_name = models.CharField(_("display name"), max_length=100, null=True, blank=True)
    avatar_url = models.URLField(_("avatar URL"), max_length=500, null=True, blank=True)
    role = models.CharField(_("role"), max_length=16, choices=Role, default=Role.PLAYER)
    notify_channel = models.CharField(
        _("notification channel"), max_length=16, choices=NotifyChannel, default=NotifyChannel.SITE
    )
    reminder_minutes = models.PositiveSmallIntegerField(default=60, null=True, blank=True)
    discord_channel_id = models.CharField(
        _("Discord channel ID"), max_length=32, null=True, blank=True
    )
    timezone = models.CharField(_("time zone"), max_length=64, null=True, blank=True)
    is_anonymized = models.BooleanField(_("anonymized"), default=False)
    created_at = models.BigIntegerField(_("registered at"), default=now_ts)
    anonymized_at = models.BigIntegerField(_("anonymized at"), null=True, blank=True)

    # Время событий хранится в *_at целым числом, DateTimeField last_login не нужен.
    last_login = None

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        verbose_name = _("user")
        verbose_name_plural = _("users")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(role__in=UserRole.values), name="user_role_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(notify_channel__in=NotifyChannel.values),
                name="user_notify_channel_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(reminder_minutes__range=(1, 5999)),
                name="user_reminder_minutes_valid",
            ),
        ]

    def __str__(self) -> str:
        if self.is_anonymized:
            return str(_("Anonymous player"))
        return self.display_name or self.username

    @property
    def is_active(self) -> bool:
        return not self.is_anonymized and getattr(self, "_active", True)

    @is_active.setter
    def is_active(self, value: bool) -> None:
        self._active = value

    # Доступ к встроенной админке Django только у роли admin (задача 1.8).
    @property
    def is_staff(self) -> bool:
        return self.is_active and self.role == self.Role.ADMIN

    def has_perm(self, perm: str, obj: object | None = None) -> bool:
        return self.is_staff

    def has_module_perms(self, app_label: str) -> bool:
        return self.is_staff


class MinecraftAccount(models.Model):
    """Аккаунт Minecraft Java. Может существовать без владельца (добавлен капитаном по нику)."""

    uuid = models.CharField(_("UUID"), max_length=32, unique=True, null=True, blank=True)
    nickname = models.CharField(_("nickname"), max_length=16, null=True, blank=True)
    nickname_synced_at = models.BigIntegerField(_("nickname synced at"), null=True, blank=True)
    user = models.OneToOneField(
        User,
        verbose_name=_("owner"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="minecraft_account",
    )
    verified = models.BooleanField(_("verified"), default=False)
    verified_at = models.BigIntegerField(_("verified at"), null=True, blank=True)
    created_at = models.BigIntegerField(_("created at"), default=now_ts)

    class Meta:
        verbose_name = _("Minecraft account")
        verbose_name_plural = _("Minecraft accounts")

    def __str__(self) -> str:
        return self.nickname or self.uuid or str(_("Anonymous player"))


class DiscordStatus(models.TextChoices):
    PENDING = "pending", _("Pending")
    SENT = "sent", _("Sent")
    FAILED = "failed", _("Failed")


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    kind = models.TextField()
    event_key = models.TextField(null=True, blank=True)
    payload = models.JSONField(null=True, blank=True)
    is_read = models.BooleanField(default=False)
    discord_status = models.TextField(choices=DiscordStatus, null=True, blank=True)
    created_at = models.BigIntegerField(default=now_ts)

    class Meta:
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["user", "is_read", "created_at"], name="notification_inbox_idx"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["user", "event_key"], name="notification_recipient_event"
            ),
            models.CheckConstraint(
                condition=models.Q(discord_status__in=DiscordStatus.values),
                name="notification_discord_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(is_read__in=[False, True]), name="notification_read_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} (user_id={self.user_id})"
