import json

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from accounts.models import User
from core.models import ApiKey

register = template.Library()

ACTIONS = {
    "request_approved": gettext_noop("Roster request approved"),
    "request_rejected": gettext_noop("Roster request rejected"),
    "request_cancelled": gettext_noop("Roster request cancelled"),
    "publish_rules": gettext_noop("Rules publication"),
    "create": gettext_noop("Creation"),
    "settings_change": gettext_noop("Settings change"),
    "status_change": gettext_noop("Status change"),
    "role_change": gettext_noop("Role change"),
    "game_role_change": gettext_noop("Game role change"),
    "staff_add": gettext_noop("Player added by staff"),
    "archive": gettext_noop("Archive"),
    "ban": gettext_noop("Ban"),
    "unban": gettext_noop("Unban"),
    "kick": gettext_noop("Kick"),
    "move": gettext_noop("Move"),
    "score_change": gettext_noop("Score change"),
}
OBJECTS = {
    "change_request": gettext_noop("Roster request"),
    "rules_version": gettext_noop("Rules version"),
    "user": gettext_noop("User"),
    "season": gettext_noop("Season"),
    "race": gettext_noop("Race"),
    "team": gettext_noop("Team"),
    "membership": gettext_noop("Team member"),
    "ban": gettext_noop("Ban"),
    "score_entry": gettext_noop("Score"),
}


@register.filter
def audit_author(user: User | None) -> str:
    if user is None:
        return _("Unknown author")
    if user.is_anonymized:
        return _("Anonymous player")
    return user.display_name or _("Player")


@register.filter
def audit_key(key: ApiKey) -> str:
    return f"{_('API key')} \u2068{key.name}\u2069 | №{key.pk}"


@register.filter
def audit_action(value: str) -> str:
    return _(ACTIONS[value]) if value in ACTIONS else value


@register.filter
def audit_object(value: str) -> str:
    return _(OBJECTS[value]) if value in OBJECTS else value


def _race_time(ticks: int) -> str:
    seconds, milliseconds = divmod(ticks * 50, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02}:{seconds:02}:{milliseconds:03}"


@register.filter
def audit_snapshot(value: object, object_type: str = "") -> str:
    if object_type == "score_entry" and isinstance(value, dict):
        fields = ("race_id", "account_id", "time_ticks", "penalty_ticks", "place", "points")
        if value.get("source") in ("manual", "api") and all(
            isinstance(value.get(field), int) for field in fields
        ):
            place = "999+" if value.get("roster_id") is None else str(value["place"])
            source = _("Via API") if value["source"] == "api" else _("Manual entry")
            return "\n".join(
                (
                    f"{_('Race')} №{value['race_id']}",
                    f"{_('Minecraft account')} №{value['account_id']}",
                    f"{_('Race time')} · {_race_time(value['time_ticks'])}",
                    f"{_('Time penalty')} · {_race_time(value['penalty_ticks'])}",
                    f"{_('Place')} · {place}",
                    f"{_('Points')} · {value['points']}",
                    f"{_('Result source')} · {source}",
                )
            )
    return "—" if value is None else json.dumps(value, ensure_ascii=False, indent=2)
