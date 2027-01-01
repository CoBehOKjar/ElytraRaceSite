import json

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from accounts.models import User
from core.models import ApiKey, AuditLog
from core.services import discord_avatar
from core.templatetags.event_time import race_time

register = template.Library()
register.filter(discord_avatar)

ACTIONS = {
    "swap_roles": gettext_noop("Role swap"),
    "anonymize": gettext_noop("Personal data deletion"),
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
    "edit_team": gettext_noop("Team name or color change"),
    "delete": gettext_noop("Team deletion"),
    "kick": gettext_noop("Kick"),
    "move": gettext_noop("Move"),
    "revoke_api_key": gettext_noop("API key revocation"),
    "replay_track_upload": gettext_noop("Replay map upload"),
    "replay_upload": gettext_noop("Replay upload"),
    "replay_publish": gettext_noop("Replay version change"),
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
    "api_key": gettext_noop("API key"),
    "score_entry": gettext_noop("Score"),
}


@register.filter
def is_auto_start(entry: AuditLog) -> bool:
    return (
        entry.actor_user_id is None
        and entry.object_type == "race"
        and entry.action == "status_change"
        and (entry.before or {}).get("auto_start") is True
        and (entry.after or {}).get("status") == "running"
        and entry.after.get("auto_start") is False
    )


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


@register.filter
def audit_snapshot(value: object, object_type: str = "") -> str:
    if object_type == "api_key" and isinstance(value, dict):
        rights = []
        if value.get("can_read"):
            rights.append(_("Read data"))
        if value.get("can_write_scores"):
            rights.append(_("Write scores"))
        if value.get("can_change_status"):
            rights.append(_("Change statuses"))
        status = _("Revoked") if value.get("revoked_at") is not None else _("Active")
        return "\n".join((str(value.get("name", "")), ", ".join(rights), status))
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
                    f"{_('Race time')} · {race_time(value['time_ticks'])}",
                    f"{_('Time penalty')} · {race_time(value['penalty_ticks'])}",
                    f"{_('Place')} · {place}",
                    f"{_('Points')} · {value['points']}",
                    f"{_('Result source')} · {source}",
                )
            )
    return "—" if value is None else json.dumps(value, ensure_ascii=False, indent=2)
