from datetime import date, datetime
from zoneinfo import ZoneInfo

from django import template
from django.conf import settings
from django.db.models import QuerySet

from accounts.models import Notification, User
from accounts.services import AVAILABLE_NOTIFY_CHANNELS, notification_text
from core.time import valid_timezone

register = template.Library()
register.filter(notification_text)


@register.simple_tag
def notify_channels() -> tuple[User.NotifyChannel, ...]:
    return AVAILABLE_NOTIFY_CHANNELS


@register.simple_tag
def discord_invite_url() -> str | None:
    return settings.DISCORD_INVITE_URL


@register.simple_tag
def unread_count(user: User) -> int:
    return user.notifications.filter(is_read=False).count()


@register.filter
def notification_date(timestamp: int, zone: str | None) -> date:
    timezone = zone if zone and valid_timezone(zone) else "Europe/Moscow"
    return datetime.fromtimestamp(timestamp, ZoneInfo(timezone)).date()


@register.simple_tag
def notification_list(user: User) -> QuerySet[Notification]:
    return user.notifications.order_by("-created_at", "-pk")
