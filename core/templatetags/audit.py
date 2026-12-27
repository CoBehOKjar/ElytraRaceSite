import json

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from accounts.models import User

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
def audit_action(value: str) -> str:
    return _(ACTIONS[value]) if value in ACTIONS else value


@register.filter
def audit_object(value: str) -> str:
    return _(OBJECTS[value]) if value in OBJECTS else value


@register.filter
def audit_snapshot(value: object) -> str:
    return "—" if value is None else json.dumps(value, ensure_ascii=False, indent=2)
