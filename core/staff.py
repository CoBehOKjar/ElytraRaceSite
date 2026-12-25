"""Обзор прав в разделе управления сайтом."""

from dataclasses import dataclass

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import path
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_safe

from accounts.models import UserRole
from core.decorators import role_required
from core.services import has_role


@dataclass(frozen=True)
class StaffTab:
    name: str
    route: str
    label: Promise
    minimum: UserRole


TABS = (
    StaffTab("moderation", "", _("Moderation"), UserRole.HELPER),
    StaffTab("events", "events/", _("Seasons and races"), UserRole.ORGANIZER),
    StaffTab("access", "access/", _("Roles and archives"), UserRole.ADMIN),
)


@require_safe
def overview(request: HttpRequest, tab: StaffTab) -> HttpResponse:
    tabs = [item for item in TABS if has_role(request.user, item.minimum)]
    return render(request, "core/staff.html", {"tabs": tabs, "current": tab})


app_name = "staff"
urlpatterns = [
    path(tab.route, role_required(tab.minimum)(overview), {"tab": tab}, name=tab.name)
    for tab in TABS
]
