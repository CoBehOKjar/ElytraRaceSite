from django import template

from accounts.services import head_reference

register = template.Library()


@register.inclusion_tag("partials/player_head.html")
def player_head(
    account_id: int | None, *, staff_only: bool = False, archived: bool = False
) -> dict[str, str | None]:
    return {
        "reference": head_reference(account_id, staff_only, archived=archived)
        if account_id
        else None
    }
