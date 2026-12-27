from datetime import datetime
from zoneinfo import ZoneInfo

from django import template
from django.utils.translation import gettext as _

from core.time import valid_timezone

register = template.Library()
MOSCOW = ZoneInfo("Europe/Moscow")


@register.filter
def player_time(timestamp: int | None, zone: str | None = None) -> str:
    """Форматирует UNIX-секунды, учитывая смещение пояса на дату события."""
    if timestamp is None:
        return ""
    moscow = datetime.fromtimestamp(timestamp, MOSCOW)
    if not zone or zone == MOSCOW.key or not valid_timezone(zone):
        return moscow.strftime("%H:%M")
    local = moscow.astimezone(ZoneInfo(zone))
    return f"{local:%H:%M} ({moscow:%H:%M} {_('MSK')})"


@register.filter
def race_time(ticks: int) -> str:
    seconds, milliseconds = divmod(ticks * 50, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02}:{seconds:02}:{milliseconds:03}"
