import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django import template
from django.conf import settings
from django.core.paginator import Page, Paginator
from django.db.models import QuerySet

from accounts.models import Notification, User
from accounts.services import (
    PROFILE_NOTIFY_CHANNELS,
    notification_color,
    notification_parts,
    notification_summary,
    notification_text,
)
from core.time import valid_timezone

register = template.Library()
register.filter(notification_text)
register.filter(notification_color)
register.filter(notification_parts)
register.simple_tag(notification_summary)


@register.simple_tag
def notify_channels() -> tuple[User.NotifyChannel, ...]:
    return PROFILE_NOTIFY_CHANNELS


@register.filter
def reminder_interval(minutes: int | None) -> str:
    if minutes is None:
        return ""
    return f"{minutes // 60:02}:{minutes % 60:02}"


@register.simple_tag
def discord_invite_url() -> str | None:
    return settings.DISCORD_INVITE_URL


@register.filter
def alerts_json(alerts: list[dict]) -> str:
    return json.dumps(alerts, ensure_ascii=False)


@register.filter
def notification_date(timestamp: int, zone: str | None) -> date:
    timezone = zone if zone and valid_timezone(zone) else "Europe/Moscow"
    return datetime.fromtimestamp(timestamp, ZoneInfo(timezone)).date()


@register.simple_tag
def notification_list(user: User, limit: int | None = None) -> QuerySet[Notification]:
    return user.notifications.order_by("-created_at", "-pk")[:limit]


@register.simple_tag
def notification_page(user: User, number: str | None) -> Page:
    return Paginator(notification_list(user), 20 if number else 3).get_page(number or 1)


@register.simple_tag
def notification_pages(page: Page) -> list:
    return list(page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1))


@register.simple_tag
def active_bans(user: User) -> QuerySet:
    from teams.services import profile_bans

    return profile_bans(user)


@register.filter
def ban_clock(seconds: int) -> str:
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"
