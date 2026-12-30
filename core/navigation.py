"""Пункты главного меню. Новые разделы добавляются сюда, шаблоны менять не нужно."""

from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.urls import reverse
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from accounts.models import UserRole
from core.services import has_role


@dataclass(frozen=True)
class NavItem:
    url_name: str
    label: str | Promise
    minimum: UserRole | None = None


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("home", _("Home")),
    NavItem("season_list", _("Seasons")),
    NavItem("archive", pgettext_lazy("navigation", "Archive")),
    NavItem("rules", _("Rules")),
    NavItem("staff:moderation", _("Management"), UserRole.HELPER),
)


def navigation(request: HttpRequest) -> dict[str, object]:
    """Меню с отметкой текущего раздела и публичные ссылки подвала."""
    # Ошибка 400 возможна до запуска AuthenticationMiddleware.
    user = getattr(request, "user", AnonymousUser())
    match = getattr(request, "resolver_match", None)
    current = match.url_name if match else None
    if current in ("season_detail", "race_detail", "team_create", "team_join"):
        current = "season_list"
    if current in ("archive_season", "archive_race"):
        current = "archive"
    if current in ("rules_history", "rules_edit"):
        current = "rules"
    if match and match.namespace == "staff":
        current = "staff:moderation"
    return {
        "footer_discord_url": settings.DISCORD_INVITE_URL,
        "footer_github_url": settings.GITHUB_URL,
        "nav_items": [
            {"url": reverse(item.url_name), "label": item.label, "active": item.url_name == current}
            for item in NAV_ITEMS
            if item.minimum is None or has_role(user, item.minimum)
        ],
    }
