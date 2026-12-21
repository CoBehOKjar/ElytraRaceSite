"""Пункты главного меню. Новые разделы добавляются сюда, шаблоны менять не нужно."""

from dataclasses import dataclass

from django.http import HttpRequest
from django.urls import reverse
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class NavItem:
    url_name: str
    label: str | Promise


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("home", _("Home")),
    NavItem("season_list", _("Seasons")),
)


def navigation(request: HttpRequest) -> dict[str, list[dict[str, object]]]:
    """Контекстный процессор: меню с отметкой текущего раздела."""
    match = getattr(request, "resolver_match", None)
    current = match.url_name if match else None
    if current in ("season_detail", "race_detail", "team_create", "team_join"):
        current = "season_list"
    return {
        "nav_items": [
            {"url": reverse(item.url_name), "label": item.label, "active": item.url_name == current}
            for item in NAV_ITEMS
        ]
    }
